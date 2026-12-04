"""
query_rewriter.py - Turn a raw user question into retrieval queries.

One Haiku call produces:

  1. A standalone version of the question (pronouns and references resolved from the
     conversation so far).
  2. Two alternate phrasings that expand acronyms, swap synonyms and name the people,
     organisations and places involved, so retrieval can reach passages the raw wording
     would miss.
  3. Translations of the question into the languages its sources are likely written in.
     A library of open-source reporting holds Russian, Ukrainian, Chinese or Persian
     originals next to English coverage, and a keyword only matches text in its own
     language. An English question about a Russian ministry is therefore also asked in
     Russian.

`plan()` returns which of these go to the vector index and which to the keyword index;
`embedder.search_multi()` fuses the results.

Failure mode: if the Haiku call fails for any reason the plan falls back to the question
as typed, so chat always makes progress.
"""

import json
import logging
import re

import anthropic

import config

logger = logging.getLogger(__name__)

_client: anthropic.Anthropic | None = None

_MAX_HISTORY_CHARS = 2000  # truncate long histories before sending to Haiku

_N_VARIATIONS = 3          # standalone + 2 alternates
_N_TRANSLATIONS = 3

_SYSTEM = """\
You turn a research question into search queries for a private document library.

The library is multilingual. Alongside English material it holds original-language sources, \
for example Russian, Ukrainian, Chinese, Persian and Arabic news and official notices. \
Passages are found by meaning and by exact keywords, and a keyword only matches text \
written in the same language and script.

Return:
- standalone: the question rewritten so it makes sense without any earlier conversation.
- variations: two alternate phrasings that would retrieve different but related passages. \
Expand acronyms, swap synonyms, and name the people, organisations and places involved.
- translations: for each language that original sources about this question's subject are \
likely to be written in (the language of the country, organisation or people the question \
is about), the standalone question translated into that language. Write it the way a native \
speaker would search: native script, and the usual native spelling of every name. \
Give at most three, most likely first. Return an empty list when the sources would be in English.

Keep each query under 30 words."""

_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["standalone", "variations", "translations"],
    "properties": {
        "standalone": {"type": "string"},
        "variations": {"type": "array", "items": {"type": "string"}},
        "translations": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["language", "query"],
            "properties": {"language": {"type": "string"}, "query": {"type": "string"}}}},
    },
}


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return _client


def _format_history(history: list[dict] | None) -> str:
    """Render recent history as a compact transcript for the rewriter prompt."""
    if not history:
        return ""
    lines = []
    for msg in history[-6:]:  # last 3 exchanges
        role = msg.get("role", "?")
        content = msg.get("content", "")
        # Strip the "Context excerpts:" prefix that chat.py prepends
        if "Question:" in content:
            content = content.rsplit("Question:", 1)[-1].strip()
        content = content.strip()
        if len(content) > 400:
            content = content[:400] + "…"
        lines.append(f"{role}: {content}")
    transcript = "\n".join(lines)
    if len(transcript) > _MAX_HISTORY_CHARS:
        transcript = transcript[-_MAX_HISTORY_CHARS:]
    return transcript


def _extract_json(text: str) -> dict | None:
    """Pull the first JSON object out of a Haiku response, tolerating stray wrapping."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Fall back to grabbing the first {...} blob
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                return None
        return None


def _dedupe(queries: list[str]) -> list[str]:
    seen, out = set(), []
    for q in queries:
        q = (q or "").strip() if isinstance(q, str) else ""
        if q and q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out


def plan(question: str, history: list[dict] | None = None) -> dict:
    """
    The retrieval queries for a question, as {"dense": [...], "keyword": [...], "translations": [...]}.

    dense    every phrasing: standalone, variations, translations, and the question as typed.
             Vector search gains from each of them.
    keyword  the question as typed plus its translations. Paraphrases add words the author
             never used, which only dilutes an exact-match index. In a follow-up turn the
             standalone version is included too, because "what about it?" has no keywords.
    translations  the translated queries on their own, for display and for the evaluation.

    If the Haiku call fails or returns something unusable, both lists are just the question.
    """
    question = question.strip()
    if not question:
        return {"dense": [], "keyword": [], "translations": []}
    fallback = {"dense": [question], "keyword": [question], "translations": []}

    user_content_parts = []
    transcript = _format_history(history)
    if transcript:
        user_content_parts.append(f"Recent conversation:\n{transcript}")
    user_content_parts.append(f"Current question: {question}")
    user_content = "\n\n".join(user_content_parts)

    try:
        response = _get_client().messages.create(
            model=config.AUTOTAG_MODEL,
            max_tokens=1200,
            system=_SYSTEM,
            messages=[{"role": "user", "content": user_content}],
            output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
            **config.HAIKU_PARAMS,
        )
        raw = config.text_of(response)
    except Exception as exc:
        logger.warning("Query rewrite failed: %s - falling back to raw question", exc)
        return fallback

    data = _extract_json(raw)
    if not data or not isinstance(data, dict):
        logger.warning("Query rewrite returned unparseable JSON: %r", raw[:200])
        return fallback

    standalone = (data.get("standalone") or "").strip()
    phrasings = _dedupe([standalone] + list(data.get("variations") or []))[:_N_VARIATIONS]
    translations = []
    if config.QUERY_TRANSLATIONS:
        translations = _dedupe([t.get("query") for t in data.get("translations") or []
                                if isinstance(t, dict)])[:_N_TRANSLATIONS]

    # The question as typed always takes part, so the user's exact wording is never lost.
    dense = _dedupe(phrasings + translations + [question])
    keyword = _dedupe([question] + ([standalone] if transcript else []) + translations)
    return {"dense": dense or [question], "keyword": keyword or [question], "translations": translations}


def rewrite(question: str, history: list[dict] | None = None) -> list[str]:
    """Every retrieval query for the question, as a flat list. Kept for callers that only
    need the phrasings; `plan()` also says which of them suit keyword search."""
    return plan(question, history)["dense"]
