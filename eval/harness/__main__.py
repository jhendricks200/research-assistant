"""
    python -m eval.harness <suite> <command> [options]

Building the question set (once per library snapshot):
    snapshot                    fingerprint the index the suite is written against
    legacy FILE [FILE ...]      import hand-written questions from the original harness (dev only)
    sample                      seeded stratified draw of documents (no API calls)
    generate                    write one question per sampled document
    audit                       one isolated auditor call per case
    finalize                    drop broken cases, draw the dev/test split
    repair                      revise the cases the audit flagged, re-verify and re-audit them
    stats                       model-free checks on the question set

Running (dev while iterating; test only after `seal`):
    retrieve VARIANT [...]      --split dev|test --reps N
    pool                        deep retrieval for the unanswerable cases
    qrels                       judge every retrieved passage against the key facts
    qrels-validate              re-judge a sample with the stronger model
    confirm-unanswerable        strong-model check of any passage that seems to answer one
    answer VARIANT [...]        --split --reps   (also: oracle, closed_book)
    judge VARIANT [...]         --split --judges facts,abstain,grounded
    selftest                    known-good and known-bad answers through the judges
    consistency VARIANT         grade a sample twice
    calib-export / calib-score  blind sample for a person to label, then agreement
    seal                        fix the test set and the analysis plan before the first test run
    report                      --split
    spend                       what the suite has cost so far, by stage
    whoami                      organization behind the API key (free call; prints no secret)

Paid commands stop unless a budget is given: --budget 20 or EVAL_BUDGET_USD=20.
The budget is a cap on the suite's total recorded spend, not on one command.
"""
from __future__ import annotations

import argparse
import json
import math
import sys

from . import prereg
from .llm import Ledger, make_client
from .suite import Suite, app, assert_corpus, budget_cap, corpus_fingerprint

PAID = {"legacy", "generate", "audit", "repair", "retrieve", "pool", "qrels", "qrels-validate", "confirm-unanswerable",
        "answer", "judge", "selftest", "consistency"}


def _whoami() -> None:
    import anthropic
    client = anthropic.Anthropic(api_key=app().config.ANTHROPIC_API_KEY)
    raw = client.models.with_raw_response.list(limit=1)
    print("organization id:", raw.headers.get("anthropic-organization-id", "(header not returned)"))
    print("request ok:", raw.status_code == 200)


def main(argv: list[str] | None = None, client=None) -> None:
    p = argparse.ArgumentParser(prog="python -m eval.harness", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("suite")
    p.add_argument("command")
    p.add_argument("args", nargs="*")
    p.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    p.add_argument("--reps", type=int, default=None)
    p.add_argument("--judges", default="facts,abstain")
    p.add_argument("--budget", type=float, default=None)
    p.add_argument("--n", type=int, default=None)
    a = p.parse_args(argv)
    cmd = a.command

    if cmd == "whoami":
        return _whoami()
    suite = Suite(a.suite)
    reps = a.reps or suite.cfg.get("reps", {}).get(a.split, 1)

    if cmd in PAID:
        if client is None:
            cap = a.budget if a.budget is not None else budget_cap()
            if cap <= 0:
                raise SystemExit(f"`{cmd}` calls the API. Give a spend cap first: --budget DOLLARS")
            client = make_client(Ledger(suite.dir / "spend.jsonl", cap), app().config.ANTHROPIC_API_KEY)
        print(f"spend so far ${client.ledger.total():.2f} of cap ${client.ledger.cap_usd:.2f}")

    if cmd == "snapshot":
        fp = corpus_fingerprint()
        (suite.dir / "corpus.json").write_text(json.dumps(fp, indent=1))
        print(json.dumps(fp, indent=1))
        return
    if cmd == "spend":
        stages = Ledger(suite.dir / "spend.jsonl", math.inf).by_stage()
        for s, v in sorted(stages.items(), key=lambda kv: -kv[1]["cost_usd"]):
            print(f"{s:24} {v['calls']:6} calls  ${v['cost_usd']:.2f}")
        print(f"{'total':24} {sum(v['calls'] for v in stages.values()):6} calls  "
              f"${sum(v['cost_usd'] for v in stages.values()):.2f}")
        return

    from . import answer, build, calibrate, judge, qrels, report, retrieval, setstats

    if cmd in ("retrieve", "pool", "qrels", "answer", "judge", "consistency", "report", "confirm-unanswerable"):
        if cmd != "report":
            assert_corpus(suite)
        prereg.guard(suite, a.split if cmd not in ("pool", "confirm-unanswerable") else "dev", " ".join(sys.argv[1:] if argv is None else argv))

    if cmd == "legacy":
        build.import_legacy(suite, client, a.args)
    elif cmd == "sample":
        build.sample(suite)
    elif cmd == "generate":
        build.generate(suite, client)
    elif cmd == "audit":
        build.audit(suite, client)
    elif cmd == "finalize":
        if (suite.dir / "prereg.json").exists():
            raise SystemExit("the suite is sealed; its questions can no longer change")
        build.finalize(suite)
    elif cmd == "repair":
        if (suite.dir / "prereg.json").exists():
            raise SystemExit("the suite is sealed; its questions can no longer change")
        build.repair(suite, client)
    elif cmd == "stats":
        setstats.compute(suite)
    elif cmd == "retrieve":
        for v in a.args:
            if v not in retrieval.VARIANTS:
                raise SystemExit(f"unknown variant {v!r}; choose from {', '.join(retrieval.VARIANTS)}")
            retrieval.run(suite, client, v, a.split, reps)
    elif cmd == "pool":
        retrieval.pool(suite, client, "all")
    elif cmd == "qrels":
        qrels.judge(suite, client, a.split)
    elif cmd == "qrels-validate":
        qrels.validate(suite, client, a.n or 150)
    elif cmd == "confirm-unanswerable":
        qrels.confirm_unanswerable(suite, client)
    elif cmd == "answer":
        for v in a.args:
            answer.run(suite, client, v, a.split, reps)
    elif cmd == "judge":
        for v in a.args:
            judge.run(suite, client, v, a.split, tuple(a.judges.split(",")))
    elif cmd == "selftest":
        if judge.selftest(suite, client, a.n or 8)["failures"]:
            raise SystemExit("judge self-test failed; fix the grader before grading anything")
    elif cmd == "consistency":
        judge.consistency(suite, client, a.args[0], a.split, a.n or 30)
    elif cmd == "calib-export":
        calibrate.export(suite, a.args[0] if a.args else "shipped", "dev", a.n or 24)
    elif cmd == "calib-score":
        calibrate.score(suite, a.args[0])
    elif cmd == "seal":
        assert_corpus(suite)
        prereg.seal(suite)
    elif cmd == "report":
        report.write(suite, a.split)
    else:
        raise SystemExit(f"unknown command {cmd!r}\n{__doc__}")


if __name__ == "__main__":
    main()
