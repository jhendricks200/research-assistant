"""
Calibrating the judge against a person.

`export` draws answers from a dev run, balanced between ones the judge passed and ones
it failed, and writes them without the judge's verdicts. A person labels each key fact
(present or not) and how the answer responded. `score` compares the two. The judge is
trusted on the test split only if it agrees with the person often enough; the threshold
lives in suite.json and is fixed before labelling starts.
"""
from __future__ import annotations

import json
import random
from collections import Counter

from .stats import cohen_kappa, wilson
from .suite import Suite, read_jsonl


def export(suite: Suite, variant: str = "shipped", split: str = "dev", n: int = 24) -> list[dict]:
    run_dir = suite.run_dir(variant, split)
    cases = {c["id"]: c for c in suite.cases(split)}
    answers = {(r["id"], r["rep"]): r for r in read_jsonl(run_dir / "answers.jsonl") if r["status"] == "ok"}
    facts = {(j["id"], j["rep"]): j for j in read_jsonl(run_dir / "judgments.jsonl") if j["judge"] == "facts"}
    abst = {(j["id"], j["rep"]): j for j in read_jsonl(run_dir / "judgments.jsonl") if j["judge"] == "abstain"}
    rng = random.Random(f"{suite.cfg['seed']}:calibration")
    one_per_case = {}
    for key in sorted(answers):
        one_per_case.setdefault(key[0], key)  # first run of each question only: items stay independent
    keys = list(one_per_case.values())
    rng.shuffle(keys)
    passed = [k for k in keys if k in facts and facts[k]["correct"] == 1.0]
    failed = [k for k in keys if k in facts and facts[k]["correct"] != 1.0]
    unans = [k for k in keys if cases[k[0]]["kind"] == "unanswerable" and k in abst]
    n_un = min(len(unans), n // 4)
    n_fail = min(len(failed), (n - n_un) // 2)
    chosen = failed[:n_fail] + passed[: n - n_un - n_fail] + unans[:n_un]
    rng.shuffle(chosen)
    items, key_rows = [], []
    for i, k in enumerate(chosen, 1):
        c = cases[k[0]]
        items.append({"item": i, "question": c["question"], "reference_answer": c["reference_answer"],
                      "key_facts": c["key_facts"], "answer": answers[k]["answer"], "kind": c["kind"]})
        key_rows.append({"item": i, "id": k[0], "rep": k[1],
                         "judge_facts": facts[k]["per_fact"] if k in facts else None,
                         "judge_response": abst[k]["response"] if k in abst else None})
    (suite.work / "calibration_items.json").write_text(json.dumps(items, ensure_ascii=False, indent=1))
    (suite.work / "calibration_key.json").write_text(json.dumps(key_rows, indent=1))
    print(f"calibration: {len(items)} items ({n_fail} the judge failed, {n_un} unanswerable) "
          f"written to {suite.work / 'calibration_items.json'}")
    return items


def score(suite: Suite, labels_path: str) -> dict:
    """labels: [{"item": 1, "facts": ["present", "absent", ...], "response": "answered|gap_flagged|declined"}]"""
    labels = {r["item"]: r for r in json.loads(open(labels_path).read())}
    key = {r["item"]: r for r in json.loads((suite.work / "calibration_key.json").read_text())}
    fact_pairs, resp_pairs, disagreements = [], [], []
    for item, k in key.items():
        h = labels.get(item)
        if not h:
            continue
        for i, (jv, hv) in enumerate(zip(k["judge_facts"] or [], h.get("facts") or []), 1):
            if hv in ("present", "absent") and jv != "unclear":
                pair = (jv == "present", hv == "present")
                fact_pairs.append(pair)
                if pair[0] != pair[1]:
                    disagreements.append({"item": item, "id": k["id"], "fact": i, "judge": jv, "human": hv})
        if h.get("response") and k["judge_response"] not in (None, "unclear"):
            resp_pairs.append((k["judge_response"] != "answered", h["response"] != "answered"))
    agree = sum(a == b for a, b in fact_pairs)
    threshold = suite.cfg.get("calibration_threshold", 0.9)
    out = {"items_labelled": len([i for i in key if i in labels]),
           "fact_decisions": len(fact_pairs),
           "fact_agreement": round(agree / len(fact_pairs), 3) if fact_pairs else None,
           "fact_agreement_95": [round(x, 3) for x in wilson(agree, len(fact_pairs))] if fact_pairs else None,
           "fact_kappa": round(cohen_kappa(fact_pairs), 3) if fact_pairs else None,
           "table": dict(Counter(f"judge={'present' if a else 'not'},human={'present' if b else 'not'}"
                                 for a, b in fact_pairs)),
           "abstain_decisions": len(resp_pairs),
           "abstain_agreement": round(sum(a == b for a, b in resp_pairs) / len(resp_pairs), 3) if resp_pairs else None,
           "threshold": threshold,
           "passes": bool(fact_pairs) and agree / len(fact_pairs) >= threshold,
           "failures": disagreements}
    (suite.work / "calibration.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "failures"}, indent=1))
    return out
