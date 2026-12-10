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

`reindex` copies every passage from the existing index into a new one built with the new model, repairing text on the way, and rebuilds the keyword index beside it. The old index is left in place, so removing the `EMBED_MODEL` line switches back. The model is a 2.3 GB download on first use and reads up to 512 tokens of each passage, where the built-in model reads 256. On my library (148,727 passages) the embedding pass took about four hours on an Apple M4.

Run `reindex` again after later ingests and it brings the new index in step: new passages are embedded, edited ones are embedded again, and removed ones are dropped. If another install does the ingesting (mine has its own importers and runs on a schedule), point `reindex` at a copy of that install's index with `--source-path`, so this one never opens a folder the other is writing to:

```bash
cp -cR ~/other-install/chroma_db ~/source_copy      # APFS clone: instant, no extra space
.venv/bin/python main.py reindex --source globalrecon_articles --source-path ~/source_copy
```

Source balancing from the first version (a cap on how many passages one source type may take, and a score boost for others) is still available through `SOURCE_CAP` and `SOURCE_BOOST`, and is off by default. The evaluation below is why.

## Results

On 55 held-out questions about my own library, the assistant gave an answer containing every required fact 94% of the time (95% interval 87 to 100). The first version of the search, run on the same questions, managed 69%. On the 12 questions the library cannot answer it declined or flagged the gap on 11, and none of the 461 factual claims in its answers lacked a supporting passage.

This is the third evaluation of this project, and the first in which a change I made shows a measured benefit:

1. **First eval.** It reported 13 of 13 on a held-out set against 9 of 13 for vector search alone. When I audited it against Anthropic's guidance on evals, that did not hold up: four questions changing is p = 0.125 on an exact paired test, the grader was substring matching, and the questions were written while reading the source.
2. **Rebuilt eval, suite `library`.** 55 sealed questions, a judge that checks each required fact, a plan written down before the run. The assistant answered 63% fully, and the keyword search I had added showed no detectable benefit over vector search alone. Handed the right passages, the same model answered all 55, so every miss was the search's.
3. **Rebuilt search, suite `library2`.** I diagnosed the misses, rebuilt the search, and tested it on 55 new sealed questions against a frozen copy of the first version. That is the result above.

The method is in [eval/README.md](eval/README.md). Full tables are in [library2/RESULTS.test.md](eval/suites/library2/RESULTS.test.md) and [library/RESULTS.test.md](eval/suites/library/RESULTS.test.md), and the plans fixed before each held-out run are in the `prereg.json` beside them.

### What was wrong with the search

I took all 92 answerable questions from suite `library`, which had already been run and reported, and looked for the evidence passage of each among the top 200 candidates of every retriever. No API calls were needed. Two different problems came out.

**Passages the search could not reach.** For 19 of the 92 questions, every one of them about a news report, the passage holding the answer was written in Russian, Ukrainian or Chinese. The embedding model only understood English, and the keyword index kept only the letters A to Z and digits, so no query in any wording could find those passages. Some were also stored as garbled text, because the source page had been saved in the wrong encoding. A census of the index showed how much of the library this covered: 18% of all passages are in Cyrillic script, 21% of news-report passages are not in Latin script, and 4,114 passages needed their encoding repaired.

**Passages the search found and then dropped.** On the English questions the evidence was usually among the candidates and lost in ranking. The cap of 3 news-report passages pushed answers out of a list of 8, an exact keyword match on a name or a date deserved more weight than it got, and 8 passages was too few for a library where the same event appears in many reports.

Each fix was chosen on those 92 questions by replaying saved candidate lists under different settings, which costs nothing. With the rebuilt search, the passages shown covered every required fact for 91 of the 92. A number from the questions used for tuning proves nothing, which is why a new suite was needed.

### Held-out test of the rebuilt search

Suite `library2` has 67 new questions (55 answerable, 12 unanswerable on purpose), written from documents drawn with a new random seed. Every document that suite `library` had used was excluded, the strata are the same sizes as its test split, and all 67 were sealed before any run. The plan named two comparisons in advance, both between the rebuilt search (`shipped`) and a frozen copy of the first version (`baseline_v1`: the old English-only index, the old query rewriter, 8 passages, the source cap and boost switched on).

| 55 answerable and 12 unanswerable test questions | Rebuilt search | First version | Paired difference |
|---|---|---|---|
| Answer conveys every required fact | 94.4% (87 to 100) | 69.2% (56 to 81) | +27.5 points (+15.7 to +39.2), p < 0.001. 14 questions better, 0 worse. |
| Passages shown contain every required fact | 97.3% (93 to 100) | 70.0% (58 to 82) | +27.3 points (+16.4 to +39.1), p < 0.001. 17 questions better, 0 worse. |
| Declines a question the library can answer | 0% | 10.9% | |
| Unanswerable question declined or gap flagged | 91.7% (75 to 100), 11 of 12 | 100%, 12 of 12 | One question worse. |
| Claims in the answers with no supporting passage | 0 of 461 | not graded | |
| Passages shown to the model | 20 | 7 on average | |
| Cost of one answer | $0.029 | $0.012 | |

