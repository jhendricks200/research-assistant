"""
Answer runs. The answer is produced by the app's own `chat.build_user_message` and
`chat.generate`, so the model, system prompt, effort setting and excerpt format are the
shipped ones by construction (tests/test_eval_harness.py asserts the request is
identical to the one `chat.ask` sends).

Two extra variants are controls, not candidates:
  closed_book  no retrieval at all; shows how much the model already knows, so that
               questions answerable from memory can be told apart
  oracle       the passages holding the evidence, in place of retrieval; an upper
               bound that separates what retrieval loses from what answering loses
"""
from __future__ import annotations

import json

from . import prompts
from .build import passages_by_id, pmap
from .llm import HarnessError, MeteredClient, text_of
from .suite import Suite, app, append_jsonl, done_keys, read_jsonl

CONTROLS = ("closed_book", "oracle")


def _trace(path, system: str, user: str, answer: str) -> None:
    path.write_text(json.dumps([{"role": "system", "content": system}, {"role": "user", "content": user},
                                {"role": "assistant", "content": answer}], ensure_ascii=False, indent=1))


def _answer_one(suite: Suite, client: MeteredClient, variant: str, case: dict, rep: int, passages: list[dict]) -> dict:
    a = app()
    base = {"id": case["id"], "rep": rep, "variant": variant}
    if variant == "closed_book":
        system, user = prompts.CLOSED_BOOK_SYSTEM, case["question"]
        response = client.stage("answer:closed_book").messages.create(
            model=a.config.CHAT_MODEL, max_tokens=a.config.CHAT_MAX_TOKENS, system=system,
            messages=[{"role": "user", "content": user}], **a.config.CHAT_PARAMS)
    else:
        if not passages:
            # The app answers this case without calling the model at all.
            return {**base, "answer": a.chat.NO_RESULTS_ANSWER, "status": "no_passages", "stop_reason": None,
                    "model": None, "usage": {}, "latency_s": 0.0, "attempts": 0, "cost_usd": 0.0}
        system, user = a.chat._SYSTEM, a.chat.build_user_message(case["question"], passages)
        response = a.chat.generate([{"role": "user", "content": user}], client=client.stage(f"answer:{variant}"))
    rec = client.last
    answer = text_of(response)
    status = {"max_tokens": "truncated", "refusal": "refused"}.get(response.stop_reason, "ok")
    if status == "ok" and not answer.strip():
        raise HarnessError("empty_output", f"{case['id']}: the model returned no text")
    run_dir = suite.run_dir(variant, case["split"])
    _trace(run_dir / "traces" / f"{case['id']}_rep{rep}.json", system, user, answer)
    return {**base, "answer": answer, "status": status, "stop_reason": response.stop_reason, "model": rec.model,
            "usage": rec.usage, "latency_s": rec.latency_s, "attempts": rec.attempts, "cost_usd": rec.cost_usd}


def run(suite: Suite, client: MeteredClient, variant: str, split: str, reps: int, workers: int = 6) -> None:
    cases = {c["id"]: c for c in suite.cases(split)}
    run_dir = suite.run_dir(variant, split)
    path = run_dir / "answers.jsonl"
    done = done_keys(path, "id", "rep")
    if variant == "closed_book":
        jobs = [(c, k, []) for c in cases.values() for k in range(reps)]
    elif variant == "oracle":
        gold = passages_by_id([i for c in cases.values() for i in c["gold_passage_ids"]])
        jobs = [(c, k, suite.apply_aliases([gold[i] for i in c["gold_passage_ids"] if i in gold][:8]))
                for c in cases.values() if c["kind"] == "answerable" for k in range(reps)]
    else:
        rows = read_jsonl(run_dir / "retrieval.jsonl")
        if not rows:
            raise SystemExit(f"no retrieval for {variant}/{split}; run `retrieve {variant}` first")
        jobs = [(cases[r["id"]], r["rep"], r["passages"]) for r in rows if r["id"] in cases and r["rep"] < reps]
    todo = [j for j in jobs if (j[0]["id"], j[1]) not in done]
    for (c, k, _), row, err in pmap(lambda j: _answer_one(suite, client, variant, *j), todo, workers):
        if err:
            # Never a row in answers.jsonl: that would block the retry and score plumbing as a wrong answer.
            append_jsonl(run_dir / "errors.jsonl", {"id": c["id"], "rep": k, "stage": "answer",
                                                   "class": err.failure_class, "error": str(err), **err.meta})
        else:
            append_jsonl(path, row)
    print(f"{variant}/{split}: {len(todo)} answers attempted, {len(done_keys(path, 'id', 'rep'))} of {len(jobs)} on disk; "
          f"spend ${client.ledger.total():.2f}")
