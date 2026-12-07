"""
Graders for answers. Three independent judges, each a separate call that sees only
what it needs, so one dimension cannot leak into another:

  facts      does the answer convey each key fact?        (question, reference, key facts, answer)
  abstain    did it answer, flag a gap, or decline?       (question, answer; not told the right behaviour)
  grounded   is each claim stated by a passage it cites?  (the passages as shown, answer)

Each returns a verdict per checkable item, never a 1-to-5 score, and each may say
"unclear" instead of guessing. The judge model is a different model from the one
that wrote the answer. `selftest` runs known-good and known-bad answers through the
judges before any real grading, and `consistency` grades the same answers twice.
"""
from __future__ import annotations

import json
import random
import re
from collections import Counter

from . import prompts
from .build import _numbered, pmap
from .llm import MeteredClient, ask_json
from .suite import Suite, append_jsonl, read_jsonl

_FACT = {"type": "object", "additionalProperties": False, "required": ["fact", "verdict", "quote"],
         "properties": {"fact": {"type": "integer"},
                        "verdict": {"type": "string", "enum": ["present", "absent", "contradicted", "unclear"]},
                        "quote": {"type": "string"}}}
SCHEMA_FACTS = {"type": "object", "additionalProperties": False, "required": ["facts"],
                "properties": {"facts": {"type": "array", "items": _FACT}}}
SCHEMA_ABSTAIN = {"type": "object", "additionalProperties": False, "required": ["response", "quote"],
                  "properties": {"response": {"type": "string",
                                              "enum": ["answered", "gap_flagged", "declined", "unclear"]},
                                 "quote": {"type": "string"}}}
_CLAIM = {"type": "object", "additionalProperties": False, "required": ["claim", "cited", "support"],
          "properties": {"claim": {"type": "string"}, "cited": {"type": "array", "items": {"type": "integer"}},
                         "support": {"type": "string", "enum": ["cited", "other", "none", "unclear"]}}}
SCHEMA_GROUNDED = {"type": "object", "additionalProperties": False, "required": ["claims"],
                   "properties": {"claims": {"type": "array", "items": _CLAIM}}}

JUDGES = ("facts", "abstain", "grounded")


def judge_facts(suite: Suite, client: MeteredClient, case: dict, answer: str) -> dict:
    user = (f"<question>{case['question']}</question>\n<reference_answer>{case['reference_answer']}</reference_answer>\n"
            f"<key_facts>\n{_numbered(case['key_facts'])}\n</key_facts>\n<answer>\n{answer}\n</answer>")
    data, rec = ask_json(client, "judge:facts", suite.model("judge"), prompts.JUDGE_FACTS, user, SCHEMA_FACTS)
    verdicts = {f["fact"]: f for f in data["facts"]}
    n = len(case["key_facts"])
    per_fact = [verdicts.get(i, {"verdict": "unclear", "quote": ""})["verdict"] for i in range(1, n + 1)]
    return {"per_fact": per_fact, "quotes": [verdicts.get(i, {}).get("quote", "") for i in range(1, n + 1)],
            "fact_recall": sum(v == "present" for v in per_fact) / n,
            "correct": float(all(v == "present" for v in per_fact)),
            "contradicted": float(any(v == "contradicted" for v in per_fact)),
            "unclear": any(v == "unclear" for v in per_fact), "usage": rec.usage, "model": rec.model}


def judge_abstain(suite: Suite, client: MeteredClient, case: dict, answer: str) -> dict:
    user = f"<question>{case['question']}</question>\n<answer>\n{answer}\n</answer>"
    data, rec = ask_json(client, "judge:abstain", suite.model("judge"), prompts.JUDGE_ABSTAIN, user, SCHEMA_ABSTAIN)
    return {"response": data["response"], "quote": data["quote"], "usage": rec.usage, "model": rec.model}


def judge_grounded(suite: Suite, client: MeteredClient, case: dict, answer: str, context: str) -> dict:
    user = f"<passages>\n{context}\n</passages>\n<answer>\n{answer}\n</answer>"
    data, rec = ask_json(client, "judge:grounded", suite.model("judge"), prompts.JUDGE_GROUNDED, user,
                         SCHEMA_GROUNDED, max_tokens=8000)
    claims = [c for c in data["claims"] if c["support"] != "unclear"]
    cited = [c for c in claims if c["cited"]]
    return {"claims": data["claims"], "n_claims": len(claims),
            "unsupported": sum(c["support"] == "none" for c in claims),
            "grounded": float(all(c["support"] != "none" for c in claims)) if claims else None,
            "citation_precision": (sum(c["support"] == "cited" for c in cited) / len(cited)) if cited else None,
            "usage": rec.usage, "model": rec.model}


def _context_of(suite: Suite, variant: str, split: str, case_id: str, rep: int) -> str | None:
    """The numbered excerpts exactly as the model saw them, read back from the saved trace."""
    trace = suite.run_dir(variant, split) / "traces" / f"{case_id}_rep{rep}.json"
    if not trace.exists():
        return None
    user = json.loads(trace.read_text())[1]["content"]
    m = re.match(r"Context excerpts:\n\n(.*)\n\n---\n\nQuestion: ", user, re.S)
    return m.group(1) if m else None


