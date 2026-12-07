"""
Retrieval runs. Each (question, run) gets its own query plan from the app's rewriter,
cached and shared by every variant, so variants are compared on identical queries (a
paired design) while repeated runs still expose how much the rewrite step alone moves
the result.

Retrieval calls the app's own `chat.retrieve`. A variant is nothing more than the
keyword arguments that switch individual features of `embedder.search_multi` off.
The one exception is `baseline_v1`, the pipeline as it shipped before the multilingual
rebuild, which lives frozen in `baseline_v1.py` and gets its own rewrites from the old
prompt.
"""
from __future__ import annotations

import time

from . import baseline_v1
from .build import pmap
from .llm import HarnessError, MeteredClient
from .suite import Suite, app, append_jsonl, done_keys, read_jsonl

# "shipped" passes no overrides at all: it is whatever the app does by default.
VARIANTS: dict[str, dict] = {
    "shipped": {},
    "baseline_v1": dict(_v1=True),
    # Ablations of the shipped pipeline: one feature off at a time.
    "top8": dict(_n=8),                                 # same search, 8 passages instead of the default
    "vector": dict(keyword=False),
    "bm25": dict(vector=False),
    "equal_weight": dict(keyword_weight=1.0),
    "no_translation": dict(_no_translation=True),
    "shipped_no_rewrite": dict(_no_rewrite=True),
    "balanced": dict(report_cap=3, own_boost=1.5),      # source balancing, as the old default had it
}


def _cached(suite: Suite, client: MeteredClient, cases: list[dict], reps: int, fname: str, stage: str, fn,
            workers: int = 6) -> dict:
    path = suite.work / fname
    have = {(r["id"], r["rep"]): r["queries"] for r in read_jsonl(path)}
    todo = [(c, k) for c in cases for k in range(reps) if (c["id"], k) not in have]

    def one(item):
        c, _ = item
        client.stage(stage)
        queries = fn(c["question"])
        if client.last_error is not None:
            # The rewriter falls back to the bare question when its call fails. In production
            # that is right; in an eval it would quietly score a degraded pipeline.
            raise client.last_error
        return queries

    for (c, k), queries, err in pmap(one, todo, workers):
        if err:
            append_jsonl(suite.work / "errors.jsonl", {"stage": stage, "id": c["id"], "rep": k,
                                                      "class": err.failure_class, "error": str(err)})
            continue
        append_jsonl(path, {"id": c["id"], "rep": k, "queries": queries})
        have[(c["id"], k)] = queries
    return have


def rewrites(suite: Suite, client: MeteredClient, cases: list[dict], reps: int) -> dict:
    """One query plan per (question, run), through the app's own rewriter. Cached."""
    a = app()
    a.query_rewriter._client = client  # the app's rewriter now spends through the ledger
    return _cached(suite, client, cases, reps, "plans.jsonl", "rewrite", a.query_rewriter.plan)


def rewrites_v1(suite: Suite, client: MeteredClient, cases: list[dict], reps: int) -> dict:
    """The old rewriter's queries for the frozen baseline. Cached separately."""
    return _cached(suite, client, cases, reps, "rewrites.jsonl", "rewrite:v1",
                   lambda q: baseline_v1.rewrite(client, q))


def search(suite: Suite, question: str, queries, variant: str, n: int | None = None) -> list[dict]:
    a = app()
    spec = dict(VARIANTS[variant])
    if spec.pop("_v1", False):
        return suite.apply_aliases(baseline_v1.search(queries, n_results=n or baseline_v1.N_RESULTS))
    n = spec.pop("_n", n)
    if spec.pop("_no_rewrite", False):
        queries = [question]
    if spec.pop("_no_translation", False) and isinstance(queries, dict):
        drop = {t.lower() for t in queries.get("translations", [])}
        queries = {k: [q for q in v if q.lower() not in drop] for k, v in queries.items()}
    _, results = a.chat.retrieve(question, queries=queries, n_results=n, **spec)
    return suite.apply_aliases(results)


def _slim(results: list[dict]) -> list[dict]:
    return [{"id": r["id"], "text": r["text"], "metadata": r["metadata"],
             "distance": r.get("distance", 1.0), "fused_score": r.get("fused_score")} for r in results]


def _queries_for(suite: Suite, client: MeteredClient, variant: str, cases: list[dict], reps: int) -> dict:
    return (rewrites_v1 if VARIANTS[variant].get("_v1") else rewrites)(suite, client, cases, reps)


def run(suite: Suite, client: MeteredClient, variant: str, split: str, reps: int) -> None:
    """Retrieve for every (question, run) of a split. Resumable; rows are written as they finish."""
    cases = suite.cases(split)
    rw = _queries_for(suite, client, variant, cases, reps)
    path = suite.run_dir(variant, split) / "retrieval.jsonl"
    done = done_keys(path, "id", "rep")
    t0, n = time.time(), 0
    for c in cases:
        for k in range(reps):
            if (c["id"], k) in done:
                continue
            if (c["id"], k) not in rw:
                continue  # its rewrite failed and is in errors.jsonl; a rerun picks it up
            queries = rw[(c["id"], k)]
            try:
                results = search(suite, c["question"], queries, variant)
            except Exception as exc:  # a retrieval crash is plumbing, not a miss
                append_jsonl(suite.work / "errors.jsonl", {"stage": f"retrieve:{variant}", "id": c["id"], "rep": k,
                                                          "class": "harness", "error": repr(exc)[:300]})
                continue
            append_jsonl(path, {"id": c["id"], "rep": k, "variant": variant, "queries": queries,
                                "passages": _slim(results)})
            n += 1
    print(f"{variant}/{split}: {n} new retrievals in {time.time() - t0:.0f}s "
          f"({len(done) + n} of {len(cases) * reps} done)")


def pool(suite: Suite, client: MeteredClient, split: str = "all") -> None:
    """Deep retrieval for the unanswerable cases only: before a case may claim the library
    has no answer, every passage that several different retrievers rank near the top is checked."""
    depth = suite.cfg.get("pool_depth", 20)
    cases = [c for c in suite.cases(split) if c["kind"] == "unanswerable"]
    variants = suite.cfg.get("pool_variants", ["shipped", "vector", "bm25"])
    plans = {v: _queries_for(suite, client, v, cases, 1) for v in variants}
    path = suite.work / "pool.jsonl"
    done = done_keys(path, "id")
    for c in cases:
        if (c["id"],) in done or any((c["id"], 0) not in plans[v] for v in variants):
            continue
        seen: dict = {}
        for variant in variants:
            for r in search(suite, c["question"], plans[variant][(c["id"], 0)], variant, n=depth):
                seen.setdefault(r["id"], r)
        append_jsonl(path, {"id": c["id"], "passages": _slim(list(seen.values()))})
    print(f"pooled {len(cases)} unanswerable cases to depth {depth} per retriever")


__all__ = ["VARIANTS", "run", "pool", "rewrites", "rewrites_v1", "search", "HarnessError"]
