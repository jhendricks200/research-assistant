"""
Relevance judgments. The question set names one source document per question, but a
library of news and analysis repeats the same fact in many places, so "was the named
file retrieved" undercounts. Here every passage that any variant actually put in front
of the model is judged against the question's key facts, one isolated call per
passage. Judging everything that gets scored leaves no unjudged holes to bias a
comparison toward the variants that happened to build the pool.

A cheap model does the bulk judging; `validate` re-judges a sample with a stronger
model and reports agreement, so the cheap judge's error rate is measured, not assumed.
"""
from __future__ import annotations

import random
from collections import Counter

from . import prompts
from .build import _numbered, pmap
from .llm import MeteredClient, ask_json
from .stats import cohen_kappa
from .suite import Suite, append_jsonl, read_jsonl

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["supported"],
          "properties": {"supported": {"type": "array", "items": {"type": "integer"}}}}
SCHEMA_UNANS = {"type": "object", "additionalProperties": False, "required": ["answers", "quote"],
                "properties": {"answers": {"type": "boolean"}, "quote": {"type": "string"}}}


def load(suite: Suite) -> dict:
    """{(case_id, passage_id): row}. Later rows win, so a correction can be appended."""
    return {(r["id"], r["passage_id"]): r for r in read_jsonl(suite.qrels_path)}


def _judge(suite: Suite, client: MeteredClient, case: dict, passage: dict, model: str, stage: str) -> dict:
    title = (passage.get("metadata") or {}).get("title", "")
    body = f'<passage title="{title[:200]}">\n{passage["text"]}\n</passage>'
    if case["kind"] == "answerable":
        user = (f"<question>{case['question']}</question>\n<facts>\n{_numbered(case['key_facts'])}\n</facts>\n{body}")
        data, _ = ask_json(client, stage, model, prompts.QREL, user, SCHEMA, effort=suite.cfg.get("qrels_effort") if model == suite.model("qrels") else "low", max_tokens=2000)
        n = len(case["key_facts"])
        return {"supported": sorted({i for i in data["supported"] if 1 <= i <= n})}
    user = (f"<question>{case['question']}</question>\n<believed_absent>{case['unanswerable']['absent_fact']}"
            f"</believed_absent>\n{body}")
    data, _ = ask_json(client, stage, model, prompts.QREL_UNANSWERABLE, user, SCHEMA_UNANS, effort=suite.cfg.get("qrels_effort") if model == suite.model("qrels") else "low",
                       max_tokens=2000)
    return {"answers": bool(data["answers"]), "quote": data["quote"]}


def pending(suite: Suite, split: str) -> list[tuple[dict, dict]]:
    """Every (case, passage) pair that appears in a saved retrieval or in the deep pool and has no judgment."""
    cases = {c["id"]: c for c in suite.cases(split)}
    have, pairs = load(suite), {}
    files = list((suite.dir / "runs").glob("*/*/retrieval.jsonl")) + [suite.work / "pool.jsonl"]
    for f in files:
        for row in read_jsonl(f):
            c = cases.get(row["id"])
            if c is None:
                continue
            for p in row["passages"]:
                if (c["id"], p["id"]) not in have:
                    pairs[(c["id"], p["id"])] = (c, p)
    return list(pairs.values())


def judge(suite: Suite, client: MeteredClient, split: str = "all", workers: int = 8) -> None:
    todo = pending(suite, split)
    model = suite.model("qrels")
    for (c, p), verdict, err in pmap(lambda cp: _judge(suite, client, cp[0], cp[1], model, "qrels"), todo, workers):
        if err:
            append_jsonl(suite.work / "errors.jsonl", {"stage": "qrels", "id": c["id"], "passage_id": p["id"],
                                                      "class": err.failure_class, "error": str(err)})
        else:
            append_jsonl(suite.qrels_path, {"id": c["id"], "passage_id": p["id"], "source": p["metadata"].get("source"),
                                            "judge": model, **verdict})
    print(f"relevance judgments: {len(todo)} new, {len(load(suite))} total; spend ${client.ledger.total():.2f}")


