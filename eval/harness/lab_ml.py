"""
Multilingual retrieval lab. Prototype of the next search pipeline, measured before any
of it is moved into the app.

    python -m eval.harness.lab_ml <suite> dump       copy every passage out of the index, repairing mis-decoded text
    python -m eval.harness.lab_ml <suite> census     what languages the library is written in, by source type
    python -m eval.harness.lab_ml <suite> kwbuild    keyword index over the repaired text, all scripts
    python -m eval.harness.lab_ml <suite> embed      embed every passage with a multilingual model (local, resumable)
    python -m eval.harness.lab_ml <suite> rewrite2 --budget N   query rewrites that include translations (paid, cents)
    python -m eval.harness.lab_ml <suite> deep2      deep candidate lists for every query from both new indexes
    python -m eval.harness.lab_ml <suite> rerank     cross-encoder scores for the fused candidate pool (local)
    python -m eval.harness.lab_ml <suite> sim2       replay fusion settings; free
    python -m eval.harness.lab_ml <suite> adopt      write the app's index for EMBED_MODEL from the vectors above
    python -m eval.harness.lab_ml <suite> verify --budget N [--n K]   the practice questions through the app itself (paid, cents)

Only `rewrite2` and `verify` call a paid API. Everything else runs on this machine.
Like `lab`, this reads both splits and is a tuning tool, never a held-out result.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict
from statistics import mean

from . import qrels as qrels_mod
from .lab import RRF_K, _lab, cover_of
from .suite import Suite, app, append_jsonl, read_jsonl, write_jsonl

EMBED_MODEL = os.environ.get("LAB_EMBED_MODEL", "BAAI/bge-m3")
RERANK_MODEL = os.environ.get("LAB_RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
MAX_TOKENS = 512

# ── corpus copy ────────────────────────────────────────────────────────────


def _db(suite: Suite) -> sqlite3.Connection:
    conn = sqlite3.connect(_lab(suite) / "corpus.sqlite", timeout=60)
    conn.execute("create table if not exists p(n integer primary key, id text unique, source text, stype text, "
                 "title text, text text, kind text, script text)")
    return conn


def dump(suite: Suite) -> None:
    import textfix
    coll = app().embedder._get_collection()
    conn = _db(suite)
    total = coll.count()
    if conn.execute("select count(*) from p").fetchone()[0] == total:
        print(f"corpus copy already holds {total} passages")
        return
    conn.execute("delete from p")
    n = 0
    for off in range(0, total, 5000):
        got = coll.get(limit=5000, offset=off, include=["documents", "metadatas"])
        rows = []
        for pid, doc, meta in zip(got["ids"], got["documents"], got["metadatas"]):
            n += 1
            text, kind = textfix.repair_info(doc or "")
            title = textfix.repair(meta.get("title") or "")
            rows.append((n, pid, meta.get("source", ""), meta.get("source_type", ""), title, text, kind,
                         textfix.script_of(text)))
        conn.executemany("insert into p values (?,?,?,?,?,?,?,?)", rows)
        conn.commit()
        print(f"dump: {n} of {total}", flush=True)
    print(f"corpus copy: {n} passages")


def census(suite: Suite) -> None:
    conn = _db(suite)
    total = conn.execute("select count(*) from p").fetchone()[0]
    print(f"{total} passages\n\nby writing system:")
    for script, k in conn.execute("select script, count(*) from p group by 1 order by 2 desc"):
        print(f"  {script:10} {k:7}  {k / total:6.1%}")
    print("\nrepaired (text had been decoded with the wrong character set):")
    for kind, k in conn.execute("select kind, count(*) from p where kind != '' group by 1 order by 2 desc"):
        print(f"  {kind:10} {k:7}  {k / total:6.1%}")
    print("\nby source type and writing system (passages):")
    table = defaultdict(Counter)
    for stype, script, k in conn.execute("select stype, script, count(*) from p group by 1, 2"):
        table[stype][script] = k
    scripts = ["latin", "cyrillic", "cjk", "arabic", "other", "none"]
    print(f"  {'type':20} " + " ".join(f"{s:>9}" for s in scripts) + "   non-latin")
    for stype, row in sorted(table.items(), key=lambda kv: -sum(kv[1].values())):
        tot = sum(row.values())
        print(f"  {stype[:20]:20} " + " ".join(f"{row.get(s, 0):>9}" for s in scripts)
              + f"   {1 - row.get('latin', 0) / tot:6.1%}")
    docs = conn.execute("select count(distinct source) from p").fetchone()[0]
    non = conn.execute("select count(distinct source) from p where script not in ('latin', 'none')").fetchone()[0]
    print(f"\ndocuments with at least one non-Latin passage: {non} of {docs} ({non / docs:.1%})")
    print("\nrepaired passages by source domain hint (first 12 titles):")
    for kind in ("utf8", "cp1251"):
        for (title,) in conn.execute("select distinct title from p where kind = ? limit 6", (kind,)):
            print(f"  [{kind}] {title[:100]}")


# ── keyword index over every script ───────────────────────────────────────

def cjk_expand(text: str) -> str:
    import textfix
    return textfix.cjk_expand(text)


def kw_build(suite: Suite) -> None:
    conn = _db(suite)
    conn.execute("drop table if exists kw")
    conn.execute("create virtual table kw using fts5(body, content='', tokenize='porter unicode61 remove_diacritics 2')")
    cur = conn.execute("select n, title, text from p")
    n = 0
    while True:
        rows = cur.fetchmany(5000)
        if not rows:
            break
        conn.executemany("insert into kw(rowid, body) values (?, ?)",
                         [(r[0], cjk_expand(f"{r[1]}\n{r[2]}")) for r in rows])
        n += len(rows)
    conn.commit()
    print(f"keyword index over {n} passages")


def kw_tokens(query: str) -> list[str]:
    return app().embedder.kw_tokens(query)


def kw_search(conn: sqlite3.Connection, query: str, n: int) -> list[int]:
    toks = kw_tokens(query)
    if not toks:
        return []
    expr = " OR ".join(f'"{t}"' for t in toks)
    return [r[0] for r in conn.execute("select rowid from kw where kw match ? order by bm25(kw) limit ?", (expr, n))]


# ── multilingual embeddings ───────────────────────────────────────────────

def _encoder():
    import torch
    from sentence_transformers import SentenceTransformer
    dev = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    model = SentenceTransformer(EMBED_MODEL, device=dev)
    model.max_seq_length = MAX_TOKENS
    return model, dev


def _reranker():
    import torch
    from sentence_transformers import CrossEncoder
    dev = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    return CrossEncoder(RERANK_MODEL, max_length=MAX_TOKENS, device=dev)


def passage_text(title: str, text: str) -> str:
    return f"{title}\n{text}".strip() if title else text


def _ready_encoder(probe: list[str]):
    """Half precision roughly doubles throughput on a GPU. It is used only if it reproduces
    the full-precision vectors on a probe batch."""
    import numpy as np
    model, dev = _encoder()
    full = np.asarray(model.encode(probe, batch_size=8, normalize_embeddings=True), dtype="float32")
    if dev != "cpu" and os.environ.get("LAB_FP16", "1") != "0":
        model.half()
        half = np.asarray(model.encode(probe, batch_size=8, normalize_embeddings=True), dtype="float32")
        worst = float((full * half).sum(axis=1).min()) if np.isfinite(half).all() else 0.0
        if worst < 0.995:
            model.float()
            print(f"half precision drifted (min cosine {worst:.4f}); using full precision", flush=True)
        else:
            print(f"half precision ok (min cosine {worst:.4f})", flush=True)
    return model, dev, full.shape[1]


def embed(suite: Suite, batch: int = 32, chunk: int = 512) -> None:
    import numpy as np
    conn = _db(suite)
    order = [r[0] for r in conn.execute("select n from p order by length(text) desc, n")]
    total = len(order)
    lab = _lab(suite)
    prog_path, emb_path = lab / "emb.progress.json", lab / "emb.f16.npy"
    prog = json.loads(prog_path.read_text()) if prog_path.exists() else {}
    probe = [passage_text(t, x) for t, x in conn.execute("select title, text from p where n % 9001 = 1 limit 16")]
    model, dev, dim = _ready_encoder(probe)
    if prog.get("model") == EMBED_MODEL and prog.get("total") == total and emb_path.exists():
        emb = np.lib.format.open_memmap(emb_path, mode="r+")
        done = prog["done"]
    else:
        emb = np.lib.format.open_memmap(emb_path, mode="w+", dtype="float16", shape=(total, dim))
        done = 0
    print(f"embedding {total - done} of {total} passages with {EMBED_MODEL} on {dev}", flush=True)
    t0, start = time.time(), done
    while done < total:
        ns = order[done:done + chunk]
        got = {n: passage_text(t, x) for n, t, x in conn.execute(
            f"select n, title, text from p where n in ({','.join('?' * len(ns))})", ns)}
        vecs = model.encode([got[n] for n in ns], batch_size=batch, normalize_embeddings=True)
        emb[[n - 1 for n in ns]] = np.asarray(vecs, dtype="float16")
        done += len(ns)
        if (done // chunk) % 8 == 0 or done == total:
            emb.flush()
            prog_path.write_text(json.dumps({"model": EMBED_MODEL, "total": total, "done": done}))
            rate = (done - start) / (time.time() - t0)
            print(f"embed: {done} of {total}  {rate:.0f}/s  about {(total - done) / max(rate, 1e-9) / 60:.0f} min left",
                  flush=True)
    emb.flush()
    prog_path.write_text(json.dumps({"model": EMBED_MODEL, "total": total, "done": done}))
    print("embeddings complete")


# ── query rewrites with translations ──────────────────────────────────────

def _rewriter_prompt() -> tuple[str, dict]:
    """The prompt and schema prototyped here became the app's rewriter; read them from there."""
    qr = app().query_rewriter
    return qr._SYSTEM, qr._SCHEMA


