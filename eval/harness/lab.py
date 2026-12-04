"""
Retrieval lab: free, offline analysis of why the first pipeline's retrieval missed.
It studies the pipeline frozen in baseline_v1.py; lab_ml.py prototypes its replacement.

    python -m eval.harness.lab <suite> deep        deep candidate lists for every query (no API calls)
    python -m eval.harness.lab <suite> diagnose    where the evidence sits for each missed question
    python -m eval.harness.lab <suite> sim         replay fusion settings over the saved candidate lists

`deep` saves, for the original question and every cached rewrite, the top DEPTH passages
from vector search and from keyword search. Every fusion setting can then be replayed
from those lists without touching the index again, so a setting is scored in
milliseconds and all settings see identical candidates.

The free metric is `cover`: the top-n passages contain every evidence passage of the
question, or passages already judged to state every key fact. Passages nobody has judged
count as not supporting, so `cover` is a lower bound on `support_full`. The share of
unjudged passages is printed beside it.

This is a tuning tool. It reads both splits, so nothing it prints is a held-out result.
"""
from __future__ import annotations

import itertools
import json
import sys
from collections import defaultdict
from statistics import mean

from . import baseline_v1
from . import qrels as qrels_mod
from .suite import Suite, app, read_jsonl, write_jsonl

DEPTH = 200
RRF_K = 60


def _lab(suite: Suite):
    d = suite.work / "lab"
    d.mkdir(exist_ok=True)
    return d


def _queries(suite: Suite) -> dict:
    """{(case_id, rep): [queries]} from the cached rewrites, answerable cases only."""
    ids = {c["id"] for c in suite.cases("all") if c["kind"] == "answerable"}
    return {(r["id"], r["rep"]): r["queries"] for r in read_jsonl(suite.work / "rewrites.jsonl") if r["id"] in ids}


def deep(suite: Suite, depth: int = DEPTH) -> None:
    import sqlite3
    app()  # loads the app's configuration
    coll = baseline_v1._collection()
    conn = sqlite3.connect(f"file:{baseline_v1._kw_path()}?mode=ro", uri=True, timeout=10)
    cases = [c for c in suite.cases("all") if c["kind"] == "answerable"]
    wanted = {c["question"] for c in cases}
    for qs in _queries(suite).values():
        wanted.update(q.strip() for q in qs if q and q.strip())
    path = _lab(suite) / "deep.jsonl"
    have = {r["query"] for r in read_jsonl(path)}
    todo = sorted(wanted - have)
    meta_path = _lab(suite) / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    rows = read_jsonl(path)
    for i in range(0, len(todo), 16):
        batch = todo[i:i + 16]
        got = coll.query(query_texts=batch, n_results=depth, include=["metadatas", "distances"])
        for j, q in enumerate(batch):
            vec = [[pid, round(dist, 5)] for pid, dist in zip(got["ids"][j], got["distances"][j])]
            for pid, m in zip(got["ids"][j], got["metadatas"][j]):
                meta.setdefault(pid, [m.get("source", ""), m.get("source_type", "")])
            kw = baseline_v1._kw_search(conn, q, depth)
            need = [pid for pid in kw if pid not in meta]
            if need:
                more = coll.get(ids=need, include=["metadatas"])
                for pid, m in zip(more["ids"], more["metadatas"]):
                    meta[pid] = [m.get("source", ""), m.get("source_type", "")]
            rows.append({"query": q, "vec": vec, "kw": [pid for pid in kw if pid in meta]})
        print(f"deep: {min(i + 16, len(todo))} of {len(todo)} queries", flush=True)
    write_jsonl(path, rows)
    meta_path.write_text(json.dumps(meta))
    print(f"deep lists for {len(rows)} queries, {len(meta)} distinct passages, depth {depth}")