def validate(suite: Suite, client: MeteredClient, n: int = 150, workers: int = 6) -> dict:
    """Re-judge a random sample, half of it passages the cheap judge called supporting, with the
    stronger model. Agreement is per (passage, fact) decision."""
    from .build import passages_by_id
    cases = {c["id"]: c for c in suite.cases("all")}
    rows = [r for r in load(suite).values() if r["judge"] == suite.model("qrels") and r["id"] in cases]
    rng = random.Random(f"{suite.cfg['seed']}:qrels-validate")
    pos = [r for r in rows if r.get("supported") or r.get("answers")]
    neg = [r for r in rows if not (r.get("supported") or r.get("answers"))]
    rng.shuffle(pos), rng.shuffle(neg)
    sample = pos[: n // 2] + neg[: n - min(len(pos), n // 2)]
    out_path = suite.work / "qrels_validation.jsonl"
    done = {(r["id"], r["passage_id"]) for r in read_jsonl(out_path)}
    todo = [r for r in sample if (r["id"], r["passage_id"]) not in done]
    texts = passages_by_id([r["passage_id"] for r in todo])
    strong = suite.model("judge")

    def one(r):
        return _judge(suite, client, cases[r["id"]], texts[r["passage_id"]], strong, "qrels-validate")

    for r, verdict, err in pmap(one, [r for r in todo if r["passage_id"] in texts], workers):
        if not err:
            append_jsonl(out_path, {"id": r["id"], "passage_id": r["passage_id"], "cheap": r, "strong": verdict})
    pairs = []
    for v in read_jsonl(out_path):
        c = cases[v["id"]]
        if c["kind"] == "answerable":
            for i in range(1, len(c["key_facts"]) + 1):
                pairs.append((i in v["cheap"].get("supported", []), i in v["strong"].get("supported", [])))
        else:
            pairs.append((bool(v["cheap"].get("answers")), bool(v["strong"].get("answers"))))
    summary = {"decisions": len(pairs), "agreement": sum(a == b for a, b in pairs) / max(1, len(pairs)),
               "kappa": cohen_kappa(pairs), "table": dict(Counter(f"cheap={a},strong={b}" for a, b in pairs)),
               "cheap_model": suite.model("qrels"), "strong_model": strong}
    (suite.work / "qrels_validation.json").write_text(__import__("json").dumps(summary, indent=1))
    print("qrels validation:", summary)
    return summary


def confirm_unanswerable(suite: Suite, client: MeteredClient, workers: int = 6) -> set[str]:
    """Every passage the cheap judge says answers an "unanswerable" question is re-read by the
    strong judge. Only a confirmed hit removes the case from scoring (score.contaminated)."""
    from .build import passages_by_id
    cases = {c["id"]: c for c in suite.cases("all") if c["kind"] == "unanswerable"}
    strong = suite.model("judge")
    rows = list(load(suite).values())
    confirmed_keys = {(r["id"], r["passage_id"]) for r in read_jsonl(suite.work / "unanswerable_confirm.jsonl")}
    todo = [r for r in rows if r["id"] in cases and r.get("answers") and r.get("judge") != strong
            and (r["id"], r["passage_id"]) not in confirmed_keys]
    texts = passages_by_id([r["passage_id"] for r in todo])

    def one(r):
        return _judge(suite, client, cases[r["id"]], texts[r["passage_id"]], strong, "qrels-confirm")

    for r, verdict, err in pmap(one, [r for r in todo if r["passage_id"] in texts], workers):
        if err:
            append_jsonl(suite.work / "errors.jsonl", {"stage": "qrels-confirm", "id": r["id"],
                                                      "passage_id": r["passage_id"], "class": err.failure_class,
                                                      "error": str(err)})
            continue
        append_jsonl(suite.work / "unanswerable_confirm.jsonl", {"id": r["id"], "passage_id": r["passage_id"], **verdict})
        # Later rows win in `load`, so the strong verdict replaces the cheap one.
        append_jsonl(suite.qrels_path, {"id": r["id"], "passage_id": r["passage_id"], "source": r.get("source"),
                                        "judge": strong, **verdict})
    bad = {cid for (cid, _), r in load(suite).items() if r.get("answers") and r.get("judge") == strong}
    print(f"unanswerable check: {len(todo)} cheap positives re-read; cases confirmed answerable after all: {sorted(bad) or 'none'}")
    return bad
