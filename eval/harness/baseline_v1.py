"""
The search pipeline as it shipped before the multilingual rebuild, frozen.

The app's own retrieval code moved on, so a comparison against "what it did before"
cannot call the app any more. This module is a verbatim copy of the old logic, kept
only so the evaluation can run the old and new pipelines on the same questions:

  rewrite     the old rewriter prompt: a standalone question and two English variations
  search      all-MiniLM-L6-v2 vectors plus an ASCII-only keyword match, fused by rank,
              at most three passages of the dominant source type, a 1.5x boost for the
              owner's own writing, 8 passages returned

It reads the index the old app wrote: the collection named COLLECTION_NAME with Chroma's
built-in embedder, and `keyword_index.sqlite` beside it. Nothing here is used by the app.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from pathlib import Path

N_RESULTS = 8
RRF_K = 60
RETRIEVE_PER_QUERY = 20
MIN_SIMILARITY = 0.2
# Source balancing as the old app had it: on, cap 3 and boost 1.5 unless .env said otherwise.
# These are the names the old app read; the current app reads different ones.
CAPPED_TYPE = "report"
REPORT_CAP = 3
OWN_TYPES = {"article", "analysis"}
OWN_BOOST = 1.5


def _load_settings() -> None:
    """Read the old settings after the app's config has loaded .env."""
    global CAPPED_TYPE, REPORT_CAP, OWN_TYPES, OWN_BOOST
    import config  # noqa: F401 - loads .env
    CAPPED_TYPE = os.environ.get("CAPPED_SOURCE_TYPE", "report")
    REPORT_CAP = int(os.environ.get("CAPPED_SOURCE_MAX", "3"))
    OWN_TYPES = set(filter(None, os.environ.get("BOOSTED_SOURCE_TYPES", "article,analysis").split(",")))
    OWN_BOOST = float(os.environ.get("BOOST_FACTOR", "1.5"))
_N_VARIATIONS = 3

SYSTEM = """\
You rewrite research questions into retrieval queries for a vector database \
of documents, notes and reference material.

Given a user question (and optionally recent conversation history), return a \
JSON object with this exact shape:

{
  "standalone": "<the question rewritten so it makes sense without history \
- resolve pronouns, fill in referents>",
  "variations": [
    "<alternate phrasing #1 - expand acronyms, swap synonyms>",
    "<alternate phrasing #2 - surface named entities / proper nouns>"
  ]
}

Rules:
- standalone MUST be a complete question, answerable without seeing prior turns.
- Each variation should retrieve DIFFERENT but related chunks - vary the \
vocabulary, not just word order.
- Expand well-known acronyms (RAG → retrieval-augmented generation; \
BM25 → keyword ranking).
- If the question uses an informal or shortened name for something, include \
the full name in at least one variation.
- Keep each query under 25 words.
- Return ONLY valid JSON. No markdown fences, no explanation."""

_KW_STOP = set("""a an and are as at be been but by can could did do does for from had has have how i if in into is it its
of on or our so than that the their them then there these they this to too was we were what when where which who whom
why will with would you your about any also just more most not only other some such tell me us after before over""".split())