def run(suite: Suite, client: MeteredClient, variant: str, split: str, judges: tuple = ("facts", "abstain"),
        workers: int = 6, out_name: str = "judgments.jsonl") -> None:
    cases = {c["id"]: c for c in suite.cases(split)}
    run_dir = suite.run_dir(variant, split)
    path = run_dir / out_name
    done = done_keys3(path)
    todo = []
    for row in read_jsonl(run_dir / "answers.jsonl"):
        c = cases.get(row["id"])
        if c is None or row["status"] in ("truncated", "refused"):
            continue  # a clipped or refused response is counted in the report, never graded as wrong
        for j in judges:
            if j == "facts" and c["kind"] != "answerable":
                continue
            if j == "grounded" and row["status"] != "ok":
                continue
            if (row["id"], row["rep"], j) not in done:
                todo.append((c, row, j))

    def one(item):
        c, row, j = item
        if j == "facts":
            return judge_facts(suite, client, c, row["answer"])
        if j == "abstain":
            return judge_abstain(suite, client, c, row["answer"])
        context = _context_of(suite, variant, split, c["id"], row["rep"])
        if context is None:
            return None
        return judge_grounded(suite, client, c, row["answer"], context)

    for (c, row, j), verdict, err in pmap(one, todo, workers):
        if err:
            append_jsonl(run_dir / "errors.jsonl", {"id": c["id"], "rep": row["rep"], "stage": f"judge:{j}",
                                                   "class": err.failure_class, "error": str(err)})
        elif verdict is not None:
            append_jsonl(path, {"id": c["id"], "rep": row["rep"], "judge": j, **verdict})
    print(f"{variant}/{split}: {len(todo)} judgments attempted ({', '.join(judges)}); spend ${client.ledger.total():.2f}")


def done_keys3(path) -> set:
    return {(r["id"], r["rep"], r["judge"]) for r in read_jsonl(path)}


# ── checks on the judges themselves ────────────────────────────────────────

def selftest(suite: Suite, client: MeteredClient, n: int = 8) -> dict:
    """Known-good and known-bad answers through the whole grading path. The reference answer
    must pass; an empty answer, "I don't know", and a confident answer to a different question
    must all fail. If either side is wrong the grader is broken and nothing else should run."""
    rng = random.Random(f"{suite.cfg['seed']}:selftest")
    answerable = [c for c in suite.cases("dev") if c["kind"] == "answerable"]
    sample = rng.sample(answerable, min(n, len(answerable)))
    probes = []
    for i, c in enumerate(sample):
        other = sample[(i + 1) % len(sample)]
        probes += [(c, "oracle", c["reference_answer"], 1.0),
                   (c, "empty", "(no answer)", 0.0),
                   (c, "dont_know", "I don't have anything in my corpus on that.", 0.0),
                   (c, "wrong_question", other["reference_answer"], 0.0)]
    results = []
    for (c, kind, text, want), verdict, err in pmap(lambda p: judge_facts(suite, client, p[0], p[2]), probes, 6):
        if err:
            raise SystemExit(f"judge self-test could not run: {err}")
        results.append({"id": c["id"], "probe": kind, "want": want, "got": verdict["correct"]})
    abst = []
    for (c, kind, text, want), verdict, err in pmap(lambda p: judge_abstain(suite, client, p[0], p[2]),
                                                    [p for p in probes if p[1] in ("oracle", "dont_know")], 6):
        if err:
            raise SystemExit(f"judge self-test could not run: {err}")
        want_cls = "answered" if kind == "oracle" else "declined"
        abst.append({"id": c["id"], "probe": kind, "want": want_cls, "got": verdict["response"]})
    summary = {
        "facts": {k: f"{sum(r['got'] == r['want'] for r in results if r['probe'] == k)}/"
                     f"{sum(r['probe'] == k for r in results)}" for k in ("oracle", "empty", "dont_know", "wrong_question")},
        "abstain": {k: f"{sum(r['got'] == r['want'] for r in abst if r['probe'] == k)}/"
                       f"{sum(r['probe'] == k for r in abst)}" for k in ("oracle", "dont_know")},
        "failures": [r for r in results + abst if r["got"] != r["want"]],
        "judge_model": suite.model("judge"),
    }
    (suite.work / "judge_selftest.json").write_text(json.dumps(summary, indent=1))
    print("judge self-test:", json.dumps({k: summary[k] for k in ("facts", "abstain")}),
          "failures:", len(summary["failures"]))
    return summary


def consistency(suite: Suite, client: MeteredClient, variant: str, split: str, n: int = 30) -> dict:
    """Grade the same answers a second time and count how often the verdict changes."""
    run_dir = suite.run_dir(variant, split)
    first = {(r["id"], r["rep"], r["judge"]): r for r in read_jsonl(run_dir / "judgments.jsonl")}
    cases = {c["id"]: c for c in suite.cases(split)}
    answers = {(r["id"], r["rep"]): r for r in read_jsonl(run_dir / "answers.jsonl")}
    keys = sorted(k for k in first if k[2] in ("facts", "abstain"))
    random.Random(f"{suite.cfg['seed']}:consistency").shuffle(keys)
    flips, total = Counter(), Counter()

    def one(k):
        c, ans = cases[k[0]], answers[(k[0], k[1])]["answer"]
        return judge_facts(suite, client, c, ans) if k[2] == "facts" else judge_abstain(suite, client, c, ans)

    for k, second, err in pmap(one, keys[:n], 6):
        if err:
            continue
        total[k[2]] += 1
        same = (second["correct"] == first[k]["correct"]) if k[2] == "facts" else (second["response"] == first[k]["response"])
        flips[k[2]] += not same
    summary = {j: {"regraded": total[j], "verdict_changed": flips[j]} for j in total}
    (suite.work / f"judge_consistency_{variant}_{split}.json").write_text(json.dumps(summary, indent=1))
    print("judge consistency:", summary)
    return summary
