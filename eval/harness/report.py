"""
Writes RESULTS.md for a suite from what is on disk. Every number is recomputed here from
per-question rows; no stored aggregate is trusted. Intervals are 95% and resample
questions (see stats.py).
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from statistics import mean, median

from . import prereg, score, stats
from .llm import Ledger
from .suite import Suite, read_jsonl

RETRIEVAL_METRICS = [("support_full", "All key facts in the passages shown"),
                     ("hit_passage", "Evidence passage shown"),
                     ("hit_source", "Source file shown"),
                     ("hit_source_top1", "Source file ranked first"),
                     ("rr", "Reciprocal rank of first supporting passage")]


def _cell(values: list[float], seed: int = 0) -> str:
    if not values:
        return "n/a"
    return f"{stats.fmt_pct(mean(values))} ({stats.fmt_ci(stats.bootstrap_ci(values, seed=seed))})"


def _variants(suite: Suite, split: str, fname: str) -> list[str]:
    order = ["shipped", "baseline_v1", "top8", "vector", "hybrid", "vector_balance", "bm25", "equal_weight",
             "no_translation", "shipped_no_rewrite", "balanced", "oracle", "closed_book"]
    have = [d.parent.parent.name for d in (suite.dir / "runs").glob(f"*/{split}/{fname}") if d.stat().st_size]
    return sorted(set(have), key=lambda v: (order.index(v) if v in order else 99, v))


def _paired_line(name_a: str, a: dict, name_b: str, b: dict, metric: str, ids: list[str]) -> str | None:
    ia, va, _ = score.per_case(a, metric, ids)
    ib, vb, _ = score.per_case(b, metric, ids)
    common = [i for i in ia if i in set(ib)]
    if len(common) < 5:
        return None
    da, db = dict(zip(ia, va)), dict(zip(ib, vb))
    r = stats.paired_diff([da[i] for i in common], [db[i] for i in common])
    return (f"| {name_a} minus {name_b} | {r['n']} | {100 * r['diff']:+.1f} | {100 * r['ci'][0]:+.1f} to "
            f"{100 * r['ci'][1]:+.1f} | {r['p']:.3f} | {r['better']} / {r['worse']} / {r['same']} |")


def build(suite: Suite, split: str) -> str:
    cases = suite.cases(split)
    bad = score.contaminated(suite)
    answerable = [c["id"] for c in cases if c["kind"] == "answerable"]
    unanswerable = [c["id"] for c in cases if c["kind"] == "unanswerable" and c["id"] not in bad]
    by_id = {c["id"]: c for c in cases}
    L: list[str] = []
    w = L.append

    w(f"# Results: suite `{suite.name}`, {split} split\n")
    corpus = json.loads((suite.dir / "corpus.json").read_text()) if (suite.dir / "corpus.json").exists() else {}
    w(f"Index measured: {corpus.get('passages', '?')} passages, id hash `{str(corpus.get('ids_sha256', ''))[:12]}`. "
      f"Questions: {len(answerable)} answerable, {len(unanswerable)} unanswerable"
      + (f" ({len(bad & {c['id'] for c in cases})} more excluded because a passage was found that answers them)" if bad else "")
      + ". Intervals are 95% bootstrap intervals over questions; repeated runs of a question are averaged first.\n")
    n = len(answerable)
    if n:
        w(f"With {n} answerable questions, a paired difference in a pass rate needs to exceed roughly "
          f"{100 * stats.noise_floor(n):.0f} points to be distinguishable from zero "
          f"(assuming two variants disagree on a quarter of the questions).\n")

    if split == "test":
        w("## Pre-registration\n")
        w((prereg.summary(suite) or "NOT SEALED: these numbers are not a held-out result.") + "\n")

    # ── question set ──
    w("## Question set\n")
    w("| Stratum | Answerable | Unanswerable |\n|---|---|---|")
    strata = Counter((c["tags"][0] if c["kind"] == "answerable" else c["tags"][1], c["kind"]) for c in cases)
    for s in sorted({k[0] for k in strata}):
        w(f"| {s} | {strata.get((s, 'answerable'), 0)} | {strata.get((s, 'unanswerable'), 0)} |")
    w("")

    # ── retrieval ──
    rvars = _variants(suite, split, "retrieval.jsonl")
    ret = {v: score.retrieval_scores(suite, v, split) for v in rvars}
    if rvars:
        reps = max((k[1] for v in rvars for k in ret[v]), default=0) + 1
        w(f"## Retrieval ({reps} run{'s' if reps > 1 else ''} per question, each with its own query rewrite)\n")
        w("| Variant | " + " | ".join(lbl for _, lbl in RETRIEVAL_METRICS) + " |\n|---|" + "---|" * len(RETRIEVAL_METRICS))
        for v in rvars:
            w(f"| {v} | " + " | ".join(_cell(score.per_case(ret[v], m, answerable)[1]) for m, _ in RETRIEVAL_METRICS) + " |")
        w("")
        w("Passages shown to the model per question: "
          + ", ".join(f"{v} {mean(m['n_passages'] for m in ret[v].values()):.1f}" for v in rvars if ret[v]) + ".\n")
        if "shipped" in ret and len(rvars) > 1:
            w("Paired differences on `support_full`, in points (same questions; ablations of the shipped "
              "pipeline share its query plans, `baseline_v1` uses the old rewriter's queries):\n")
            w("| Comparison | Questions | Difference | 95% interval | p (sign-flip) | Better / worse / same |\n|---|---|---|---|---|---|")
            for v in rvars:
                if v != "shipped":
                    line = _paired_line("shipped", ret["shipped"], v, ret[v], "support_full", answerable)
                    if line:
                        w(line)
            w("")
        if "shipped" in ret:
            other = next((v for v in ("baseline_v1", "vector") if v in ret), None)
            w("`support_full` by stratum, shipped pipeline" + (f" and `{other}`" if other else "") + ":\n")
            w("| Stratum | Questions | shipped |" + (f" {other} |" if other else "") + "\n|---|---|---|" + ("---|" if other else ""))
            groups = defaultdict(list)
            for cid in answerable:
                groups[by_id[cid]["tags"][0]].append(cid)
            for s, ids in sorted(groups.items()):
                row = f"| {s} | {len(ids)} | {_cell(score.per_case(ret['shipped'], 'support_full', ids)[1])} |"
                if other:
                    row += f" {_cell(score.per_case(ret[other], 'support_full', ids)[1])} |"
                w(row)
            w("")
            # run-to-run variance from the rewrite step alone
            _, _, raw = score.per_case(ret["shipped"], "support_full", answerable)
            if raw and max(len(r) for r in raw) > 1:
                flips = sum(1 for r in raw if len(set(r)) > 1)
                w(f"Rewrite variance: on {flips} of {len(raw)} questions the shipped pipeline's `support_full` "
                  "changed between runs, with nothing differing except the sampled query rewrite.\n")
            dup = [m["duplicates"] for m in ret["shipped"].values()]
            w(f"Duplicate passages among those shown to the model: mean {mean(dup):.2f}, "
              f"at least one duplicate in {stats.fmt_pct(mean(d > 0 for d in dup))} of retrievals.\n")

    # ── answers ──
    avars = _variants(suite, split, "answers.jsonl")
    ans = {v: score.answer_scores(suite, v, split) for v in avars}
    if avars:
        w("## Answers\n")
        w("| Variant | Runs | Correct (all key facts) | Passes every run | Key facts conveyed | Contradicts a key fact | "
          "Declines an answerable question | Unanswerable handled correctly | Not scored |\n|---|---|---|---|---|---|---|---|---|")
        for v in avars:
            reps = max((k[1] for k in ans[v]), default=0) + 1
            ids, vals, raw = score.per_case(ans[v], "correct", answerable)
            not_scored = sum(m["status"] in ("truncated", "refused") for m in ans[v].values())
            errors = len(read_jsonl(suite.run_dir(v, split) / "errors.jsonl"))
            w(f"| {v} | {reps} | {_cell(vals)} | {stats.fmt_pct(stats.pass_all_k(raw))} | "
              f"{_cell(score.per_case(ans[v], 'fact_recall', answerable)[1])} | "
              f"{_cell(score.per_case(ans[v], 'contradicted', answerable)[1])} | "
              f"{_cell(score.per_case(ans[v], 'false_refusal', answerable)[1])} | "
              f"{_cell(score.per_case(ans[v], 'abstained', unanswerable)[1])} | "
              f"{not_scored} clipped or refused, {errors} errors |")
        w("")
        if "shipped" in ans:
            others = [v for v in avars if v != "shipped"]
            if others:
                w("Paired differences on `correct`, in points:\n")
                w("| Comparison | Questions | Difference | 95% interval | p (sign-flip) | Better / worse / same |\n|---|---|---|---|---|---|")
                for v in others:
                    line = _paired_line("shipped", ans["shipped"], v, ans[v], "correct", answerable)
                    if line:
                        w(line)
                w("")
            g = score.per_case(ans["shipped"], "grounded", answerable + unanswerable)[1]
            if g:
                cp = score.per_case(ans["shipped"], "citation_precision", answerable + unanswerable)[1]
                claims = sum(m.get("n_claims", 0) for m in ans["shipped"].values())
                unsup = sum(m.get("unsupported_claims", 0) for m in ans["shipped"].values())
                w(f"Grounding, shipped pipeline: {_cell(g)} of answers contain no claim that the passages fail to state. "
                  f"Of {claims} factual claims checked, {unsup} had no supporting passage. "
                  f"Where a claim carries a citation, the cited passage states it in {_cell(cp)} of answers' claims.\n")
            if "shipped" in ret:
                w("What happened on each answerable question (shipped pipeline, share of runs):\n")
                w("| Outcome | Share |\n|---|---|")
                counts = Counter()
                for key, a in ans["shipped"].items():
                    if key in ret["shipped"] and key[0] in set(answerable):
                        o = score.outcome(ret["shipped"][key], a)
                        if o:
                            counts[o] += 1
                total = sum(counts.values())
                for key, label in score.OUTCOMES:
                    w(f"| {label} | {stats.fmt_pct(counts[key] / total) if total else 'n/a'} ({counts[key]}) |")
                w("")
            lat = [m["latency_s"] for m in ans["shipped"].values() if m["status"] == "ok" and m["latency_s"]]
            cost = [m["cost_usd"] for m in ans["shipped"].values() if m["status"] == "ok" and m["cost_usd"]]
            if lat:
                w(f"Cost and latency, shipped pipeline, answer call only: median {median(lat):.1f} s "
                  f"(90th percentile {sorted(lat)[int(len(lat) * 0.9)]:.1f} s), mean ${mean(cost):.4f} per answer.\n")
            sub = score.per_case(ans["shipped"], "legacy_substring", answerable)
            if sub[0]:
                jv = dict(zip(*score.per_case(ans["shipped"], "correct", answerable)[:2]))
                both = [(s, jv[i]) for i, s in zip(sub[0], sub[1]) if i in jv]
                agree = sum((a >= 0.5) == (b >= 0.5) for a, b in both)
                w(f"Old substring grader against the judge on the {len(both)} legacy questions: they agree on {agree}. "
                  f"Substring passes {sum(a >= 0.5 for a, _ in both)}, judge passes {sum(b >= 0.5 for _, b in both)}.\n")

    # ── validity checks ──
    w("## Checks on the eval itself\n")
    if "closed_book" in ans:
        ids, vals, _ = score.per_case(ans["closed_book"], "correct", answerable)
        if ids:
            w(f"- Closed book (no retrieval, same model): {_cell(vals)} of answerable questions answered correctly "
              "from memory alone. The gap to the shipped pipeline is what the library contributes.")
    sp = suite.work / "set_stats.json"
    if sp.exists():
        d = json.loads(sp.read_text())
        w(f"- Question set, model-free checks: `{json.dumps({k: d[k] for k in ('duplicate_questions', 'lexical_overlap_with_gold_passage', 'focus_position_in_document', 'audit')})}`")
    for name, label in [("judge_selftest.json", "Judge self-test (reference answers must pass; empty, \"I don't know\" and "
                                                "wrong-question answers must fail)"),
                        ("qrels_validation.json", "Relevance judge against the stronger model"),
                        ("calibration.json", "Judge against blind human labels")]:
        p = suite.work / name
        if p.exists():
            d = json.loads(p.read_text())
            d.pop("failures", None)
            w(f"- {label}: `{json.dumps(d)}`")
    for p in sorted(suite.work.glob("judge_consistency_*.json")):
        w(f"- Judge graded twice ({p.stem.replace('judge_consistency_', '')}): `{json.dumps(json.loads(p.read_text()))}`")
    ledger = Ledger(suite.dir / "spend.jsonl", math.inf)
    stages = ledger.by_stage()
    if stages:
        w(f"- API spend recorded for this suite: ${sum(s['cost_usd'] for s in stages.values()):.2f} over "
          f"{sum(s['calls'] for s in stages.values())} calls.")
    w("")
    return "\n".join(L)


def write(suite: Suite, split: str) -> None:
    text = build(suite, split)
    out = suite.dir / f"RESULTS.{split}.md"
    out.write_text(text)
    print(text)
    print(f"\nwritten to {out}")