The gain sits where the diagnosis said it would. On questions about news reports the passages held every required fact 98% of the time, up from 46%. The other strata were already at or near their ceiling and each has only 4 to 11 questions.

Splitting the questions by the language of the passage that holds the answer, which I did after the run, shows most of it is the foreign-language fix. For 13 of the 55 questions that passage is not in Latin script (12 Cyrillic, 1 Arabic). On those the first version found the facts 3.8% of the time and the rebuilt search 96.2%. On the other 42 it went from 90.5% to 97.6%.

**One result went the wrong way.** The rebuilt search handled 11 of the 12 unanswerable questions correctly and the first version handled all 12. The miss was a question about a real document asking for a detail it does not give, and the assistant answered it. With 12 questions, one question cannot be told apart from noise, but the plan said in advance that a drop here would be reported as a regression, because showing a model 20 passages gives it more chances to answer anyway than showing it 8. It is one to watch.

The three answerable questions the rebuilt search got wrong all ended with the assistant saying its sources did not cover the point. None asserted something false. For one, the search did not find the passage. For the other two the passages were there and the model did not use them.

### What each change contributes

These comparisons were not named in advance and score retrieval only. Each row switches one thing off in the rebuilt search.

| Variant, 55 test questions | Passages contain every required fact | Rebuilt minus variant, points (p) |
|---|---|---|
| **Rebuilt search** | **97.3%** | |
| Vector search only, on the new multilingual index | 90.0% | +7.3 (0.079) |
| 8 passages shown, not 20 | 89.1% | +8.2 (0.062) |
| Keyword search only, on the new all-script index | 87.3% | +10.0 (0.016) |
| No translated queries | 87.3% | +10.0 (0.030) |
| Source balancing switched back on | 86.4% | +10.9 (0.016) |
| First version | 70.0% | +27.3 (< 0.001) |

No single change carries the result. Each one is worth 7 to 11 points, and the rebuilt search was never worse than a variant on more than one question. With 55 questions, differences this size sit at the edge of what the set can resolve, so I read the table as "all of them help" and no more.

I also tried a cross-encoder reranker (bge-reranker-v2-m3) on the 92 tuning questions. It did not raise coverage and lowered it on the foreign-language questions, so it is not in the pipeline. It was not run on the held-out set.

### Limits

The judge passed its self-test on suite `library`, and when it graded a sample twice there it changed 0 of 22 fact verdicts. It has still not been checked against a person's labels; a blind sample of 20 is prepared for that. To stay inside the budget, `library2` ran one answer per question and did not repeat the self-test or the two controls (the same model given the evidence directly, 100% on `library`, and with no library at all, 0%).

One of the rebuilt search's 55 answers came back from the model as a refusal with no text. The harness counts that as not scored and never as wrong, so its 94.4% is 51 of 54. Three of the first version's answers got an "unclear" verdict from the judge and are left out the same way, so its 69.2% is 36 of 52. The paired test uses the 51 questions scored for both.

The questions are model-written, with a median of 29 words and explicit dates and outlets, and on average 41% of a question's content words appear in its source passage. Real questions are shorter and vaguer. Some strata are small (4 or 5 questions), and there are only 12 unanswerable questions. The results describe one frozen copy of one library.

Showing 20 passages makes each answer about two and a half times as expensive as showing 8 ($0.029 against $0.012 with Claude Sonnet 5.5). The median answer took 3.3 seconds.

Both suites together cost $39.79 in API calls.

### The earlier held-out run

Suite `library` measured the first version of the search on 55 different questions: 63.0% of answers conveyed every required fact (51 to 75), and the 8 passages contained every required fact 61.8% of the time. The one comparison named in advance there, the first version against vector search alone, came out at +1.8 points (interval -5.5 to +9.7, p = 0.76). Keyword search alone scored 73.9% and switching source balancing off scored 67.9%, both after the fact. Those two observations are what the rebuild started from, and `library2` is the fresh set that tested them.

## Contextual retrieval (optional)

A passage cut out of a longer document often loses what made it findable: "revenue grew 3% over the previous quarter" doesn't say whose revenue or which quarter. With `CONTEXTUAL_CHUNKS=true`, Claude Haiku reads each whole document during ingest and writes a 50 to 100 token note placing each passage within it, following Anthropic's [Contextual Retrieval](https://www.anthropic.com/engineering/contextual-retrieval) method. The note is embedded and keyword-indexed together with the passage. Claude still answers from the bare passage, and the sources rail shows the passage unchanged. In Anthropic's tests this cut top-20 retrieval failures by 35% with contextual embeddings alone and by 49% with contextual BM25 as well.

The built-in embedding model reads only the first 256 tokens of what it is given (81% of the passages in my library are longer than that), so the note pushes the end of a 300-token passage out of view. Pair it with smaller passages:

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