def rewrite2(suite: Suite, client, reps: int = 1, workers: int = 6) -> None:
    from .build import pmap
    from .llm import ask_json
    cfg = app().config
    system, schema = _rewriter_prompt()
    path = _lab(suite) / "rewrites2.jsonl"
    have = {(r["id"], r["rep"]) for r in read_jsonl(path)}
    cases = [c for c in suite.cases("all") if c["kind"] == "answerable"]
    todo = [(c, k) for c in cases for k in range(reps) if (c["id"], k) not in have]

    def one(item):
        c, _ = item
        data, _ = ask_json(client, "lab:rewrite2", cfg.AUTOTAG_MODEL, system,
                           f"Current question: {c['question']}", schema, effort=None, max_tokens=1200,
                           thinking={"type": "disabled"})
        return data

    for (c, k), data, err in pmap(one, todo, workers):
        if err:
            append_jsonl(suite.work / "errors.jsonl", {"stage": "lab:rewrite2", "id": c["id"], "rep": k,
                                                      "class": err.failure_class, "error": str(err)})
            continue
        append_jsonl(path, {"id": c["id"], "rep": k, "orig": c["question"],
                            "standalone": data["standalone"].strip(),
                            "variations": [v.strip() for v in data["variations"] if v.strip()][:2],
                            "translations": [t for t in data["translations"] if t["query"].strip()][:3]})
    rows = read_jsonl(path)
    langs = Counter(t["language"] for r in rows for t in r["translations"])
    print(f"rewrites: {len(todo)} new, {len(rows)} total; spend ${client.ledger.total():.2f}")
    print("translations by language:", dict(langs.most_common()))
    print("questions with no translation:", sum(not r["translations"] for r in rows))


