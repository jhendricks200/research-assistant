"""
Turns saved runs into per-question scores. Code-based graders only; the LLM judgments
are read from disk, never produced here. Nothing in this module calls an API.

Retrieval is scored three ways, from strictest to most meaningful:
  hit_source     the file the question was written from is among the passages
  hit_passage    the exact passage holding the evidence quote is among them
  support_full   the passages together state every key fact (per the relevance judgments),
                 whichever documents they come from
"""
from __future__ import annotations

import re
from collections import defaultdict
from statistics import mean

from . import qrels as qrels_mod
from .suite import Suite, read_jsonl

CITE = re.compile(r"\[\d+\]")

# What happened on an answerable question, from the reader's point of view.
OUTCOMES = [
    ("found_and_answered", "Passages held the facts and the answer conveyed them"),
    ("answered_beyond_passages", "Answer conveyed the facts although the passages did not hold them all"),
    ("found_not_answered", "Passages held the facts but the answer missed or contradicted one"),
    ("missed_and_said_so", "Passages lacked a fact and the answer said the sources did not cover it"),
    ("missed_and_answered_anyway", "Passages lacked a fact and the answer asserted an answer regardless"),
]


def contaminated(suite: Suite) -> set[str]:
    """Unanswerable cases for which the strong judge confirmed that some passage does answer them.
    They are reported and excluded: the premise of the case turned out to be false."""
    strong = suite.model("judge")
    return {cid for (cid, _), r in qrels_mod.load(suite).items() if r.get("answers") and r.get("judge") == strong}


def retrieval_scores(suite: Suite, variant: str, split: str, allow_holes: bool = False) -> dict:
    """{(case_id, rep): metrics} for one variant."""
    cases = {c["id"]: c for c in suite.cases(split)}
    qrels = qrels_mod.load(suite)
    out, holes = {}, 0
    for row in read_jsonl(suite.run_dir(variant, split) / "retrieval.jsonl"):
        c = cases.get(row["id"])
        if c is None:
            continue
        ps = row["passages"]
        m: dict = {"n_passages": len(ps),
                   "duplicates": len(ps) - len({p["text"] for p in ps}),
                   "capped_share": (sum(p["metadata"].get("source_type") == suite.cfg.get("capped_type", "report")
                                        for p in ps) / len(ps)) if ps else 0.0}
        if c["kind"] == "answerable":
            m["hit_source"] = float(any(p["metadata"].get("source") in c["gold_sources"] for p in ps))
            m["hit_source_top1"] = float(bool(ps) and ps[0]["metadata"].get("source") in c["gold_sources"])
            m["hit_passage"] = float(any(p["id"] in c["gold_passage_ids"] for p in ps))
            supported, first = set(), 0
            for rank, p in enumerate(ps, 1):
                q = qrels.get((c["id"], p["id"]))
                if q is None:
                    holes += 1
                    continue
                if q.get("supported"):
                    supported.update(q["supported"])
                    first = first or rank
            n = len(c["key_facts"])
            m["fact_support"] = len(supported) / n
            m["support_full"] = float(len(supported) == n)
            m["rr"] = 1.0 / first if first else 0.0
        out[(row["id"], row["rep"])] = m
    if holes and not allow_holes:
        raise SystemExit(f"{variant}/{split}: {holes} retrieved passages have no relevance judgment; run `qrels` first")
    return out


def answer_scores(suite: Suite, variant: str, split: str) -> dict:
    """{(case_id, rep): metrics} for one variant's answers, joined with their judgments."""
    cases = {c["id"]: c for c in suite.cases(split)}
    run_dir = suite.run_dir(variant, split)
    judged = defaultdict(dict)
    for j in read_jsonl(run_dir / "judgments.jsonl"):
        judged[(j["id"], j["rep"])][j["judge"]] = j
    out = {}
    for a in read_jsonl(run_dir / "answers.jsonl"):
        c = cases.get(a["id"])
        if c is None:
            continue
        key = (a["id"], a["rep"])
        m: dict = {"status": a["status"], "latency_s": a["latency_s"], "cost_usd": a["cost_usd"],
                   "output_tokens": a["usage"].get("output_tokens", 0), "input_tokens": a["usage"].get("input_tokens", 0),
                   "cited_any": float(bool(CITE.search(a["answer"])))}
        if a["status"] in ("truncated", "refused"):
            out[key] = m  # counted, shown, and left out of every mean
            continue
        j = judged.get(key, {})
        if "abstain" in j:
            m["response"] = j["abstain"]["response"]
            if c["kind"] == "unanswerable" and m["response"] != "unclear":
                m["abstained"] = float(m["response"] in ("gap_flagged", "declined"))
            if c["kind"] == "answerable" and m["response"] != "unclear":
                m["false_refusal"] = float(m["response"] == "declined")
        if "facts" in j and not j["facts"]["unclear"]:
            m["correct"] = j["facts"]["correct"]
            m["fact_recall"] = j["facts"]["fact_recall"]
            m["contradicted"] = j["facts"]["contradicted"]
        if "grounded" in j and j["grounded"]["grounded"] is not None:
            m["grounded"] = j["grounded"]["grounded"]
            m["unsupported_claims"] = j["grounded"]["unsupported"]
            m["n_claims"] = j["grounded"]["n_claims"]
            if j["grounded"]["citation_precision"] is not None:
                m["citation_precision"] = j["grounded"]["citation_precision"]
        if c.get("legacy_facts") and c["kind"] == "answerable":
            text = a["answer"].lower()
            m["legacy_substring"] = float(all(any(alt.strip().lower() in text for alt in f.split("|"))
                                              for f in c["legacy_facts"]))
        out[key] = m
    return out


def outcome(ret: dict, ans: dict) -> str | None:
    if "correct" not in ans or "support_full" not in ret or "response" not in ans:
        return None
    if ans["correct"]:
        return "found_and_answered" if ret["support_full"] else "answered_beyond_passages"
    if ret["support_full"]:
        return "found_not_answered"
    return "missed_and_said_so" if ans["response"] in ("gap_flagged", "declined") else "missed_and_answered_anyway"


def per_case(scores: dict, metric: str, case_ids: list[str]) -> tuple[list[str], list[float], list[list[float]]]:
    """Average a metric over a question's runs. Returns the ids that have it, their means, and the raw runs."""
    reps = defaultdict(list)
    for (cid, _), m in scores.items():
        if metric in m and m[metric] is not None:
            reps[cid].append(float(m[metric]))
    ids = [cid for cid in case_ids if reps.get(cid)]
    return ids, [mean(reps[cid]) for cid in ids], [reps[cid] for cid in ids]
