# Research Assistant

A local question-answering assistant for a private library of markdown documents. Point it at a folder and ask questions in plain English. Every answer cites the passages it used with numbered markers, and you can click through to each source. When the library doesn't cover a question, the assistant says so instead of guessing.

I built it for a personal library of about 34,000 documents (148,727 passages). This repository holds the engine, a sample library made of my own engineering write-ups (READMEs, design docs and decision records from the projects on my site), and the evaluation harness I used to decide which retrieval changes to keep. Clone it and you can ask it about my work.

## How a question is answered

1. **Rewrite and translate.** Claude Haiku turns the question into a standalone version, resolving "it" and "that" from the conversation, plus two alternate phrasings that expand acronyms and swap in synonyms. When the subject's original sources are likely to be in another language, it also translates the question into up to three of them, in native script. An English question about a Russian ministry is asked in Russian too.
2. **Search two ways.** A vector index (ChromaDB, cosine similarity) is searched with every phrasing and translation. A keyword index (SQLite FTS5 with BM25 ranking) is searched with the question as typed and its translations. Each search returns its top 20 passages. Vector hits below 0.2 similarity are dropped.
3. **Fuse.** The ranked lists are merged with reciprocal rank fusion (k = 60). Keyword lists count three times as much as vector lists, because an exact match on a name, a number or a date is the stronger signal in a library of reporting.
4. **Answer.** Claude Sonnet gets the top 20 passages as numbered excerpts. It is told to answer only what they support, cite with markers like [1][3], say plainly what is missing when coverage is partial, and decline when the passages are unrelated to the question.

Optional topic filters apply to both indexes. Conversation history keeps the last 10 exchanges.

Two things happen at indexing time that the search depends on. Text that was saved in the wrong encoding (UTF-8 or Windows-1251 read as Latin-1, which turns "Кремль" into "ÐšÑ€ÐµÐ¼Ð»ÑŒ") is repaired before it is indexed. And the keyword index keeps words in every script, with Chinese, Japanese and Korean text indexed as overlapping character pairs because those languages do not put spaces between words.

### Multilingual libraries

The built-in embedding model (all-MiniLM-L6-v2) only understands English. That is fine for the sample library. For a library with other languages in it, switch to a multilingual model:

```bash
.venv/bin/pip install -r requirements-multilingual.txt   # about 1 GB with torch
echo "EMBED_MODEL=BAAI/bge-m3" >> .env
.venv/bin/python main.py reindex
```

`reindex` copies every passage from the existing index into a new one built with the new model, repairing text on the way, and rebuilds the keyword index beside it. The old index is left in place, so removing the `EMBED_MODEL` line switches back. The model is a 2.3 GB download on first use. On my library (148,727 passages) the embedding pass took about four hours on an Apple M4.

Source balancing from the first version (a cap on how many passages one source type may take, and a score boost for others) is still available through `SOURCE_CAP` and `SOURCE_BOOST`, and is off by default. The evaluation below is why.

## Results

On 55 held-out questions about my own library, the assistant gave an answer containing every required fact 63% of the time (95% interval 51 to 75). On the 12 questions the library cannot answer it declined or flagged the gap in 92% of runs, and 7 of the 1,151 factual claims in its answers had no supporting passage. The misses are retrieval misses: handed the right passages, the same model answered all 55.

These numbers come from a rebuilt evaluation. My first one reported 13 of 13 on a held-out set against 9 of 13 for vector search alone. When I audited it against Anthropic's guidance on evals, that result did not hold up: four questions changing is p = 0.125 on an exact paired test, the grader was substring matching, and the questions were written while reading the source. The new eval fixes each of those, and it did not reproduce the old headline. The method is in [eval/README.md](eval/README.md), the full tables are in [RESULTS.test.md](eval/suites/library/RESULTS.test.md), and the plan fixed before the held-out run is in [prereg.json](eval/suites/library/prereg.json).

### How it was measured

A model wrote one question for each of 112 documents sampled at random within six strata of the library (my own analysis, entity profiles, Telegram threads, daily briefs, think-tank reports, news reports). Every answer key had to quote the source verbatim, a separate auditor call reviewed every case, and flagged cases were repaired or dropped before any answer was generated. 20 of the 112 are unanswerable on purpose: a real document missing the detail asked for, or a real event with an invented name. 67 questions (55 answerable, 12 not) were sealed as the test split and run once, three runs per question, after the analysis plan was written down. Answers come from Claude Sonnet 5.5 through the app's own code path. Claude Opus 5.5 grades each required fact separately. The whole eval cost $25.92 over 5,202 API calls.

