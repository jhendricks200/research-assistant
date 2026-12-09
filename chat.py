"""
RAG chat interface over the document library.

Retrieval pipeline:
  1. query_rewriter.plan() - Haiku turns the user's question into a standalone
     version, alternate phrasings (expanded acronyms, synonym swaps, named
     entities) and translations into the languages its sources are written in.
     Resolves pronouns/anaphora from conversation history.
  2. embedder.search_multi() - runs the queries against the vector index and the
     keyword index, and fuses the ranked lists via reciprocal rank fusion.
  3. Sonnet generates the answer with a relaxed grounding prompt: answer what
     the context supports, flag gaps explicitly, only refuse when context is
     completely unrelated.
"""

import logging
from pathlib import Path

import anthropic

import config
import embedder
import query_rewriter

logger = logging.getLogger(__name__)

MAX_HISTORY = 10  # conversation exchange pairs to keep (20 messages total)

_SYSTEM = """\
You are a research assistant for a private document library.
You answer questions using the retrieved excerpts below.

Rules:
1. Prefer the retrieved excerpts for any specific factual claim. If an excerpt directly supports a point, cite it.
2. Answer what the context supports. If the context only partially covers the question, answer the part it covers and explicitly flag what's missing (e.g., "The excerpts cover X but don't address Y - that would need more sources.").
3. Only refuse outright when the context is completely unrelated to the question. In that case say: "I don't have anything in my corpus on that - the retrieved excerpts cover [brief summary of what they're about instead]."
4. Cite sources with bracket markers that match the excerpt numbers, e.g. [1], [2], [3].
   - Place the marker at the end of the relevant clause or sentence.
   - Use multiple markers when a sentence draws on multiple excerpts: [1][3].
   - NEVER write parenthetical citations like (Source: "Title" - Topic, "Section").
   - NEVER name the article inline - the brackets do that work.
   - The reader sees a side rail with the full source for each numbered excerpt.
5. Be direct and analytical. Use bullet points when listing multiple items.
6. For follow-up questions, use conversation history for context but still cite retrieved excerpts for any new factual claims."""


NO_RESULTS_ANSWER = (
    "I don't have any articles in the knowledge base yet. "
    "Run `python main.py ingest` first."
)


def _build_context(results: list[dict]) -> str:
    parts = []
    for i, r in enumerate(results, 1):
        meta = r["metadata"]
        title = meta.get("title") or Path(meta.get("source", "unknown")).stem
        topic = meta.get("topics", "")
        section = meta.get("section", "")
        location = f'"{section}"' if section and section not in ("(intro)", "(full document)") else ""
        header = f"[{title} | {topic}{' | ' + location if location else ''}]"
        parts.append(f"--- Excerpt {i} {header} ---\n{r['text']}")
    return "\n\n".join(parts)


def retrieve(
    question: str,
    history: list[dict] | None = None,
    n_results: int | None = None,
    filters: dict | None = None,
    queries: dict | list[str] | None = None,
    **search_overrides,
) -> tuple[list[str], list[dict]]:
    """
    Steps 1 and 2 of the pipeline: plan the queries, then fused retrieval.

    Returns (queries, results). The evaluation harness calls this same function, passing
    `queries` to reuse a cached plan and `search_overrides` (keyword, vector, report_cap,
    keyword_weight ...) to switch individual retrieval features off. `queries` is a plan
    from query_rewriter.plan(), or a plain list that is used for both indexes.
    """
    if queries is None:
        # Standalone version, alternate phrasings and translations; history resolves "it" and "that".
        queries = query_rewriter.plan(question, history=history)
    if not isinstance(queries, dict):
        queries = {"dense": list(queries), "keyword": list(queries)}
    results = embedder.search_multi(queries["dense"], n_results=n_results, filters=filters,
                                    keyword_queries=queries["keyword"], **search_overrides)
    return queries["dense"], results


def build_user_message(question: str, results: list[dict]) -> str:
    """The user turn Claude sees: numbered excerpts, then the question."""
    return f"Context excerpts:\n\n{_build_context(results)}\n\n---\n\nQuestion: {question}"


def generate(messages: list[dict], client: anthropic.Anthropic | None = None):
    """Step 3: one Messages API call with the shipped model, prompt and settings. Returns the response."""
    client = client or anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return client.messages.create(
        model=config.CHAT_MODEL,
        max_tokens=config.CHAT_MAX_TOKENS,
        system=_SYSTEM,
        messages=messages,
        **config.CHAT_PARAMS,
    )


def ask(
    question: str,
    history: list[dict] | None = None,
    n_results: int | None = None,
    filters: dict | None = None,
    debug: bool = False,
) -> tuple[str, list[dict]]:
    """
    Ask a question against the document library.

    Args:
        question: The user's question.
        history: Conversation history list of {"role", "content"} dicts.
        n_results: Number of chunks to pass to the LLM after fusion (default config.N_PASSAGES).
        filters: Optional ChromaDB where-filter (e.g. {"status": "published"}).
        debug: If True, print rewritten queries and retrieved chunk scores.

    Returns:
        (answer_text, updated_history)
    """
    if history is None:
        history = []

    queries, results = retrieve(question, history, n_results=n_results, filters=filters)
    if debug:
        print("\n[debug] Rewritten queries:")
        for i, q in enumerate(queries, 1):
            print(f"  {i}. {q}")
        print(f"\n[debug] Fused {len(results)} chunks after RRF:")
        for i, r in enumerate(results, 1):
            meta = r["metadata"]
            title = meta.get("title") or Path(meta.get("source", "?")).stem
            sim = round(1 - r["distance"], 3)
            fused = round(r.get("fused_score", 0), 4)
            print(f"  {i}. sim={sim} fused={fused}  {title[:60]}")

    if not results:
        answer = NO_RESULTS_ANSWER
        history.append({"role": "user", "content": question})
        history.append({"role": "assistant", "content": answer})
        return answer, history

    # Keep the last MAX_HISTORY whole exchanges, then add the new question, so the
    # conversation sent never starts with an answer whose question was cut off.
    history = history[-MAX_HISTORY * 2:]
    history.append({"role": "user", "content": build_user_message(question, results)})

    response = generate(history)
    answer = config.text_of(response)
    if response.stop_reason == "refusal":
        category = getattr(getattr(response, "stop_details", None), "category", None)
        answer = (f"Claude declined to answer this question (safety category: {category or 'unspecified'}). "
                  "Rephrasing it, or asking about one part at a time, may help.")
    elif response.stop_reason == "max_tokens":
        answer += "\n\n[The answer was cut off at the length limit.]"
    history.append({"role": "assistant", "content": answer})

    return answer, history


def interactive(filters: dict | None = None, debug: bool = False) -> None:
    """Run an interactive RAG chat session in the terminal."""
    print("Research Assistant")
    print("Type your question, or 'quit' to exit.")
    if debug:
        print("[debug mode on - rewrites and retrieval scores will be printed]")
    print("=" * 55)

    history: list[dict] = []

    while True:
        try:
            question = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if not question:
            continue
        if question.lower() in ("quit", "exit", "q"):
            print("Goodbye!")
            break

        print("\nSearching the library...")
        answer, history = ask(question, history, filters=filters, debug=debug)
        print(f"\nAssistant: {answer}")