def cover_of(c: dict, qrels: dict, ids: list[str]) -> tuple[float, float, float]:
    """(cover, gold passage hit, share of the passages that have no judgment)."""
    gold = set(c.get("gold_passage_ids") or [])
    got = set(ids)
    facts, holes = set(), 0
    for pid in ids:
        q = qrels.get((c["id"], pid))
        if q is None:
            holes += pid not in gold
        elif q.get("supported"):
            facts.update(q["supported"])
    full = len(facts) == len(c["key_facts"]) or (bool(gold) and gold <= got)
    return float(full), float(bool(gold & got)), holes / len(ids) if ids else 0.0


class Lab:
    def __init__(self, suite: Suite):
        self.suite = suite
        self.cases = {c["id"]: c for c in suite.cases("all") if c["kind"] == "answerable"}
        self.deep = {r["query"]: r for r in read_jsonl(_lab(suite) / "deep.jsonl")}
        self.meta = json.loads((_lab(suite) / "meta.json").read_text())
        self.rw = _queries(suite)
        self.qrels = qrels_mod.load(suite)
        baseline_v1._load_settings()
        self.own = baseline_v1.OWN_TYPES
        self.capped = suite.cfg.get("capped_type", "report")

    def queries(self, key, mode: str) -> list[str]:
        q0 = self.cases[key[0]]["question"]
        rw = [q.strip() for q in self.rw[key] if q and q.strip()]
        return {"rw": rw, "orig": [q0], "both": [q0] + rw}[mode]

    def rank(self, key, mode="rw", d=20, vec=1.0, kw=1.0, min_sim=0.2, boost=1.0,
             report_cap=None, file_cap=None, n=8) -> list[str]:
        fused: dict[str, float] = {}
        for q in self.queries(key, mode):
            row = self.deep[q]
            if vec:
                for r, (pid, dist) in enumerate(row["vec"][:d], 1):
                    if 1.0 - dist >= min_sim:
                        fused[pid] = fused.get(pid, 0.0) + vec / (RRF_K + r)
            if kw:
                for r, pid in enumerate(row["kw"][:d], 1):
                    fused[pid] = fused.get(pid, 0.0) + kw / (RRF_K + r)
        if boost != 1.0:
            for pid in fused:
                if self.meta[pid][1] in self.own:
                    fused[pid] *= boost
        ranked = sorted(fused, key=fused.get, reverse=True)
        if report_cap is None and file_cap is None:
            return ranked[:n]
        out, n_rep, per_file = [], 0, defaultdict(int)
        for pid in ranked:
            src, st = self.meta[pid]
            if report_cap is not None and st == self.capped:
                if n_rep >= report_cap:
                    continue
                n_rep += 1
            if file_cap is not None:
                if per_file[src] >= file_cap:
                    continue
                per_file[src] += 1
            out.append(pid)
            if len(out) == n:
                break
        return out

    def cover(self, cid: str, ids: list[str]) -> tuple[float, float, float]:
        return cover_of(self.cases[cid], self.qrels, ids)

    def score(self, split=None, stratum=None, **cfg) -> dict:
        per = defaultdict(list)
        for key in self.rw:
            c = self.cases[key[0]]
            if (split and c["split"] != split) or (stratum and c["tags"][0] != stratum):
                continue
            per[key[0]].append(self.cover(key[0], self.rank(key, **cfg)))
        if not per:
            return {"n": 0, "cover": 0.0, "hit": 0.0, "holes": 0.0}
        col = lambda i: mean(mean(v[i] for v in reps) for reps in per.values())
        return {"n": len(per), "cover": col(0), "hit": col(1), "holes": col(2)}

    def first_rank(self, cid: str, ids: list[str]):
        gold = set(self.cases[cid].get("gold_passage_ids") or [])
        return next((r for r, pid in enumerate(ids, 1) if pid in gold), None)


SHIPPED = dict(mode="rw", d=20, vec=1.0, kw=1.0, boost=1.5, report_cap=3, n=8)


def _fmt(cfg: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in cfg.items())


