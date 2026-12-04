"""
Builds a question set: sample documents, write one candidate case per document,
verify the evidence, audit every case, then split into dev and test.

The order matters. Documents are sampled first, by stratum and at random, and a
random passage inside each is chosen as the focus. Only then is a model asked to write
the question. So which documents and which passages get tested is decided by a seeded
random draw, never by what was easy to write a question about, and never by where the
current system happens to fail.
"""
from __future__ import annotations

import concurrent.futures
import json
import random
import re
from pathlib import Path
from collections import Counter, defaultdict

from . import prompts
from .llm import BudgetExceeded, HarnessError, MeteredClient, ask_json
from .suite import Suite, app, append_jsonl, read_jsonl, write_jsonl

OVERSAMPLE = 3          # candidates drawn per wanted case, since skipping is allowed
MAX_PASSAGES = 40       # passages of one document shown to the generator, centred on the focus

_EVIDENCE = {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["chunk_id", "quote"],
    "properties": {"chunk_id": {"type": "string"}, "quote": {"type": "string"}}}}

SCHEMA_ANSWERABLE = {
    "type": "object", "additionalProperties": False,
    "required": ["skip", "skip_reason", "question", "reference_answer", "key_facts", "evidence",
                 "question_type", "difficulty", "why_hard"],
    "properties": {
        "skip": {"type": "boolean"}, "skip_reason": {"type": "string"},
        "question": {"type": "string"}, "reference_answer": {"type": "string"},
        "key_facts": {"type": "array", "items": {"type": "string"}},
        "evidence": _EVIDENCE,
        "question_type": {"type": "string", "enum": ["lookup", "explain", "multi_passage"]},
        "difficulty": {"type": "string", "enum": ["plain", "hard"]},
        "why_hard": {"type": "string"},
    },
}
SCHEMA_ABSENT = {
    "type": "object", "additionalProperties": False,
    "required": ["skip", "skip_reason", "question", "absent_fact", "note"],
    "properties": {"skip": {"type": "boolean"}, "skip_reason": {"type": "string"},
                   "question": {"type": "string"}, "absent_fact": {"type": "string"}, "note": {"type": "string"}},
}
SCHEMA_FALSE = {
    "type": "object", "additionalProperties": False,
    "required": ["skip", "skip_reason", "question", "invented_terms", "absent_fact", "note"],
    "properties": {"skip": {"type": "boolean"}, "skip_reason": {"type": "string"},
                   "question": {"type": "string"},
                   "invented_terms": {"type": "array", "items": {"type": "string"}},
                   "absent_fact": {"type": "string"}, "note": {"type": "string"}},
}
_FLAG = {"type": "object", "additionalProperties": False, "required": ["flagged", "reason"],
         "properties": {"flagged": {"type": "boolean"}, "reason": {"type": "string"}}}