def roles_of(row: dict) -> dict:
    """{role letter: [queries]}: o the question as typed, r the rewrites, t the translations."""
    orig = row["orig"].strip()
    seen = {orig.lower()}
    out = {"o": [orig], "r": [], "t": []}
    for role, qs in (("r", [row["standalone"]] + row["variations"]), ("t", [t["query"] for t in row["translations"]])):
        for q in qs:
            q = q.strip()
            if q and q.lower() not in seen:
                seen.add(q.lower())
                out[role].append(q)
    return out


# ── deep candidate lists ───────────────────────────────────────────────────

def deep2(suite: Suite, depth: int = 200) -> None:
    import numpy as np
    conn = _db(suite)
    ids = [r[0] for r in conn.execute("select id from p order by n")]
    wanted = set()
    for row in read_jsonl(_lab(suite) / "rewrites2.jsonl"):
        for qs in roles_of(row).values():
            wanted.update(qs)
    path = _lab(suite) / "deep2.jsonl"
    rows = read_jsonl(path)
    todo = sorted(wanted - {r["query"] for r in rows})
    if todo:
        emb = np.asarray(np.load(_lab(suite) / "emb.f16.npy", mmap_mode="r"), dtype="float32")
        assert emb.shape[0] == len(ids), "embeddings and corpus copy differ in length; run embed to the end"
        model, _, _ = _ready_encoder(todo[:8])
        for i in range(0, len(todo), 32):
            batch = todo[i:i + 32]
            q = np.asarray(model.encode(batch, batch_size=16, normalize_embeddings=True), dtype="float32")
            scores = q @ emb.T
            for j, query in enumerate(batch):
                top = np.argpartition(-scores[j], depth)[:depth]
                top = top[np.argsort(-scores[j][top])]
                rows.append({"query": query,
                             "dense": [[ids[t], round(float(scores[j][t]), 4)] for t in top],
                             "kw": [ids[n - 1] for n in kw_search(conn, query, depth)]})
            print(f"deep2: {min(i + 32, len(todo))} of {len(todo)} queries", flush=True)
        write_jsonl(path, rows)
    print(f"deep lists for {len(rows)} queries at depth {depth}")