def diagnose(suite: Suite) -> None:
    lab = Lab(suite)
    # 1. Does the replay reproduce the saved shipped runs? If not, nothing below can be trusted.
    same = total = 0
    # Suites run before the rebuild saved the first pipeline's results under "shipped".
    name = "baseline_v1" if (suite.dir / "runs" / "baseline_v1").exists() else "shipped"
    for split in ("dev", "test"):
        for row in read_jsonl(suite.run_dir(name, split) / "retrieval.jsonl"):
            key = (row["id"], row["rep"])
            if key in lab.rw:
                total += 1
                same += [p["id"] for p in row["passages"]] == lab.rank(key, **SHIPPED)
    print(f"replay check: {same} of {total} shipped retrievals reproduced exactly "
          "(the vector index is approximate, so a deeper query can reorder near-ties)\n")

    # 2. How deep is the evidence? Each retriever alone, no caps, as the cut-off grows.
    print("cover by cut-off (all answerable questions; cover is a lower bound, holes = unjudged share)")
    rankers = {
        "shipped as is": None,
        "vector, original question": dict(mode="orig", vec=1, kw=0),
        "vector, rewrites": dict(mode="rw", vec=1, kw=0),
        "keyword, original question": dict(mode="orig", vec=0, kw=1),
        "keyword, rewrites": dict(mode="rw", vec=0, kw=1),
        "both, rewrites": dict(mode="rw", vec=1, kw=1),
        "both, original + rewrites": dict(mode="both", vec=1, kw=1),
    }
    ns = (8, 20, 50, 100, 200)
    print(f"{'ranker':30} " + " ".join(f"{'n=' + str(n):>16}" for n in ns))
    for name, cfg in rankers.items():
        cells = []
        for n in ns:
            s = lab.score(**({**SHIPPED, "n": n} if cfg is None else dict(cfg, d=DEPTH, n=n)))
            cells.append(f"{s['cover']:.3f}/{s['hit']:.3f}/{s['holes']:.2f}")
        print(f"{name:30} " + " ".join(f"{c:>16}" for c in cells))
    print("cells: cover / evidence passage present / unjudged share\n")

    # 3. Ceiling for any reranker: evidence anywhere in the union of all candidate lists.
    for depth in (20, 50, 100, 200):
        found = []
        for cid, c in lab.cases.items():
            keys = [k for k in lab.rw if k[0] == cid]
            pool = set()
            for k in keys:
                for q in lab.queries(k, "both"):
                    pool.update(pid for pid, _ in lab.deep[q]["vec"][:depth])
                    pool.update(lab.deep[q]["kw"][:depth])
            found.append(lab.cover(cid, list(pool))[0])
        print(f"candidate pool ceiling at depth {depth} per list: {mean(found):.3f}")
    print()

    # 4. By stratum and split.
    strata = sorted({c["tags"][0] for c in lab.cases.values()})
    print(f"{'stratum':12} {'n':>3} {'shipped@8':>10} {'kw@8':>8} {'both@20':>8} {'both@50':>8} {'both@200':>9}")
    for st in strata:
        s = [lab.score(stratum=st, **SHIPPED),
             lab.score(stratum=st, mode="rw", vec=0, kw=1, d=DEPTH, n=8),
             lab.score(stratum=st, mode="both", d=DEPTH, n=20),
             lab.score(stratum=st, mode="both", d=DEPTH, n=50),
             lab.score(stratum=st, mode="both", d=DEPTH, n=200)]
        print(f"{st:12} {s[0]['n']:>3} " + " ".join(f"{x['cover']:>8.3f}" for x in s))
    for sp in ("dev", "test"):
        print(f"split {sp}: shipped@8 cover {lab.score(split=sp, **SHIPPED)['cover']:.3f}")
    print()

    # 5. Every question the shipped pipeline misses at least once: where its evidence ranks.
    print("questions shipped misses (rank of the evidence passage in each list, run 0; - = not in top 200)")
    cols = {"vO": dict(mode="orig", vec=1, kw=0), "vR": dict(mode="rw", vec=1, kw=0),
            "kO": dict(mode="orig", vec=0, kw=1), "kR": dict(mode="rw", vec=0, kw=1),
            "hyb": dict(mode="both", vec=1, kw=1)}
    out = []
    for cid, c in sorted(lab.cases.items()):
        keys = sorted(k for k in lab.rw if k[0] == cid)
        if not keys:
            continue
        ship = mean(lab.cover(cid, lab.rank(k, **SHIPPED))[0] for k in keys)
        if ship == 1.0:
            continue
        k0 = keys[0]
        ranks = {name: lab.first_rank(cid, lab.rank(k0, d=DEPTH, n=DEPTH, **cfg)) for name, cfg in cols.items()}
        pre_cap = lab.first_rank(cid, lab.rank(k0, **{**SHIPPED, "report_cap": None, "n": 50}))
        gold_type = next((lab.meta[g][1] for g in c.get("gold_passage_ids", []) if g in lab.meta), "?")
        out.append({"id": cid, "stratum": c["tags"][0], "split": c["split"], "shipped": round(ship, 2),
                    "facts": len(c["key_facts"]), "golds": len(c.get("gold_passage_ids") or []),
                    "gold_type": gold_type, "pre_cap_rank": pre_cap, **ranks})
        r = lambda v: "-" if v is None else str(v)
        print(f"{cid:26} {c['split']:4} ship={ship:.2f} facts={len(c['key_facts'])} golds={len(c.get('gold_passage_ids') or [])} "
              f"precap={r(pre_cap):>3} " + " ".join(f"{n}={r(v):>3}" for n, v in ranks.items()))
        print(f"    Q: {c['question'][:220]}")
        print(f"    rewrites: {' | '.join(q[:110] for q in lab.rw[k0])}")
        print(f"    source: {(c['gold_sources'] or ['?'])[0][:120]}")
    (_lab(suite) / "diagnosis.json").write_text(json.dumps(out, indent=1))
    print(f"\n{len(out)} of {len(lab.cases)} answerable questions are missed by shipped in at least one run")


