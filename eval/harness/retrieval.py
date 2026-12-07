"""
Retrieval runs. Each (question, run) gets its own query rewrite, cached and shared by
every variant, so variants are compared on identical queries (a paired design) while
repeated runs still expose how much the rewrite step alone moves the result.

Retrieval calls the app's own `chat.retrieve`. A variant is nothing more than the
keyword arguments that switch individual features of `embedder.search_multi` off.
"""
from __future__ import annotations

import time

from .build import pmap
from .llm import HarnessError, MeteredClient
from .suite import Suite, app, append_jsonl, done_keys, read_jsonl

N_FINAL = 8

# "shipped" passes no overrides at all: it is whatever the app does by default.
VARIANTS: dict[str, dict] = {
    "shipped": {},
    "vector": dict(keyword=False, report_cap=None, own_boost=1.0),
    "hybrid": dict(keyword=True, report_cap=None, own_boost=1.0),
    "vector_balance": dict(keyword=False),
    "bm25": dict(keyword=True, report_cap=None, own_boost=1.0, _no_vector=True),
    "shipped_no_rewrite": dict(_no_rewrite=True),
    # Heavier options that were tested and not adopted; need requirements-eval.txt.
    "shipped_rerank": dict(_legacy=dict(keyword=True, balance=True, rerank=True)),
    "bge_shipped": dict(_legacy=dict(keyword=True, balance=True, embed="bge")),
}


def rewrites(suite: Suite, client: MeteredClient, cases: list[dict], reps: int, workers: int = 6) -> dict:
    """One Haiku rewrite per (question, run), through the app's own rewriter. Cached."""
    path = suite.work / "rewrites.jsonl"
    have = {(r["id"], r["rep"]): r["queries"] for r in read_jsonl(path)}
    a = app()
    a.query_rewriter._client = client  # the app's rewriter now spends through the ledger
    todo = [(c, k) for c in cases for k in range(reps) if (c["id"], k) not in have]

    def one(item):
        c, k = item
        client.stage("rewrite")
        queries = a.query_rewriter.rewrite(c["question"])
        if client.last_error is not None:
            # The rewriter falls back to the bare question when its call fails. In production
            # that is right; in an eval it would quietly score a degraded pipeline.
            raise client.last_error
        return queries

    for (c, k), queries, err in pmap(one, todo, workers):
        if err:
            append_jsonl(suite.work / "errors.jsonl", {"stage": "rewrite", "id": c["id"], "rep": k,
                                                      "class": err.failure_class, "error": str(err)})
            continue
        append_jsonl(path, {"id": c["id"], "rep": k, "queries": queries})
        have[(c["id"], k)] = queries
    return have


def search(suite: Suite, question: str, queries: list[str], variant: str, n: int = N_FINAL) -> list[dict]:
    a = app()
    spec = dict(VARIANTS[variant])
    if spec.pop("_no_rewrite", False):
        queries = [question]
    if "_legacy" in spec:
        import importlib
        legacy = importlib.import_module("eval.run_eval")
        legacy.N_FINAL = n
        results = legacy.retrieve(queries, **spec["_legacy"])
    elif spec.pop("_no_vector", False):
        original = a.embedder.search
        a.embedder.search = lambda *args, **kw: []
        try:
            _, results = a.chat.retrieve(question, queries=queries, n_results=n, **spec)
        finally:
            a.embedder.search = original
    else:
        _, results = a.chat.retrieve(question, queries=queries, n_results=n, **spec)
    return suite.apply_aliases(results)


def _slim(results: list[dict]) -> list[dict]:
    return [{"id": r["id"], "text": r["text"], "metadata": r["metadata"],
             "distance": r.get("distance", 1.0), "fused_score": r.get("fused_score")} for r in results]


def run(suite: Suite, client: MeteredClient, variant: str, split: str, reps: int) -> None:
    """Retrieve for every (question, run) of a split. Resumable; rows are written as they finish."""
    cases = suite.cases(split)
    rw = rewrites(suite, client, cases, reps)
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
    rw = rewrites(suite, client, cases, 1)
    path = suite.work / "pool.jsonl"
    done = done_keys(path, "id")
    for c in cases:
        if (c["id"],) in done or (c["id"], 0) not in rw:
            continue
        seen: dict = {}
        for variant in suite.cfg.get("pool_variants", ["vector", "bm25", "hybrid", "shipped"]):
            for r in search(suite, c["question"], rw[(c["id"], 0)], variant, n=depth):
                seen.setdefault(r["id"], r)
        append_jsonl(path, {"id": c["id"], "passages": _slim(list(seen.values()))})
    print(f"pooled {len(cases)} unanswerable cases to depth {depth} per retriever")


__all__ = ["VARIANTS", "N_FINAL", "run", "pool", "rewrites", "search", "HarnessError"]
