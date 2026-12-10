"""
Offline tests: index the fixture library and check retrieval mechanics.
No API calls. The fixture documents carry full frontmatter, so auto-tagging is skipped.

    python -m pytest tests -q
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "library"
_TMP = tempfile.mkdtemp(prefix="ra-test-")
os.environ.update(
    ANTHROPIC_API_KEY=os.environ.get("ANTHROPIC_API_KEY") or "offline-test-placeholder",
    DOCS_PATH=str(FIXTURES),
    CHROMA_PATH=_TMP,
    COLLECTION_NAME="test_documents",
)
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

import embedder  # noqa: E402
import pipeline  # noqa: E402

embedder.KEYWORD_INDEX_PATH = Path(_TMP) / "keyword_index.sqlite"


@pytest.fixture(scope="module", autouse=True)
def indexed():
    results = pipeline.run_all(FIXTURES)
    assert not any(r.get("tagged") for r in results), "fixtures should not need auto-tagging"
    embedder.build_keyword_index()
    yield


def _sources(hits):
    return [h["metadata"]["source"] for h in hits]


def test_every_fixture_indexed():
    files = {p.name for p in FIXTURES.glob("*.md")}
    stored = {m["source"] for m in embedder.iter_metadatas()}
    assert stored == files


def test_vector_search_finds_the_right_document():
    hits = embedder.search_multi(["Why is my espresso shot sour and fast?"], keyword=False,
                                 report_cap=None, own_boost=1.0)
    assert "espresso-extraction.md" in _sources(hits)


def test_keyword_search_adds_exact_term_matches():
    hits = embedder.search_multi(["Swiss Water Process"], keyword=True)
    assert _sources(hits)[0] == "decaf-process.md"


def test_report_cap_limits_the_dominant_type_when_switched_on():
    assert embedder.REPORT_CAP is None  # source balancing is off unless configured
    uncapped = embedder.search_multi(["equipment sales by quarter market report"], n_results=8)
    assert sum(h["metadata"]["source_type"] == embedder.CAPPED_TYPE for h in uncapped) == 4
    hits = embedder.search_multi(["equipment sales by quarter market report"], n_results=8, report_cap=3)
    assert sum(h["metadata"]["source_type"] == embedder.CAPPED_TYPE for h in hits) <= 3


def test_keyword_lists_can_use_their_own_queries_and_weight():
    # The vector query is off-topic; only the keyword query names the document.
    asked = dict(queries=["burr grinder alignment and retention"], keyword_queries=["Swiss Water Process"], n_results=20)
    rank = lambda **kw: _sources(embedder.search_multi(**asked, **kw)).index("decaf-process.md")
    assert rank(keyword_weight=5.0) < rank(keyword_weight=0.1)
    kw_only = embedder.search_multi(["Swiss Water Process"], vector=False, n_results=3)
    assert _sources(kw_only)[0] == "decaf-process.md"
    assert embedder.search_multi([], keyword_queries=[]) == []


def test_keyword_tokens_cover_every_script():
    assert embedder.kw_tokens("курс евро 中标金额 the rate") == ["курс", "евро", "中标", "标金", "金额", "rate"]


def test_topic_filter_applies_to_keyword_hits():
    hits = embedder.search_multi(["grind finer"], filters=embedder.topic_filter("Espresso"))
    assert hits and all(embedder.matches_topic(h["metadata"]["topics"], "Espresso") for h in hits)


def test_keyword_index_stays_in_step_with_writes():
    import sqlite3
    count = lambda: sqlite3.connect(embedder.KEYWORD_INDEX_PATH).execute(
        "select count(*) from chunks where chunks match 'zqxwvmarker'").fetchone()[0]
    chunks = [{"text": "temporary zqxwvmarker passage", "metadata": {
        "source": "zz-temp.md", "section": "s", "chunk_index": 0, "source_type": "note", "topics": "Temp"}}]
    assert embedder.add_chunks(chunks, "zz-temp.md") == 1
    assert count() == 1
    assert embedder.delete_file("zz-temp.md") == 1
    assert count() == 0


def test_missing_keyword_index_falls_back_to_vector_only(tmp_path):
    saved = embedder.KEYWORD_INDEX_PATH
    embedder.KEYWORD_INDEX_PATH = tmp_path / "missing.sqlite"
    try:
        assert embedder.search_multi(["cold brew steeping time"])
    finally:
        embedder.KEYWORD_INDEX_PATH = saved


class _TinyModel:
    """Stands in for a sentence-transformers model: hashed bag of words, unit length."""

    def encode(self, texts, **kw):
        import re

        import numpy as np
        out = np.zeros((len(texts), 96), dtype="float32")
        for i, t in enumerate(texts):
            for w in re.findall(r"\w+", t.lower()):
                out[i, hash(w) % 96] += 1.0
            out[i] /= max(np.linalg.norm(out[i]), 1e-9)
        return out


def test_reindex_keeps_in_step_with_a_library_ingested_elsewhere(monkeypatch, tmp_path):
    """A second install reads a copy of another install's index and mirrors adds, edits and removals."""
    import chromadb

    import config
    other = chromadb.PersistentClient(path=str(tmp_path / "other"))
    lib = other.create_collection("lib", embedding_function=None)

    def put(ids, texts):
        lib.upsert(ids=ids, documents=texts, embeddings=[[0.1, 0.2, 0.3]] * len(ids),
                   metadatas=[{"source": f"{i}.md", "title": i, "source_type": "report"} for i in ids])

    garbled = "Курс евро на 15 октября.".encode("utf-8").decode("latin-1")
    put(["a", "b", "c"], ["Grinders and burr size.", garbled, "Water hardness and scale."])
    monkeypatch.setattr(config, "EMBED_MODEL", "example/tiny-sync")
    monkeypatch.setattr(embedder, "_model", _TinyModel())
    monkeypatch.setattr(embedder, "KEYWORD_INDEX_PATH", tmp_path / "kw.sqlite")
    monkeypatch.setattr(embedder, "_get_collection", getattr(embedder._get_collection, "__wrapped__", embedder._get_collection))
    try:
        dst = embedder._get_collection()
        assert dst.count() == 0
        assert embedder.reindex("lib", source_path=str(tmp_path / "other")) == 3
        assert dst.get(ids=["b"])["documents"] == ["Курс евро на 15 октября."]
        assert embedder.reindex("lib", source_path=str(tmp_path / "other")) == 0

        put(["a", "d"], ["Grinders, burr size and retention.", "Descaling a kettle with citric acid."])
        lib.delete(ids=["c"])
        assert embedder.reindex("lib", source_path=str(tmp_path / "other")) == 2  # a edited, d new
        assert sorted(dst.get(include=[])["ids"]) == ["a", "b", "d"]
        assert dst.get(ids=["a"])["documents"] == ["Grinders, burr size and retention."]
        hits = embedder.search_multi(["descaling"], keyword_queries=["citric acid"], n_results=2)
        assert hits[0]["metadata"]["source"] == "d.md"
    finally:
        monkeypatch.undo()