def sim(suite: Suite) -> None:
    lab = Lab(suite)
    base = lab.score(**SHIPPED)
    print(f"shipped: cover {base['cover']:.3f} hit {base['hit']:.3f} (n={base['n']} questions)\n")
    grid = []
    for mode, (vec, kw), d in itertools.product(
            ("rw", "orig", "both"),
            ((1, 0), (0, 1), (1, 1), (1, 2), (1, 3), (1, 5), (2, 1)),
            (20, 50, 100, 200)):
        grid.append(dict(mode=mode, vec=vec, kw=kw, d=d))
    for n in (8, 12, 20, 30, 50):
        rows = [(lab.score(n=n, **g), g) for g in grid]
        rows.sort(key=lambda r: (-r[0]["cover"], -r[0]["hit"]))
        print(f"top settings at n={n} passages (no caps, no boost)")
        for s, g in rows[:12]:
            print(f"  cover {s['cover']:.3f}  hit {s['hit']:.3f}  holes {s['holes']:.2f}   {_fmt(g)}")
        best = rows[0][1]
        print("  with caps on the best setting:")
        for extra in (dict(boost=1.5), dict(report_cap=3), dict(boost=1.5, report_cap=3), dict(file_cap=1),
                      dict(file_cap=2), dict(file_cap=3), dict(min_sim=0.0), dict(min_sim=0.3)):
            s = lab.score(n=n, **best, **extra)
            print(f"    cover {s['cover']:.3f}  hit {s['hit']:.3f}  holes {s['holes']:.2f}   + {_fmt(extra)}")
        print()
    # Robustness: the same table on each split separately for the n=20 leaders.
    rows = sorted(((lab.score(n=20, **g), g) for g in grid), key=lambda r: -r[0]["cover"])[:6]
    print("n=20 leaders, dev / old-test separately")
    for _, g in rows:
        print(f"  dev {lab.score(split='dev', n=20, **g)['cover']:.3f}  test {lab.score(split='test', n=20, **g)['cover']:.3f}   {_fmt(g)}")


def main(argv=None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2 or argv[1] not in ("deep", "diagnose", "sim"):
        raise SystemExit(__doc__)
    suite = Suite(argv[0])
    {"deep": deep, "diagnose": diagnose, "sim": sim}[argv[1]](suite)


if __name__ == "__main__":
    main()