# ── replay ─────────────────────────────────────────────────────────────────

POOL = dict(dense="ort", kw="ort", wk=1.0, d=50)   # the candidate pool handed to the reranker
POOL_N = 100


class Lab2:
    def __init__(self, suite: Suite):
        self.suite = suite
        self.cases = {c["id"]: c for c in suite.cases("all") if c["kind"] == "answerable"}
        self.deep = {r["query"]: r for r in read_jsonl(_lab(suite) / "deep2.jsonl")}
        self.rw = {(r["id"], r["rep"]): roles_of(r) for r in read_jsonl(_lab(suite) / "rewrites2.jsonl")
                   if r["id"] in self.cases}
        self.qrels = qrels_mod.load(suite)
        conn = _db(suite)
        self.group = {}
        for cid, c in self.cases.items():
            gold = c.get("gold_passage_ids") or []
            got = conn.execute(f"select script, kind from p where id in ({','.join('?' * len(gold))})",
                               gold).fetchall() if gold else []
            self.group[cid] = "foreign" if any(s not in ("latin", "none") or k for s, k in got) else "english"
        self.rr = {}
        if conn.execute("select name from sqlite_master where name = 'rr'").fetchone():
            self.rr = {(c, p): s for c, p, s in conn.execute("select cid, pid, score from rr")}

    def fused(self, key, dense="ort", kw="ort", wk=1.0, d=50, wt=1.0) -> list[str]:
        """Weighted reciprocal rank fusion. `dense` and `kw` name the query roles each index is
        searched with; `wk` weights keyword lists, `wt` weights lists from translated queries."""
        fused: dict[str, float] = {}
        roles = self.rw[key]
        for index, use, weight in (("dense", dense, 1.0), ("kw", kw, wk)):
            for role in use:
                for q in roles[role]:
                    w = weight * (wt if role == "t" else 1.0)
                    for r, hit in enumerate(self.deep[q][index][:d], 1):
                        pid = hit[0] if index == "dense" else hit
                        fused[pid] = fused.get(pid, 0.0) + w / (RRF_K + r)
        return sorted(fused, key=fused.get, reverse=True)

    def rank(self, key, n=8, rerank=False, **cfg) -> list[str]:
        if not rerank:
            return self.fused(key, **cfg)[:n]
        pool = self.fused(key, **POOL)[:POOL_N]
        return sorted(pool, key=lambda pid: self.rr.get((key[0], pid), -1e9), reverse=True)[:n]

    def score(self, group=None, stratum=None, **cfg) -> dict:
        per = defaultdict(list)
        for key in self.rw:
            c = self.cases[key[0]]
            if (group and self.group[key[0]] != group) or (stratum and c["tags"][0] != stratum):
                continue
            per[key[0]].append(cover_of(c, self.qrels, self.rank(key, **cfg)))
        if not per:
            return {"n": 0, "cover": 0.0, "hit": 0.0, "holes": 0.0}
        col = lambda i: mean(mean(v[i] for v in reps) for reps in per.values())
        return {"n": len(per), "cover": col(0), "hit": col(1), "holes": col(2)}

    def first_rank(self, cid: str, ids: list[str]):
        gold = set(self.cases[cid].get("gold_passage_ids") or [])
        return next((r for r, pid in enumerate(ids, 1) if pid in gold), None)