### Held-out results

| Shipped pipeline, 55 answerable and 12 unanswerable test questions | Result (95% interval) |
|---|---|
| Answer conveys every required fact | 63.0% (51 to 75) |
| Does so on all three runs of a question | 58.2% |
| The 8 retrieved passages contain every required fact | 61.8% (50 to 74) |
| Unanswerable question declined or gap flagged | 91.7% (78 to 100) |
| Answers with no claim the passages fail to state | 96.5% (93 to 99) |
| Same model given the evidence passages directly | 100% |
| Same model with no library | 0% |

When the passages lacked a required fact, the answer said the sources did not cover it in 45 of 59 runs and gave an answer anyway in 14.

### The retrieval change I shipped did not show a benefit

The one comparison I committed to in advance was the shipped pipeline (vector + keyword + source balancing) against vector search alone, on whether the 8 passages contain every required fact. The difference was +1.8 points (interval -5.5 to +9.7, p = 0.76): 6 questions better, 5 worse, 44 the same. With 55 questions a difference under about 13 points cannot be told from zero, so this is no detectable benefit, where my first eval had claimed a clear one.

The rest is exploratory, read after the fact, and each needs a fresh held-out set before I act on it:

| Variant, 55 test questions | Passages contain every required fact | Shipped minus variant, points (p) |
|---|---|---|
| Keyword search only | 73.9% | -12.1 (0.007) |
| Shipped, without the query rewrite | 69.1% | -7.3 (0.12) |
| Vector + keyword, no source balancing | 67.9% | -6.1 (0.06) |
| **Shipped** | **61.8%** | |
| Vector only | 60.0% | +1.8 (0.76) |
| Vector + source balancing, no keyword | 52.7% | +9.1 (0.010) |

Three things stand out. Keyword search alone found more than the shipped pipeline. Source balancing, which caps news reports at 3 of the 8 passages, appears to cost recall: on questions about news reports the shipped pipeline found the facts 41% of the time against 51% for vector search, while on my own analysis it found them 100% of the time against 88%. And the Haiku query rewrite did not help. All four think-tank questions failed under every variant.

### Limits

The judge passed its self-test, and when it graded a sample twice it changed 0 of 22 fact verdicts and 2 of 28 answered-or-declined verdicts. It has not yet been checked against a person's labels; a blind sample of 20 is prepared for that. The questions are model-written, with a median of 31 words and explicit dates and outlets, and on average 39% of a question's content words appear in its source passage. Real questions are shorter and vaguer, which probably flatters keyword search here. Some strata are small (4 or 5 test questions). The results describe one frozen copy of one library.

### Earlier experiments, not re-run

My first eval also tried a cross-encoder reranker (bge-reranker-base) and a stronger embedding model (bge-base-en-v1.5) on 13 held-out questions. Neither found the right source more often than the shipped pipeline there, so I left them out. Thirteen questions cannot separate those variants, and I have not re-run them on the new set.

The default embedder reads only the first 256 tokens of each passage, and 81% of passages in my library are longer than that. That is why passage size is a setting, and why contextual retrieval (below) is paired with shorter passages.

## Contextual retrieval (optional)