def test_another_embedding_model_gets_its_own_index_and_reindex_repairs_text(monkeypatch, tmp_path):
    import config
    russian = "Центральный банк России установил официальный курс евро на 15 октября."
    garbled = russian.encode("utf-8").decode("latin-1")  # how a mis-decoded scrape is stored
    embedder.add_chunks([{"text": garbled, "metadata": {"source": "cbr.md", "title": "CBR", "source_type": "report",
                                                        "section": "(intro)", "chunk_index": 0}}], "cbr.md")
    try:
        before = embedder._get_collection().count()
        monkeypatch.setattr(config, "EMBED_MODEL", "example/tiny-multilingual")
        monkeypatch.setattr(embedder, "_model", _TinyModel())
        monkeypatch.setattr(embedder, "KEYWORD_INDEX_PATH", tmp_path / "kw.sqlite")
        monkeypatch.setattr(embedder, "_get_collection", getattr(embedder._get_collection, "__wrapped__", embedder._get_collection))
        assert embedder.collection_name() == f"{config.COLLECTION_NAME}__tiny-multilingual"
        assert embedder._get_collection().count() == 0  # a new model starts with an empty index of its own
        assert embedder.reindex() == before
        assert embedder.reindex() == 0  # rerunning copies nothing twice
        hits = embedder.search_multi(["euro exchange rate"], keyword_queries=["курс евро"], n_results=3)
        assert hits[0]["text"] == russian  # found by its Russian keywords, stored repaired
        embedder.add_chunks([{"text": "New passage about kettles.", "metadata": {"source": "k.md", "title": "Kettles",
                                                                                "section": "(intro)", "chunk_index": 0}}], "k.md")
        assert embedder._get_collection().count() == before + 1
    finally:
        monkeypatch.undo()
        embedder.delete_file("cbr.md")