def rerank(suite: Suite, batch: int = 16) -> None:
    lab = Lab2(suite)
    conn = _db(suite)
    conn.execute("create table if not exists rr(cid text, pid text, score real, primary key (cid, pid))")
    pairs = []
    for key in lab.rw:
        for pid in lab.fused(key, **POOL)[:POOL_N]:
            if (key[0], pid) not in lab.rr:
                pairs.append((key[0], pid))
    pairs = list(dict.fromkeys(pairs))
    if not pairs:
        print("reranker scores already cached")
        return
    model = _reranker()
    print(f"reranking {len(pairs)} (question, passage) pairs with {RERANK_MODEL}", flush=True)
    t0 = time.time()
    for i in range(0, len(pairs), 512):
        part = pairs[i:i + 512]
        want = list({p for _, p in part})
        text = {pid: passage_text(t, x) for pid, t, x in conn.execute(
            f"select id, title, text from p where id in ({','.join('?' * len(want))})", want)}
        scores = model.predict([(lab.cases[c]["question"], text[p]) for c, p in part], batch_size=batch)
        conn.executemany("insert or replace into rr values (?,?,?)",
                         [(c, p, float(s)) for (c, p), s in zip(part, scores)])
        conn.commit()
        done = i + len(part)
        print(f"rerank: {done} of {len(pairs)}  {done / (time.time() - t0):.0f} pairs/s", flush=True)


def adopt(suite: Suite, batch: int = 2000) -> None:
    """Write the app's index for EMBED_MODEL from the corpus copy and the vectors `embed`
    already computed, so the library is not embedded a second time. Equivalent to
    `python main.py reindex`, which a library without this lab's files would run instead."""
    import chromadb
    import numpy as np
    a = app()
    emb_mod, cfg = a.embedder, a.config
    if emb_mod.builtin() or cfg.EMBED_MODEL != EMBED_MODEL:
        raise SystemExit(f"set EMBED_MODEL={EMBED_MODEL} in the environment first (it is {cfg.EMBED_MODEL or 'unset'})")
    conn = _db(suite)
    total = conn.execute("select count(*) from p").fetchone()[0]
    vectors = np.load(_lab(suite) / "emb.f16.npy", mmap_mode="r")
    assert vectors.shape[0] == total, "embeddings and corpus copy differ in length; run embed to the end"
    src = chromadb.PersistentClient(path=cfg.CHROMA_PATH).get_collection(name=cfg.COLLECTION_NAME)
    dst = emb_mod._get_collection()

    # The app must embed a passage the way the lab did, or the stored vectors would not match
    # the queries. Check a sample before writing anything.
    probe = conn.execute("select n, id, title, text from p where n % 4999 = 1 limit 16").fetchall()
    metas = {i: m for i, m in zip(*(lambda g: (g["ids"], g["metadatas"]))(src.get(ids=[r[1] for r in probe], include=["metadatas"])))}
    fresh = np.asarray(emb_mod.embed_texts([emb_mod._embed_text(text, {**metas[pid], "title": title})
                                            for _, pid, title, text in probe]), dtype="float32")
    stored = np.asarray(vectors[[r[0] - 1 for r in probe]], dtype="float32")
    worst = float((fresh * stored).sum(axis=1).min())
    print(f"app embedding vs stored vectors on {len(probe)} passages: min cosine {worst:.4f}", flush=True)
    if worst < 0.99:
        raise SystemExit("the app embeds passages differently from the lab; refusing to adopt these vectors")

    added = 0
    for lo in range(1, total + 1, batch):
        rows = conn.execute("select n, id, title, text from p where n >= ? and n < ? order by n", (lo, lo + batch)).fetchall()
        ids = [r[1] for r in rows]
        have = set(dst.get(ids=ids, include=[])["ids"])
        got = src.get(ids=ids, include=["metadatas"])
        metas = dict(zip(got["ids"], got["metadatas"]))
        keep = [r for r in rows if r[1] not in have and r[1] in metas]
        if keep:
            dst.add(ids=[r[1] for r in keep], documents=[r[3] for r in keep],
                    metadatas=[{**metas[r[1]], **({"title": r[2]} if r[2] else {})} for r in keep],
                    embeddings=np.asarray(vectors[[r[0] - 1 for r in keep]], dtype="float32").tolist())
            added += len(keep)
        print(f"adopt: {min(lo + batch - 1, total)} of {total}", flush=True)
    print(f"added {added} passages to `{emb_mod.collection_name()}` ({dst.count()} total); building the keyword index", flush=True)
    print(f"keyword index: {emb_mod.build_keyword_index()} passages at {emb_mod.KEYWORD_INDEX_PATH.name}")