def _extract_json(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                return None
        return None


def rewrite(client, question: str) -> list[str]:
    """The old rewriter, with one difference: a failed call raises, because an evaluation
    must not quietly score the fallback."""
    import config
    question = question.strip()
    response = client.messages.create(
        model=config.AUTOTAG_MODEL, max_tokens=400, system=SYSTEM,
        messages=[{"role": "user", "content": f"Current question: {question}"}], **config.HAIKU_PARAMS)
    data = _extract_json(config.text_of(response))
    if not data or not isinstance(data, dict):
        return [question]
    queries = []
    standalone = (data.get("standalone") or "").strip()
    if standalone:
        queries.append(standalone)
    for var in data.get("variations") or []:
        if isinstance(var, str) and var.strip():
            queries.append(var.strip())
    seen, deduped = set(), []
    for q in queries:
        if q.lower() in seen:
            continue
        seen.add(q.lower())
        deduped.append(q)
        if len(deduped) >= _N_VARIATIONS:
            break
    if question.lower() not in seen:
        deduped.append(question)
    return deduped or [question]


_lock = threading.Lock()
_state: dict = {}


def _collection():
    with _lock:
        if "coll" not in _state:
            import chromadb
            from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
            import config
            _load_settings()
            client = chromadb.PersistentClient(path=config.CHROMA_PATH)
            _state["coll"] = client.get_collection(name=config.COLLECTION_NAME,
                                                   embedding_function=DefaultEmbeddingFunction())
        return _state["coll"]


def _kw_path() -> Path:
    import config
    import embedder
    if embedder.builtin():  # the app is still on the built-in model: same keyword index file
        return embedder.KEYWORD_INDEX_PATH
    return Path(config.CHROMA_PATH) / "keyword_index.sqlite"


def available() -> bool:
    try:
        return _collection().count() > 0 and _kw_path().exists()
    except Exception:  # noqa: BLE001 - no old index beside the new one
        return False


def _kw_search(conn: sqlite3.Connection, query: str, n: int) -> list[str]:
    toks = [t for t in re.findall(r"[A-Za-z0-9]+", query.lower()) if len(t) >= 3 and t not in _KW_STOP]
    if not toks:
        return []
    expr = " OR ".join(f'"{t}"' for t in dict.fromkeys(toks))
    rows = conn.execute("select cid from chunks where chunks match ? order by bm25(chunks) limit ?", (expr, n)).fetchall()
    return [r[0] for r in rows]


def search(queries: list[str], n_results: int = N_RESULTS) -> list[dict]:
    collection = _collection()
    fused: dict[str, dict] = {}
    kw_conn = sqlite3.connect(f"file:{_kw_path()}?mode=ro", uri=True, timeout=10)
    for query in queries:
        q = (query or "").strip()
        if not q:
            continue
        got = collection.query(query_texts=[q], n_results=min(RETRIEVE_PER_QUERY, collection.count()))
        for rank in range(1, len(got["ids"][0]) + 1):
            i = rank - 1
            distance = got["distances"][0][i]
            if 1.0 - distance < MIN_SIMILARITY:
                continue
            cid = got["ids"][0][i]
            contribution = 1.0 / (RRF_K + rank)
            if cid in fused:
                fused[cid]["fused_score"] += contribution
                fused[cid]["distance"] = min(fused[cid]["distance"], distance)
            else:
                fused[cid] = {"id": cid, "text": got["documents"][0][i], "metadata": got["metadatas"][0][i],
                              "distance": distance, "fused_score": contribution}
        for rank, cid in enumerate(_kw_search(kw_conn, q, RETRIEVE_PER_QUERY), start=1):
            contribution = 1.0 / (RRF_K + rank)
            if cid in fused:
                fused[cid]["fused_score"] += contribution
            else:
                fused[cid] = {"id": cid, "fused_score": contribution, "distance": 1.0}
    kw_conn.close()
    missing = [cid for cid, v in fused.items() if "metadata" not in v]
    if missing:
        got = collection.get(ids=missing, include=["documents", "metadatas"])
        found = {cid: (doc, meta) for cid, doc, meta in zip(got["ids"], got["documents"], got["metadatas"])}
        for cid in missing:
            if cid in found:
                fused[cid]["text"], fused[cid]["metadata"] = found[cid]
            else:
                del fused[cid]
    if OWN_BOOST != 1.0:
        for v in fused.values():
            if v["metadata"].get("source_type") in OWN_TYPES:
                v["fused_score"] *= OWN_BOOST
    ranked = sorted(fused.values(), key=lambda h: h["fused_score"], reverse=True)
    out, n_reports = [], 0
    for h in ranked:
        if h["metadata"].get("source_type") == CAPPED_TYPE:
            if n_reports >= REPORT_CAP:
                continue
            n_reports += 1
        out.append(h)
        if len(out) == n_results:
            break
    return out
