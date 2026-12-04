"""
Checks on the question set that need no model (tier 1 of the audit checklist):
duplicates, how much each question's wording overlaps the passage it was written from,
where in its document the evidence sits, and how the strata and splits came out.
The overlap number matters most here. A question that reuses the source's words is easy
for keyword search, so the set would flatter the very feature under test.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from statistics import mean, median

from .suite import Suite, app

_WORD = re.compile(r"[a-z0-9]+")


def _content(text: str) -> set[str]:
    stop = app().embedder._KW_STOP
    return {w for w in _WORD.findall(text.lower()) if w not in stop and len(w) > 2}


def overlap(question: str, passage: str) -> float:
    """Share of the question's content words that appear in the passage."""
    q = _content(question)
    return len(q & _content(passage)) / len(q) if q else 0.0


def compute(suite: Suite) -> dict:
    from .build import doc_index, passages_by_id
    cases = suite.cases("all")
    docs = doc_index(suite)
    texts = passages_by_id([i for c in cases for i in c.get("gold_passage_ids", [])])
    groups: dict = {"new": [], "legacy": []}
    position = []
    for c in cases:
        if c["kind"] != "answerable" or not c["gold_passage_ids"]:
            continue
        best = max(overlap(c["question"], texts[i]["text"]) for i in c["gold_passage_ids"] if i in texts)
        groups["legacy" if "legacy" in c["tags"] else "new"].append(best)
        chunks = docs.get(c["gold_sources"][0], {}).get("chunks", [])
        focus = c["provenance"].get("focus_passage")
        if focus in chunks and len(chunks) > 1:
            position.append(chunks.index(focus) / (len(chunks) - 1))
    questions = Counter(re.sub(r"\W+", " ", c["question"].lower()).strip() for c in cases)
    out = {
        "cases": len(cases),
        "by_split_kind": {f"{s}/{k}": n for (s, k), n in sorted(Counter((c["split"], c["kind"]) for c in cases).items())},
        "duplicate_questions": sum(n - 1 for n in questions.values() if n > 1),
        "question_words_median": median(len(c["question"].split()) for c in cases),
        "key_facts_per_case": dict(sorted(Counter(len(c["key_facts"]) for c in cases if c["kind"] == "answerable").items())),
        "question_type": dict(Counter(c["tags"][1] for c in cases if c["kind"] == "answerable" and len(c["tags"]) > 1)),
        "lexical_overlap_with_gold_passage": {k: {"n": len(v), "mean": round(mean(v), 3), "median": round(median(v), 3)}
                                              for k, v in groups.items() if v},
        "focus_position_in_document": ({"n": len(position), "first_third": sum(p < 1 / 3 for p in position),
                                        "middle_third": sum(1 / 3 <= p < 2 / 3 for p in position),
                                        "last_third": sum(p >= 2 / 3 for p in position)} if position else None),
        "audit": dict(Counter((c.get("audit") or {}).get("overall", "none") for c in cases)),
    }
    (suite.work / "set_stats.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))
    return out