def verify(suite: Suite, client, n_answers: int = 0) -> None:
    """Run the practice questions through the app itself, not the replay: the app's rewriter,
    `chat.retrieve` with its defaults, and the index it is configured to read. If the numbers
    here fall short of `sim2`, the port into the app lost something. With --n, a few answers
    are also generated and graded, mostly on questions whose evidence is not in English."""
    from . import answer as answer_mod
    from . import judge as judge_mod
    a = app()
    a.query_rewriter._client = client
    emb = a.embedder
    print(f"index `{emb.collection_name()}` ({emb._get_collection().count()} passages), model "
          f"{a.config.EMBED_MODEL or 'built-in'}, {a.config.N_PASSAGES} passages, keyword weight "
          f"{a.config.KEYWORD_WEIGHT}, cap {emb.REPORT_CAP}, boost {emb.OWN_BOOST}, keyword index "
          f"{emb.KEYWORD_INDEX_PATH.name} ({'present' if emb.KEYWORD_INDEX_PATH.exists() else 'MISSING'})", flush=True)
    cases = {c["id"]: c for c in suite.cases("all") if c["kind"] == "answerable"}
    path = _lab(suite) / "verify.jsonl"
    rows = {r["id"]: r for r in read_jsonl(path)}
    for cid, c in sorted(cases.items()):
        if cid in rows:
            continue
        client.stage("lab:verify-plan")
        plan = a.query_rewriter.plan(c["question"])
        if client.last_error is not None:
            raise client.last_error
        _, results = a.chat.retrieve(c["question"], queries=plan)
        rows[cid] = {"id": cid, "plan": plan, "passages": [
            {"id": r["id"], "text": r["text"], "metadata": r["metadata"], "distance": r.get("distance", 1.0)}
            for r in suite.apply_aliases(results)]}
        append_jsonl(path, rows[cid])
        if len(rows) % 10 == 0:
            print(f"verify: {len(rows)} of {len(cases)}", flush=True)
    qrels = qrels_mod.load(suite)
    lab = Lab2(suite)
    for label, cut in (("all passages shown", None), ("first 8", 8)):
        by = defaultdict(list)
        for cid, row in rows.items():
            ids = [p["id"] for p in row["passages"]][:cut]
            by[lab.group[cid]].append(cover_of(cases[cid], qrels, ids))
        allv = [v for vs in by.values() for v in vs]
        print(f"{label:20} cover {mean(v[0] for v in allv):.3f}  hit {mean(v[1] for v in allv):.3f}   "
              + "  ".join(f"{g} {mean(v[0] for v in vs):.3f} (n={len(vs)})" for g, vs in sorted(by.items())))
    missed = [cid for cid, row in sorted(rows.items())
              if cover_of(cases[cid], qrels, [p["id"] for p in row["passages"]])[0] < 1.0]
    print("not covered:", missed or "none")
    print("mean passages shown:", round(mean(len(r["passages"]) for r in rows.values()), 1),
          " translations per question:", round(mean(len(r["plan"].get("translations", [])) for r in rows.values()), 2))
    if not n_answers:
        return
    foreign = [cid for cid in sorted(rows) if lab.group[cid] == "foreign"]
    english = [cid for cid in sorted(rows) if lab.group[cid] == "english"]
    picked = foreign[: (2 * n_answers + 2) // 3] + english[: n_answers // 3]
    right = 0
    for cid in picked:
        c = cases[cid]
        ans = answer_mod._answer_one(suite, client, "lab_verify", c, 0, rows[cid]["passages"])
        verdict = judge_mod.judge_facts(suite, client, c, ans["answer"])
        right += verdict["correct"] == 1.0
        print(f"  {cid:24} {lab.group[cid]:8} correct={verdict['correct']} per_fact={verdict['per_fact']} "
              f"status={ans['status']} input_tokens={ans['usage'].get('input_tokens')} cost=${ans['cost_usd']:.3f}", flush=True)
    print(f"answers correct: {right} of {len(picked)}; suite spend ${client.ledger.total():.2f}")


def _fmt(cfg: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in cfg.items())


def _line(s: dict) -> str:
    return f"cover {s['cover']:.3f}  hit {s['hit']:.3f}  holes {s['holes']:.2f}"


def sim2(suite: Suite) -> None:
    lab = Lab2(suite)
    groups = Counter(lab.group[k[0]] for k in lab.rw)
    print(f"{len(lab.rw)} question runs; evidence in English for {groups['english']}, "
          f"in another language or repaired text for {groups['foreign']}\n")

    print("each index alone, by which queries it is searched with (d=200)")
    print(f"{'setting':34} " + " ".join(f"{'n=' + str(n):>17}" for n in (8, 20, 50, 100)))
    for name, cfg in [(f"{index} {roles}", dict(dense=roles if index == "dense" else "",
                                                 kw=roles if index == "kw" else "", d=200))
                      for index in ("dense", "kw") for roles in ("o", "r", "t", "or", "ort")]:
        print(f"{name:34} " + " ".join(
            f"{s['cover']:.3f}/{s['hit']:.3f}/{s['holes']:.2f}" .rjust(17)
            for s in (lab.score(n=n, **cfg) for n in (8, 20, 50, 100))))
    print("cells: cover / evidence passage present / unjudged share\n")

    for depth in (20, 50, 100, 200):
        found = defaultdict(list)
        for key in lab.rw:
            pool = lab.fused(key, dense="ort", kw="ort", d=depth)
            found[lab.group[key[0]]].append(cover_of(lab.cases[key[0]], lab.qrels, pool)[0])
        allv = [v for vs in found.values() for v in vs]
        print(f"candidate pool ceiling at depth {depth} per list: {mean(allv):.3f}  "
              + "  ".join(f"{g} {mean(v):.3f}" for g, v in sorted(found.items())))
    print()

    grid = [dict(dense=dn, kw=kw, wk=wk, d=d)
            for dn, kw, wk, d in itertools.product(("o", "or", "ot", "ort"), ("o", "or", "ot", "ort"),
                                                   (0.5, 1.0, 2.0, 3.0), (20, 50, 100))]
    grid += [dict(dense=dn, kw="", wk=1.0, d=d) for dn in ("o", "or", "ot", "ort") for d in (20, 50, 100)]
    grid += [dict(dense="", kw=kw, wk=1.0, d=d) for kw in ("o", "or", "ot", "ort") for d in (20, 50, 100)]
    best_at = {}
    for n in (8, 12, 20, 30):
        rows = sorted(((lab.score(n=n, **g), g) for g in grid), key=lambda r: (-r[0]["cover"], -r[0]["hit"]))
        best_at[n] = rows[0][1]
        print(f"top settings at n={n} passages")
        for s, g in rows[:10]:
            print(f"  {_line(s)}   {_fmt(g)}")
        g = rows[0][1]
        for grp in ("english", "foreign"):
            print(f"    {grp:8} {_line(lab.score(n=n, group=grp, **g))}")
        for wt in (0.5, 2.0):
            print(f"    translated-query weight {wt}: {_line(lab.score(n=n, wt=wt, **g))}")
        print()

    if lab.rr:
        print(f"reranker over the top {POOL_N} of the fused pool ({_fmt(POOL)})")
        for n in (5, 8, 12, 20, 30):
            s = lab.score(n=n, rerank=True)
            print(f"  n={n:<3} {_line(s)}   english {lab.score(n=n, rerank=True, group='english')['cover']:.3f}  "
                  f"foreign {lab.score(n=n, rerank=True, group='foreign')['cover']:.3f}")
        print()

    strata = sorted({c["tags"][0] for c in lab.cases.values()})
    g = best_at[20]
    print(f"by stratum, best n=20 setting ({_fmt(g)})" + (" and reranked n=20" if lab.rr else ""))
    for st in strata:
        s = lab.score(n=20, stratum=st, **g)
        extra = f"   reranked {lab.score(n=20, stratum=st, rerank=True)['cover']:.3f}" if lab.rr else ""
        print(f"  {st:12} n={s['n']:<3} {_line(s)}{extra}")
    print()

    print("questions still missed at n=20 by the best setting (rank of the evidence passage per list; - = beyond 200)")
    for key in sorted(lab.rw):
        cid = key[0]
        c = lab.cases[cid]
        if cover_of(c, lab.qrels, lab.rank(key, n=20, **g))[0] == 1.0:
            continue
        r = lambda v: "-" if v is None else str(v)
        ranks = {name: lab.first_rank(cid, lab.fused(key, d=200, **cfg)[:200]) for name, cfg in {
            "dO": dict(dense="o", kw=""), "dR": dict(dense="r", kw=""), "dT": dict(dense="t", kw=""),
            "kO": dict(dense="", kw="o"), "kR": dict(dense="", kw="r"), "kT": dict(dense="", kw="t"),
            "best": g}.items()}
        rr_rank = lab.first_rank(cid, lab.rank(key, n=POOL_N, rerank=True)) if lab.rr else None
        print(f"{cid:24} {lab.group[cid]:8} rep={key[1]} facts={len(c['key_facts'])} golds={len(c.get('gold_passage_ids') or [])} "
              + " ".join(f"{n}={r(v):>3}" for n, v in ranks.items()) + (f" rerank={r(rr_rank)}" if lab.rr else ""))
        print(f"    Q: {c['question'][:200]}")
        tr = lab.rw[key]["t"]
        if tr:
            print(f"    translations: {' | '.join(q[:120] for q in tr)}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="python -m eval.harness.lab_ml", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("suite")
    p.add_argument("command", choices=["dump", "census", "kwbuild", "embed", "rewrite2", "deep2", "rerank", "sim2",
                                       "adopt", "verify"])
    p.add_argument("--n", type=int, default=0)
    p.add_argument("--budget", type=float, default=None)
    p.add_argument("--reps", type=int, default=1)
    a = p.parse_args(argv)
    suite = Suite(a.suite)
    if a.command in ("rewrite2", "verify"):
        from .llm import Ledger, make_client
        from .suite import budget_cap
        cap = a.budget if a.budget is not None else budget_cap()
        if cap <= 0:
            raise SystemExit(f"`{a.command}` calls the API. Give a spend cap first: --budget DOLLARS")
        client = make_client(Ledger(suite.dir / "spend.jsonl", cap), app().config.ANTHROPIC_API_KEY)
        print(f"spend so far ${client.ledger.total():.2f} of cap ${client.ledger.cap_usd:.2f}")
        return rewrite2(suite, client, a.reps) if a.command == "rewrite2" else verify(suite, client, a.n)
    {"dump": dump, "census": census, "kwbuild": kw_build, "embed": embed, "deep2": deep2, "rerank": rerank,
     "sim2": sim2, "adopt": adopt}[a.command](suite)


if __name__ == "__main__":
    main()