A passage cut out of a longer document often loses what made it findable: "revenue grew 3% over the previous quarter" doesn't say whose revenue or which quarter. With `CONTEXTUAL_CHUNKS=true`, Claude Haiku reads each whole document during ingest and writes a 50 to 100 token note placing each passage within it, following Anthropic's [Contextual Retrieval](https://www.anthropic.com/engineering/contextual-retrieval) method. The note is embedded and keyword-indexed together with the passage. Claude still answers from the bare passage, and the sources rail shows the passage unchanged. In Anthropic's tests this cut top-20 retrieval failures by 35% with contextual embeddings alone and by 49% with contextual BM25 as well.

Because MiniLM reads only the first 256 tokens it embeds, the note pushes the end of a 300-token passage out of view. Pair it with smaller passages:

```bash
CONTEXTUAL_CHUNKS=true
CHUNK_SIZE_TOKENS=200
```

Changing either setting re-indexes each file once on the next `main.py ingest`. Notes are cached in `chroma_db/context_cache.sqlite`, so later ingests only pay for new or edited passages. If a Haiku call fails, the passage is indexed without its note and the file is retried on the next ingest. On a library the size of mine (34,000 documents) expect a first run of several hours and, by my estimate at Haiku 5.5 prices, a few tens of dollars. Index a copy first (`CHROMA_PATH=chroma_db_ctx`) and compare with the eval harness before switching over; see "Run the tests".

I haven't measured it on my library yet, so it is off by default until the numbers are in.

## Run it

You need Python 3.11 or newer and an Anthropic API key.

```bash
git clone <this repository> research-assistant
cd research-assistant
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then put your key in .env
```

The default `DOCS_PATH` is `samples/library`: 15 technical write-ups from my projects (Agent Rooms, the transit delay predictor, Shiori, the lead qualification pipeline, the LLM source monitor, an earlier RAG chatbot and this assistant). Index it and ask away:

```bash
.venv/bin/python main.py ingest      # embeds the documents and builds the keyword index
.venv/bin/python main.py chat        # terminal chat
./start-web.sh                       # web UI at http://127.0.0.1:8787
```

Try "Why did Agent Rooms attach to Discord and GitHub instead of building its own platform?" or "What does the transit app refuse to show until its data passes quality checks?"

To use your own documents, set `DOCS_PATH=library` in `.env`, import a folder of markdown or text files and ingest it:

```bash
.venv/bin/python import_folder.py ~/path/to/notes
```

Other commands are `main.py query "text"` (raw search results), `main.py stats`, `main.py watch` (re-index files as they change), `main.py keywords` (rebuild the keyword index) and `main.py reindex` (rebuild the index with another embedding model).

## Run the tests

The offline tests index a tiny fixture library (12 made-up notes about brewing coffee, in `tests/fixtures/`) and check the retrieval mechanics without calling any API:

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests -q
```

The evaluation harness lives in `eval/harness/` and is described in [eval/README.md](eval/README.md). `python -m pytest tests/test_eval_harness.py` runs all of it offline against a fake model, including the frozen copy of the first pipeline and the retrieval lab. `eval/questions.jsonl` holds 12 hand-written questions about the sample library, which the harness can import as development cases (`python -m eval.harness <suite> legacy eval/questions.jsonl`).

To score contextual retrieval, build a second index (`CONTEXTUAL_CHUNKS=true CHUNK_SIZE_TOKENS=200 CHROMA_PATH=chroma_db_ctx`, then `main.py ingest`) and run a suite against it.

## Adding sources

Every document is a markdown file in the library folder with YAML frontmatter:

```yaml
---
title: Example
source_type: article        # article, analysis, note, report or reference
status: published
topics: [Retrieval]
tags: [BM25, ranking]
entities: [SQLite]
---
```

Missing `topics`, `tags`, `entities`, `status` or `source_type` fields are filled by Claude Haiku during ingest, and the result is written back to the file. Filenames must be unique, because chunks are keyed by filename. To pull from another system, write an importer that produces files in this shape, the way `import_folder.py` does.

## Layout

| File | Role |
|---|---|
| `main.py` | CLI: ingest, watch, query, stats, chat, keywords, reindex |
| `pipeline.py` | Per-file flow: auto-tag, parse, chunk, normalize, embed. Skips unchanged files using a content hash. |
| `parser.py` | Frontmatter and section-aware chunking (about 300 tokens with 50 overlap, set by `CHUNK_SIZE_TOKENS`) |
| `autotag.py` | Fills missing metadata with Claude Haiku |
| `normalizer.py` | Synonym normalization before embedding |
| `embedder.py` | Vector store, keyword index, weighted fusion, optional source balancing, and `reindex` for switching embedding models. Both indexes are updated by the same two write functions. |
| `textfix.py` | Repairs text saved in the wrong encoding, detects a passage's script, and splits CJK text for the keyword index |
| `contextualizer.py` | Optional contextual retrieval: Haiku-written notes that place each passage in its document, cached |
| `query_rewriter.py` | One Claude Haiku call that returns alternate phrasings and translations of the question |
| `chat.py` | Prompt, context building and the terminal chat |
| `server.py`, `web/` | FastAPI backend that streams answers, and a single-page web UI with a sources rail |
| `watcher.py` | Re-indexes files as they are saved |
| `eval/` | Evaluation harness, the frozen first pipeline it compares against, the retrieval lab, and the published results |
| `samples/library/` | The sample library: project write-ups |
| `tests/` | Offline tests and the coffee fixture library |
