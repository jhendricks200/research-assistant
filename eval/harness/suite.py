"""
A suite is one evaluation: a question set, its relevance judgments, its runs and its
report, all under eval/suites/<name>/. This module owns the file layout and the case
schema, and gives the rest of the harness one way to reach the library under test.

Case schema (cases.jsonl, one JSON object per line):

  id                 stable identifier, prefixed by stratum
  split              "dev" (may be read while tuning) or "test" (sealed, see PREREGISTRATION.md)
  kind               "answerable" or "unanswerable"
  tags               tags[0] is the stratum; further tags are question type and flags
  question           what the user types
  reference_answer   a correct answer written from the source (empty for unanswerable)
  key_facts          atomic statements a correct answer must convey; the grader checks each one
  gold_sources       files that were used to write the question
  gold_passage_ids   passages holding the evidence quotes, verified by exact text match
  evidence           [{"chunk_id", "quote"}] verbatim quotes that support the key facts
  why_hard           one sentence a person can check, on what makes the case difficult
  provenance         where the case came from, which model wrote it, who reviewed it
  unanswerable       for kind "unanswerable": {"type", "absent_fact", "note"}
  legacy_facts       optional substring alternatives from the original grader, kept for comparison
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SUITES = ROOT / "eval" / "suites"

REQUIRED = ("id", "split", "kind", "tags", "question", "key_facts", "gold_sources", "provenance")

_write_lock = threading.Lock()


class Suite:
    def __init__(self, name: str):
        self.name = name
        self.dir = SUITES / name
        if not (self.dir / "suite.json").exists():
            raise SystemExit(f"no suite at {self.dir}; create suite.json first (see eval/README.md)")
        self.cfg = json.loads((self.dir / "suite.json").read_text())
        self.work = self.dir / "work"
        self.work.mkdir(exist_ok=True)

    # ── files ──────────────────────────────────────────────────────────────
    @property
    def cases_path(self) -> Path:
        return self.dir / "cases.jsonl"

    @property
    def qrels_path(self) -> Path:
        return self.dir / "qrels.jsonl"

    def run_dir(self, variant: str, split: str) -> Path:
        d = self.dir / "runs" / variant / split
        (d / "traces").mkdir(parents=True, exist_ok=True)
        return d

    def model(self, role: str) -> str:
        return self.cfg["models"][role]

    # ── cases ──────────────────────────────────────────────────────────────
    def cases(self, split: str | None = None) -> list[dict]:
        rows = read_jsonl(self.cases_path)
        for r in rows:
            validate_case(r)
        ids = [r["id"] for r in rows]
        assert len(ids) == len(set(ids)), "duplicate case ids"
        return [r for r in rows if split in (None, "all") or r["split"] == split]

    def split_sha(self, split: str) -> str:
        """Fingerprint of a split's cases, used to seal the held-out set."""
        payload = json.dumps(sorted(self.cases(split), key=lambda c: c["id"]), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()

    def apply_aliases(self, results: list[dict]) -> list[dict]:
        """An index built before a metadata field was renamed still reads correctly:
        suite.json maps the name the app expects to the name the index has."""
        aliases = self.cfg.get("metadata_aliases") or {}
        for r in results:
            meta = r.get("metadata") or {}
            for want, have in aliases.items():
                if want not in meta and have in meta:
                    meta[want] = meta[have]
        return results


def validate_case(c: dict) -> None:
    missing = [k for k in REQUIRED if k not in c]
    if missing:
        raise ValueError(f"case {c.get('id')!r} is missing {missing}")
    if c["split"] not in ("dev", "test"):
        raise ValueError(f"case {c['id']}: split must be dev or test")
    if c["kind"] == "answerable" and not (c["key_facts"] and c["gold_sources"]):
        raise ValueError(f"case {c['id']}: an answerable case needs key_facts and gold_sources")
    if c["kind"] == "unanswerable" and (c["key_facts"] or c["gold_sources"]):
        raise ValueError(f"case {c['id']}: an unanswerable case must not carry key_facts or gold_sources")
    if c["kind"] not in ("answerable", "unanswerable"):
        raise ValueError(f"case {c['id']}: unknown kind {c['kind']!r}")


# ── jsonl helpers ──────────────────────────────────────────────────────────

def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def append_jsonl(path: Path, row: dict) -> None:
    """Rows are written as each one completes, so a crash never costs finished work."""
    with _write_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    tmp.replace(path)


def done_keys(path: Path, *fields: str) -> set[tuple]:
    return {tuple(r[f] for f in fields) for r in read_jsonl(path)}


# ── the library under test ─────────────────────────────────────────────────

def app():
    """Import the app's modules (they read .env on import). Returns a namespace of them."""
    import chat
    import config
    import embedder
    import query_rewriter
    from types import SimpleNamespace
    _share_collection(embedder)
    return SimpleNamespace(chat=chat, config=config, embedder=embedder, query_rewriter=query_rewriter)


_collection_lock = threading.Lock()


def _share_collection(embedder) -> None:
    """The app opens a new Chroma client on every call, which is fine for one request at a
    time. The harness works on many cases at once, and Chroma clients cannot be constructed
    concurrently, so here the collection is opened once and shared by every thread."""
    if getattr(embedder._get_collection, "_shared", False):
        return
    original, cache = embedder._get_collection, {}

    def shared():
        with _collection_lock:
            if "c" not in cache:
                cache["c"] = original()
            return cache["c"]

    shared._shared = True
    shared.__wrapped__ = original
    embedder._get_collection = shared


def corpus_fingerprint() -> dict:
    """Count and a hash of every passage id, so a run can prove which index it measured."""
    emb = app().embedder
    coll = emb._get_collection()
    total, ids = coll.count(), []
    for off in range(0, total, 5000):
        ids.extend(coll.get(limit=5000, offset=off, include=[])["ids"])
    digest = hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()
    cfg = app().config
    return {"collection": emb.collection_name(), "embed_model": cfg.EMBED_MODEL or "all-MiniLM-L6-v2 (built-in)",
            "passages": total, "ids_sha256": digest,
            "keyword_index": emb.KEYWORD_INDEX_PATH.exists(),
            "chunk_size_tokens": cfg.CHUNK_SIZE_TOKENS, "contextual_chunks": cfg.CONTEXTUAL_CHUNKS}


def assert_corpus(suite: Suite) -> dict:
    """Refuse to score against an index other than the one the questions were written for."""
    path = suite.dir / "corpus.json"
    now = corpus_fingerprint()
    if not path.exists():
        raise SystemExit("no corpus.json yet; run `snapshot` first")
    was = json.loads(path.read_text())
    if (was["passages"], was["ids_sha256"]) != (now["passages"], now["ids_sha256"]):
        raise SystemExit(
            f"index changed since the snapshot ({was['passages']} passages then, {now['passages']} now). "
            "Point CHROMA_PATH at the frozen copy, or re-run `snapshot` and rebuild the relevance judgments.")
    if not now["keyword_index"]:
        raise SystemExit("keyword index missing; run `python main.py keywords` against this index first")
    return now


def budget_cap(default: float = 0.0) -> float:
    return float(os.environ.get("EVAL_BUDGET_USD", default))
