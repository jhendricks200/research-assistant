"""
Sealing the held-out split.

`seal` runs once, after the question set and the graders are final and before anything
has been run on the test split. It writes prereg.json: a fingerprint of the test
questions, the index, the models, the number of runs, and the comparisons that will be
read as confirmatory. From then on every command that touches the test split is checked
against the seal and logged to test_runs.jsonl, so the report can state how many times
the held-out set was looked at, and anyone can see if the questions changed afterwards.
"""
from __future__ import annotations

import json
import subprocess
import time

from .suite import ROOT, Suite, append_jsonl, read_jsonl


def _commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=10).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def seal(suite: Suite) -> dict:
    path = suite.dir / "prereg.json"
    if path.exists():
        raise SystemExit("already sealed; the seal is written once and never replaced")
    touched = [str(p.relative_to(suite.dir)) for p in (suite.dir / "runs").glob("*/test/*.jsonl") if p.stat().st_size]
    if touched:
        raise SystemExit(f"cannot seal: the test split already has output ({touched[:3]})")
    corpus = json.loads((suite.dir / "corpus.json").read_text())
    cases = suite.cases("test")
    plan = suite.cfg["prereg"]
    record = {
        "sealed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "harness_commit": _commit(),
        "test_sha256": suite.split_sha("test"),
        "dev_sha256": suite.split_sha("dev"),
        "test_cases": {"answerable": sum(c["kind"] == "answerable" for c in cases),
                       "unanswerable": sum(c["kind"] == "unanswerable" for c in cases)},
        "corpus": {k: corpus[k] for k in ("collection", "passages", "ids_sha256")},
        "models": suite.cfg["models"],
        "runs_per_question": plan["reps"],
        "confirmatory": plan["confirmatory"],
        "everything_else": "exploratory; reported with intervals, not used to claim a difference",
        "stopping_rule": "The test split is run once per variant listed here. No setting is changed after "
                         "any test result is seen. Reruns only fill rows lost to API errors.",
    }
    path.write_text(json.dumps(record, indent=1))
    print(json.dumps(record, indent=1))
    return record


def guard(suite: Suite, split: str, command: str) -> None:
    """Called by every command given --split test (or all)."""
    if split not in ("test", "all"):
        return
    path = suite.dir / "prereg.json"
    if not path.exists():
        raise SystemExit("the test split is sealed until `seal` has been run; use --split dev")
    record = json.loads(path.read_text())
    if record["test_sha256"] != suite.split_sha("test"):
        raise SystemExit("the test questions differ from the sealed set; refusing to run")
    append_jsonl(suite.dir / "test_runs.jsonl", {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                 "command": command, "commit": _commit()})


def summary(suite: Suite) -> str | None:
    path = suite.dir / "prereg.json"
    if not path.exists():
        return None
    r = json.loads(path.read_text())
    log = read_jsonl(suite.dir / "test_runs.jsonl")
    intact = r["test_sha256"] == suite.split_sha("test")
    lines = [f"Sealed {r['sealed_at']} at commit `{r['harness_commit'][:10]}`, before any run on this split. "
             f"Test-set fingerprint `{r['test_sha256'][:12]}` "
             f"({'matches the questions scored here' if intact else 'DOES NOT MATCH the questions scored here'}). "
             f"{r['runs_per_question']} runs per question. Commands that touched the split since: {len(log)} "
             "(listed in `test_runs.jsonl`).", "", "Confirmatory comparisons, fixed in advance:", ""]
    lines += [f"- {c['name']}: {c['claim']}" for c in r["confirmatory"]]
    lines += ["", "Every other number on this page is exploratory."]
    return "\n".join(lines)