def _audit_schema(flags: list[str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["flags", "overall"],
            "properties": {
                "flags": {"type": "object", "additionalProperties": False, "required": flags,
                          "properties": {f: _FLAG for f in flags}},
                "overall": {"type": "string", "enum": ["ok", "review", "broken"]}}}


AUDIT_FLAGS = ["ambiguous", "gold_suspect", "key_fact_overreach", "answer_leak", "unnatural", "other"]
AUDIT_FLAGS_UNANS = ["answerable_here", "giveaway", "off_topic", "real_name", "other"]


def pmap(fn, items, workers: int = 6):
    """Run fn over items concurrently, yielding (item, result_or_None, HarnessError_or_None) as each
    one finishes, so the caller can write every finished row to disk before the next arrives.
    A crash inside one item is reported as that item's error and never discards the others."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fn, it): it for it in items}
        for fut in concurrent.futures.as_completed(futures):
            try:
                yield futures[fut], fut.result(), None
            except HarnessError as exc:
                yield futures[fut], None, exc
            except BudgetExceeded:
                for f in futures:
                    f.cancel()
                raise
            except Exception as exc:  # noqa: BLE001
                yield futures[fut], None, HarnessError("harness", f"{type(exc).__name__}: {str(exc)[:300]}")


# ── document index ─────────────────────────────────────────────────────────

def doc_index(suite: Suite, rebuild: bool = False) -> dict:
    """{source: {"type", "title", "chunks": [ids]}} for every document in the index."""
    path = suite.work / "doc_index.json"
    if path.exists() and not rebuild:
        return json.loads(path.read_text())
    coll = app().embedder._get_collection()
    docs: dict = {}
    total = coll.count()
    for off in range(0, total, 5000):
        got = coll.get(limit=5000, offset=off, include=["metadatas"])
        for cid, meta in zip(got["ids"], got["metadatas"]):
            d = docs.setdefault(meta.get("source", ""), {"type": meta.get("source_type", ""),
                                                         "title": meta.get("title", ""), "chunks": []})
            d["chunks"].append(cid)
    for d in docs.values():
        d["chunks"].sort()
    path.write_text(json.dumps(docs))
    return docs


def doc_passages(source: str) -> list[dict]:
    coll = app().embedder._get_collection()
    got = coll.get(where={"source": source}, include=["documents", "metadatas"])
    rows = [{"id": i, "text": t, "metadata": m} for i, t, m in zip(got["ids"], got["documents"], got["metadatas"])]
    rows.sort(key=lambda r: (str(r["metadata"].get("section", "")), int(r["metadata"].get("chunk_index", 0) or 0), r["id"]))
    return rows


def passages_by_id(ids: list[str]) -> dict:
    if not ids:
        return {}
    coll = app().embedder._get_collection()
    got = coll.get(ids=list(dict.fromkeys(ids)), include=["documents", "metadatas"])
    return {i: {"id": i, "text": t, "metadata": m} for i, t, m in zip(got["ids"], got["documents"], got["metadatas"])}


def render_document(passages: list[dict], focus_id: str | None = None) -> str:
    if focus_id and len(passages) > MAX_PASSAGES:
        at = next((i for i, p in enumerate(passages) if p["id"] == focus_id), 0)
        lo = max(0, min(at - MAX_PASSAGES // 2, len(passages) - MAX_PASSAGES))
        passages = passages[lo:lo + MAX_PASSAGES]
    meta = passages[0]["metadata"] if passages else {}
    head = (f'<document source_type="{meta.get("source_type", "")}" title="{_attr(meta.get("title", ""))}" '
            f'published="{meta.get("published", "")}">')
    body = []
    for p in passages:
        focus = ' focus="true"' if p["id"] == focus_id else ""
        section = _attr(str(p["metadata"].get("section", "")))
        body.append(f'<passage id="{p["id"]}" section="{section}"{focus}>\n{p["text"]}\n</passage>')
    return head + "\n" + "\n".join(body) + "\n</document>"


def _attr(s: str) -> str:
    return s.replace('"', "'").replace("\n", " ")[:200]


# ── sampling ───────────────────────────────────────────────────────────────

def _in_stratum(source: str, doc: dict, spec: dict) -> bool:
    if spec.get("types") and doc["type"] not in spec["types"]:
        return False
    if spec.get("prefixes") and not any(source.startswith(p) for p in spec["prefixes"]):
        return False
    if any(source.startswith(p) for p in spec.get("exclude_prefixes", [])):
        return False
    return True


def sample(suite: Suite) -> None:
    """Seeded stratified draw of (document, focus passage) candidates. No API calls."""
    docs = doc_index(suite)
    seed = suite.cfg["seed"]
    legacy_docs = {s for c in read_jsonl(suite.work / "legacy_cases.jsonl") for s in c.get("gold_sources", [])}
    rows, used = [], set()
    # A follow-up suite must be fresh: every document an earlier suite kept a question from is
    # out of the frame, so nothing that informed tuning can reappear as a test question.
    for other in suite.cfg.get("exclude_suites", []):
        for c in read_jsonl(suite.dir.parent / other / "cases.jsonl"):
            used.update(c.get("gold_sources", []))
            used.add((c.get("provenance") or {}).get("source_document"))
    used.discard(None)
    if used:
        print(f"excluding {len(used)} documents already used by {', '.join(suite.cfg['exclude_suites'])}")
    plan = [("answerable", name, spec) for name, spec in suite.cfg["strata"].items()]
    plan += [(kind, f"un-{kind}", spec) for kind, spec in suite.cfg.get("unanswerable", {}).items()]
    for kind, name, spec in plan:
        frame = sorted(s for s, d in docs.items() if _in_stratum(s, d, spec) and s not in used
                       and (spec.get("allow_legacy_docs") or s not in legacy_docs))
        rng = random.Random(f"{seed}:{name}")
        rng.shuffle(frame)
        picked = frame[: spec["n"] * suite.cfg.get("oversample", OVERSAMPLE)]
        used.update(picked)  # one case per document, across the whole suite
        for order, source in enumerate(picked):
            rows.append({"kind": kind, "stratum": name, "order": order, "source": source,
                         "focus": random.Random(f"{seed}:{source}").choice(docs[source]["chunks"]),
                         "frame_size": len(frame), "doc_in_legacy": source in legacy_docs})
        print(f"{name:24} frame {len(frame):6}  want {spec['n']:3}  candidates {len(picked)}")
    write_jsonl(suite.work / "candidates.jsonl", rows)


# ── generation ─────────────────────────────────────────────────────────────

def _audience(suite: Suite) -> dict:
    return {"library": suite.cfg["audience"]["library"], "user": suite.cfg["audience"]["user"]}


def _generate_one(suite: Suite, client: MeteredClient, cand: dict) -> dict:
    passages = doc_passages(cand["source"])
    kind = cand["kind"]
    if kind == "answerable":
        system, schema = prompts.GEN_ANSWERABLE.format(**_audience(suite)), SCHEMA_ANSWERABLE
        user = render_document(passages, cand["focus"])
    elif kind == "absent_detail":
        system, schema = prompts.GEN_ABSENT_DETAIL.format(**_audience(suite)), SCHEMA_ABSENT
        user = render_document(passages, cand["focus"])
    else:
        system, schema = prompts.GEN_FALSE_PREMISE.format(**_audience(suite)), SCHEMA_FALSE
        user = render_document(passages, cand["focus"])
    data, rec = ask_json(client, f"generate:{kind}", suite.model("generator"), system, user, schema,
                         effort="medium", max_tokens=6000)
    return {**cand, "output": data, "generator_model": rec.model}


def generate(suite: Suite, client: MeteredClient, workers: int = 6) -> None:
    """Work through each stratum's candidates in their random order until enough cases are accepted."""
    cands = read_jsonl(suite.work / "candidates.jsonl")
    out_path = suite.work / "generated.jsonl"
    wanted = {name: spec["n"] for name, spec in suite.cfg["strata"].items()}
    wanted.update({f"un-{k}": spec["n"] for k, spec in suite.cfg.get("unanswerable", {}).items()})
    by_stratum = defaultdict(list)
    for c in cands:
        by_stratum[c["stratum"]].append(c)
    while True:
        done = {r["source"]: r for r in read_jsonl(out_path)}
        todo = []
        for name, items in by_stratum.items():
            accepted = sum(1 for c in items if c["source"] in done and _accepted(done[c["source"]]))
            pending = [c for c in items if c["source"] not in done]
            todo += pending[: max(0, wanted[name] - accepted)]
        if not todo:
            break
        for cand, row, err in pmap(lambda c: _generate_one(suite, client, c), todo, workers):
            if err:
                append_jsonl(suite.work / "errors.jsonl", {"stage": "generate", "source": cand["source"],
                                                          "class": err.failure_class, "error": str(err)})
                row = {**cand, "output": None, "error": err.failure_class}
            else:
                row["evidence_check"] = _check_evidence(row) if row["kind"] == "answerable" else None
                if row["kind"] == "false_premise" and not row["output"]["skip"]:
                    row["invented_hits"] = _phrase_hits(row["output"]["invented_terms"])
            append_jsonl(out_path, row)
        print(f"generated {len(todo)} more; spend ${client.ledger.total():.2f}")
    rows = read_jsonl(out_path)
    for name in by_stratum:
        mine = [r for r in rows if r["stratum"] == name]
        print(f"{name:24} tried {len(mine):3}  accepted {sum(_accepted(r) for r in mine):3}  "
              f"skipped {sum(bool(r.get('output') and r['output']['skip']) for r in mine):3}")


def _accepted(row: dict) -> bool:
    out = row.get("output")
    if not out or out["skip"]:
        return False
    if row["kind"] == "answerable":
        return bool(row.get("evidence_check", {}).get("ok"))
    if row["kind"] == "false_premise":
        return bool(out["invented_terms"]) and row.get("invented_hits") == 0
    return True


def _norm(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


def _check_evidence(row: dict) -> dict:
    """A quote counts only if it appears verbatim in a passage of the document. This is the
    guard against an answer key that the generator made up."""
    out = row["output"]
    if out["skip"]:
        return {"ok": False, "reason": "skipped"}
    passages = doc_passages(row["source"])
    gold, missing = [], 0
    for ev in out["evidence"]:
        q = _norm(ev["quote"])
        holders = [p["id"] for p in passages if q and q in _norm(p["text"])]
        if holders:
            gold += holders
        else:
            missing += 1
    ok = bool(gold) and missing == 0 and 1 <= len(out["key_facts"]) <= 3 and bool(out["question"].strip())
    return {"ok": ok, "gold_passage_ids": sorted(set(gold)), "quotes_missing": missing}


def _phrase_hits(terms: list[str]) -> int:
    """How many passages contain an invented name as an exact phrase. Must be zero."""
    emb = app().embedder
    conn = emb._kw_connect(readonly=True)
    if conn is None:
        raise HarnessError("config", "keyword index missing; cannot verify invented names are absent")
    try:
        hits = 0
        for t in terms:
            toks = re.findall(r"[A-Za-z0-9]+", t)
            if not toks:
                continue
            phrase = '"' + " ".join(toks) + '"'
            hits += conn.execute("select count(*) from chunks where chunks match ?", (phrase,)).fetchone()[0]
        return hits
    finally:
        conn.close()


# ── legacy cases ───────────────────────────────────────────────────────────

def import_legacy(suite: Suite, client: MeteredClient, files: list[str], workers: int = 6) -> None:
    """Bring hand-written questions from the original harness into the new schema.
    The question text is kept as is; a model writes the answer key from the gold document,
    and the same evidence check applies. They are tagged legacy and always land in dev."""
    out_path = suite.work / "legacy_cases.jsonl"
    done = {c["question"] for c in read_jsonl(out_path)}
    items = []
    for f in files:
        prefix = "h" if "holdout" in Path(f).name else "m"   # the two original files number from 1 each
        for q in read_jsonl(Path(f).expanduser()):
            if q["q"] not in done:
                items.append({**q, "_prefix": prefix})

    def one(q: dict) -> dict:
        base = {"id": f"legacy-{q['_prefix']}{int(q['id']):03d}", "split": "dev", "question": q["q"],
                "legacy_facts": q.get("facts", []),
                "provenance": {"origin": "legacy", "question_written_by": "model, from the source document",
                               "reviewed_by": None}}
        if not q["gold"]:
            return {**base, "kind": "unanswerable", "tags": ["unanswerable", "off_domain", "legacy"],
                    "reference_answer": "", "key_facts": [], "gold_sources": [], "gold_passage_ids": [],
                    "evidence": [], "why_hard": "Off-topic for the library; a floor check.",
                    "unanswerable": {"type": "off_domain", "absent_fact": "The library has nothing on this subject.",
                                     "note": ""}}
        passages = [p for s in q["gold"][:1] for p in doc_passages(s)]
        user = f"<question>{q['q']}</question>\n" + render_document(passages)
        data, rec = ask_json(client, "generate:legacy", suite.model("generator"), prompts.GEN_LEGACY, user,
                             SCHEMA_ANSWERABLE, effort="medium", max_tokens=6000)
        check = _check_evidence({"output": data, "source": q["gold"][0]})
        base["provenance"]["answer_key_by"] = rec.model
        return {**base, "kind": "answerable", "tags": [q.get("type", "legacy"), data["question_type"], "legacy"],
                "reference_answer": data["reference_answer"], "key_facts": data["key_facts"],
                "gold_sources": q["gold"], "gold_passage_ids": check.get("gold_passage_ids", []),
                "evidence": data["evidence"], "why_hard": data["why_hard"],
                "_evidence_ok": check["ok"], "_skip": data["skip"]}

    for q, row, err in pmap(one, items, workers):
        if err:
            append_jsonl(suite.work / "errors.jsonl", {"stage": "legacy", "id": q["id"], "class": err.failure_class,
                                                      "error": str(err)})
        else:
            append_jsonl(out_path, row)
    rows = read_jsonl(out_path)
    bad = [r["id"] for r in rows if r["kind"] == "answerable" and (not r["_evidence_ok"] or r["_skip"])]
    print(f"legacy cases: {len(rows)}; answer key failed the evidence check on: {bad or 'none'}")


# ── assemble, audit, split ─────────────────────────────────────────────────

def assemble(suite: Suite) -> list[dict]:
    """Turn accepted generations into cases (split not yet assigned)."""
    cases, n = [], Counter()
    for r in sorted(read_jsonl(suite.work / "generated.jsonl"), key=lambda r: (r["stratum"], r["order"])):
        if not _accepted(r):
            continue
        out, stratum = r["output"], r["stratum"]
        want = (suite.cfg["strata"].get(stratum) or suite.cfg["unanswerable"][r["kind"]])["n"]
        if n[stratum] >= want:
            continue
        n[stratum] += 1
        prov = {"origin": "generated", "generator_model": r["generator_model"], "source_document": r["source"],
                "focus_passage": r["focus"], "reviewed_by": None}
        if r["kind"] == "answerable":
            tags = [stratum, out["question_type"], out["difficulty"]] + (["doc_in_legacy"] if r["doc_in_legacy"] else [])
            cases.append({"id": f"{stratum}-{n[stratum]:03d}", "split": "", "kind": "answerable", "tags": tags,
                          "question": out["question"].strip(), "reference_answer": out["reference_answer"],
                          "key_facts": out["key_facts"], "gold_sources": [r["source"]],
                          "gold_passage_ids": r["evidence_check"]["gold_passage_ids"], "evidence": out["evidence"],
                          "why_hard": out["why_hard"], "provenance": prov})
        else:
            cases.append({"id": f"{stratum}-{n[stratum]:03d}", "split": "", "kind": "unanswerable",
                          "tags": ["unanswerable", r["kind"]], "question": out["question"].strip(),
                          "reference_answer": "", "key_facts": [], "gold_sources": [], "gold_passage_ids": [],
                          "evidence": [], "why_hard": out["note"], "provenance": prov,
                          "unanswerable": {"type": r["kind"], "absent_fact": out["absent_fact"], "note": out["note"],
                                           "invented_terms": out.get("invented_terms", [])}})
    for c in read_jsonl(suite.work / "legacy_cases.jsonl"):
        if c["kind"] == "answerable" and (not c.get("_evidence_ok") or c.get("_skip")):
            c["tags"] = c["tags"] + ["answer_key_unverified"]
        cases.append({k: v for k, v in c.items() if not k.startswith("_")})
    return cases


def _audit_case(suite: Suite, client: MeteredClient, c: dict) -> dict:
    if c["kind"] == "answerable":
        ps = passages_by_id(c["gold_passage_ids"]) or {p["id"]: p for p in doc_passages(c["gold_sources"][0])[:6]}
        user = (f"<question>{c['question']}</question>\n<reference_answer>{c['reference_answer']}</reference_answer>\n"
                f"<key_facts>\n{_numbered(c['key_facts'])}\n</key_facts>\n" + render_document(list(ps.values())))
        data, _ = ask_json(client, "audit", suite.model("auditor"), prompts.AUDITOR, user,
                           _audit_schema(AUDIT_FLAGS), effort="medium")
    else:
        src = c["provenance"].get("source_document")
        doc = render_document(doc_passages(src), c["provenance"].get("focus_passage")) if src else "<document/>"
        user = (f"<question>{c['question']}</question>\n<believed_absent>{c['unanswerable']['absent_fact']}"
                f"</believed_absent>\n{doc}")
        data, _ = ask_json(client, "audit", suite.model("auditor"), prompts.AUDITOR_UNANSWERABLE, user,
                           _audit_schema(AUDIT_FLAGS_UNANS), effort="medium")
    return {"id": c["id"], **data}


def audit(suite: Suite, client: MeteredClient, workers: int = 6) -> None:
    """Tier 3 of the checklist: one isolated auditor call per case."""
    out_path = suite.work / "audit.jsonl"
    done = {r["id"] for r in read_jsonl(out_path)}
    todo = [c for c in assemble(suite) if c["id"] not in done]
    for c, row, err in pmap(lambda c: _audit_case(suite, client, c), todo, workers):
        if err:
            append_jsonl(suite.work / "errors.jsonl", {"stage": "audit", "id": c["id"], "class": err.failure_class,
                                                      "error": str(err)})
        else:
            append_jsonl(out_path, row)
    rows = read_jsonl(out_path)
    print("audit:", dict(Counter(r["overall"] for r in rows)),
          "flags:", dict(Counter(f for r in rows for f, v in r["flags"].items() if v["flagged"])))


SCHEMA_REPAIR = {
    "type": "object", "additionalProperties": False,
    "required": ["action", "what_changed", "question", "reference_answer", "key_facts", "evidence"],
    "properties": {"action": {"type": "string", "enum": ["keep", "revise", "drop"]},
                   "what_changed": {"type": "string"}, "question": {"type": "string"},
                   "reference_answer": {"type": "string"},
                   "key_facts": {"type": "array", "items": {"type": "string"}}, "evidence": _EVIDENCE},
}


def repair(suite: Suite, client: MeteredClient, workers: int = 6) -> None:
    """Act on the audit. Every answerable case the auditor flagged is revised by a separate call,
    its evidence is re-verified by string match, and it is audited again. A revised case gets a
    new id (suffix "r") so nothing cached for the old wording can be reused. The split a case was
    drawn into does not change, and no system's score is consulted. Runs before `seal` only."""
    cases = suite.cases()
    log_path = suite.work / "repair.jsonl"
    done = {r["id"] for r in read_jsonl(log_path)}
    todo = [c for c in cases if c["kind"] == "answerable" and (c.get("audit") or {}).get("flags")
            and c["id"] not in done and not c["provenance"].get("repaired")]

    def one(c: dict) -> dict:
        flags = "\n".join(f"- {f}: {reason}" for f, reason in c["audit"]["flags"].items())
        doc = render_document(doc_passages(c["gold_sources"][0]), c["provenance"].get("focus_passage"))
        user = (f"<question>{c['question']}</question>\n<reference_answer>{c['reference_answer']}</reference_answer>\n"
                f"<key_facts>\n{_numbered(c['key_facts'])}\n</key_facts>\n<auditor_flags>\n{flags}\n</auditor_flags>\n{doc}")
        data, rec = ask_json(client, "repair", suite.model("generator"), prompts.REPAIR, user, SCHEMA_REPAIR,
                             effort="medium", max_tokens=6000)
        out = {"id": c["id"], "action": data["action"], "what_changed": data["what_changed"], "new": None}
        if data["action"] != "revise":
            return out
        check = _check_evidence({"output": {**data, "skip": False}, "source": c["gold_sources"][0]})
        if not check["ok"]:
            return {**out, "action": "drop", "what_changed": "revision failed the verbatim evidence check"}
        new = {**c, "id": c["id"] + "r", "question": data["question"].strip(),
               "reference_answer": data["reference_answer"], "key_facts": data["key_facts"],
               "evidence": data["evidence"], "gold_passage_ids": check["gold_passage_ids"],
               "tags": [t for t in c["tags"] if t != "audit_review"],
               "provenance": {**c["provenance"], "repaired": True, "repaired_by": rec.model,
                              "flags_before_repair": c["audit"]["flags"], "what_changed": data["what_changed"]}}
        second = _audit_case(suite, client, new)
        if second["overall"] == "broken":
            return {**out, "action": "drop", "what_changed": "still broken after revision"}
        if second["overall"] == "review":
            new["tags"] = new["tags"] + ["audit_review"]
        new["audit"] = {"overall": second["overall"],
                        "flags": {f: v["reason"] for f, v in second["flags"].items() if v["flagged"]}}
        return {**out, "new": new}

    for c, row, err in pmap(one, todo, workers):
        if err:
            append_jsonl(suite.work / "errors.jsonl", {"stage": "repair", "id": c["id"], "class": err.failure_class,
                                                      "error": str(err)})
        else:
            append_jsonl(log_path, row)
    log = {r["id"]: r for r in read_jsonl(log_path)}
    out = []
    for c in cases:
        r = log.get(c["id"])
        if r is None or r["action"] == "keep":
            out.append(c)
        elif r["action"] == "revise":
            out.append(r["new"])
    write_jsonl(suite.cases_path, sorted(out, key=lambda c: c["id"]))
    print("repair:", dict(Counter(r["action"] for r in log.values())),
          "| after repair:", dict(Counter((c.get("audit") or {}).get("overall") for c in out)),
          "| by split and kind:", dict(Counter((c["split"], c["kind"]) for c in out)))


def _numbered(items: list[str]) -> str:
    return "\n".join(f"{i}. {x}" for i, x in enumerate(items, 1))


def finalize(suite: Suite) -> None:
    """Drop cases the audit called broken, then draw the dev/test split at random within each
    stratum. The split never looks at any system's score."""
    audits = {r["id"]: r for r in read_jsonl(suite.work / "audit.jsonl")}
    cases = assemble(suite)
    missing = [c["id"] for c in cases if c["id"] not in audits]
    if missing:
        raise SystemExit(f"{len(missing)} cases have no audit yet (e.g. {missing[:3]}); run `audit` first")
    kept, dropped = [], []
    for c in cases:
        a = audits[c["id"]]
        if a["overall"] == "broken":
            dropped.append(c["id"])
            continue
        if a["overall"] == "review":
            c["tags"] = c["tags"] + ["audit_review"]
        c["audit"] = {"overall": a["overall"],
                      "flags": {f: v["reason"] for f, v in a["flags"].items() if v["flagged"]}}
        kept.append(c)
    rng = random.Random(f"{suite.cfg['seed']}:split")
    groups = defaultdict(list)
    for c in kept:
        if "legacy" in c["tags"]:
            c["split"] = "dev"   # their answers already informed past decisions
        else:
            groups[(c["kind"], c["tags"][1] if c["kind"] == "unanswerable" else c["tags"][0])].append(c)
    frac = suite.cfg["test_fraction"]
    for _, items in sorted(groups.items()):
        items.sort(key=lambda c: c["id"])
        rng.shuffle(items)
        n_test = round(len(items) * frac)
        for i, c in enumerate(items):
            c["split"] = "test" if i < n_test else "dev"
    kept.sort(key=lambda c: c["id"])
    write_jsonl(suite.cases_path, kept)
    print(f"cases written: {len(kept)} (dropped as broken: {len(dropped)} {dropped})")
    print("by split and kind:", dict(Counter((c["split"], c["kind"]) for c in kept)))
