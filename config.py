"""
Project-wide configuration. Loads .env from the project folder and exposes constants.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env", override=True)

ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")
assert ANTHROPIC_API_KEY, "ANTHROPIC_API_KEY is not set. Copy .env.example to .env and add your key."

# ── Paths ──────────────────────────────────────────────────────────────────

# Folder of markdown documents to index. Relative paths resolve from the project folder.
DOCS_PATH = Path(os.environ.get("DOCS_PATH", "samples/library"))
if not DOCS_PATH.is_absolute():
    DOCS_PATH = PROJECT_ROOT / DOCS_PATH
CHROMA_PATH = os.environ.get("CHROMA_PATH", str(PROJECT_ROOT / "chroma_db"))

# ── ChromaDB ───────────────────────────────────────────────────────────────

COLLECTION_NAME = os.environ.get("COLLECTION_NAME", "documents")

# ── Models ─────────────────────────────────────────────────────────────────

# Haiku does the small jobs (auto-tagging, query rewrites, passage context);
# Sonnet writes the answers.
AUTOTAG_MODEL = os.environ.get("AUTOTAG_MODEL", "claude-haiku-5-5")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "claude-sonnet-5-5")
# Sonnet 5.5 always thinks before answering; effort sets how much (low, medium, high).
CHAT_EFFORT = os.environ.get("CHAT_EFFORT", "medium")
CHAT_MAX_TOKENS = 8000  # covers thinking plus the answer

# Haiku's jobs are short and mechanical, so they run without extended thinking.
HAIKU_PARAMS = {"thinking": {"type": "disabled"}}
CHAT_PARAMS = {"output_config": {"effort": CHAT_EFFORT}}


def text_of(response) -> str:
    """The text of a Messages API response. Newer models can put a thinking block first."""
    return "".join(b.text for b in response.content if getattr(b, "type", "") == "text")

# ── Contextual retrieval (see README, "Contextual retrieval") ─────────────
# When on, Haiku writes a short note placing each passage within its document,
# and that note is embedded and keyword-indexed together with the passage.
CONTEXTUAL_CHUNKS = os.environ.get("CONTEXTUAL_CHUNKS", "false").strip().lower() in ("1", "true", "yes", "on")
CONTEXT_WORKERS = int(os.environ.get("CONTEXT_WORKERS", "8"))  # parallel Haiku calls per document

# Passage size in tokens. MiniLM reads only the first 256 tokens of what it
# embeds, so with contextual retrieval on, smaller passages keep the end of
# each passage inside that window.
CHUNK_SIZE_TOKENS = int(os.environ.get("CHUNK_SIZE_TOKENS", "300"))

# ── Frontmatter fields that autotag fills when missing ────────────────────

AUTOTAG_FIELDS = {"topics", "tags", "entities", "status", "source_type"}

# ── Search (see README, "How search works" and "Results") ─────────────────

# Which model turns text into vectors.
#   ""  (default)   Chroma's built-in all-MiniLM-L6-v2: small, no extra install, English only.
#   BAAI/bge-m3     Multilingual. Use it when the library holds sources in other languages:
#                   an English question then finds a Russian or Chinese passage. Needs
#                   `pip install -r requirements-multilingual.txt` and `python main.py reindex`.
# Any sentence-transformers model name works. Each model keeps its own index, so switching
# back and forth never mixes vectors.
EMBED_MODEL = os.environ.get("EMBED_MODEL", "").strip()
if EMBED_MODEL in ("default", "all-MiniLM-L6-v2"):
    EMBED_MODEL = ""

# Passages handed to the model per question. The evaluation found the evidence in the top 20
# far more often than in the top 8, and the answers stayed grounded.
N_PASSAGES = int(os.environ.get("N_PASSAGES", "20"))

# Weight of a keyword-search list against a vector-search list when the two are fused.
KEYWORD_WEIGHT = float(os.environ.get("KEYWORD_WEIGHT", "3"))

# The query rewriter also translates the question into the languages its sources are likely
# written in, so keyword search can match them. Costs nothing extra: same single Haiku call.
QUERY_TRANSLATIONS = os.environ.get("QUERY_TRANSLATIONS", "true").strip().lower() in ("1", "true", "yes", "on")

# Source balancing: cap one dominant source type and boost the types you care most about.
# Off by default. On the full-library evaluation the cap removed the passage that held the
# answer more often than it made room for a better one. Set SOURCE_CAP to a positive number
# to turn it on. (Earlier versions read CAPPED_SOURCE_MAX and BOOST_FACTOR, with the cap on
# by default. Those names are no longer read, so an old .env cannot switch it back on by accident.)
CAPPED_SOURCE_TYPE = os.environ.get("CAPPED_SOURCE_TYPE", "report")
CAPPED_SOURCE_MAX = int(os.environ.get("SOURCE_CAP", "0"))
BOOSTED_SOURCE_TYPES = set(filter(None, os.environ.get("BOOSTED_SOURCE_TYPES", "article,analysis").split(",")))
BOOST_FACTOR = float(os.environ.get("SOURCE_BOOST", "1.0"))
