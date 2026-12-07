# How the evaluation works

This folder measures two things about the Research Assistant: whether retrieval puts the passages that hold the answer in front of the model, and whether the answer the model then writes is correct, grounded in those passages, and honest when the library has nothing.

The design follows Anthropic's published guidance on evals: ["Demystifying evals for AI agents"](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents), ["Automating eval design and hillclimbing with Claude"](https://claude.dev/blog/automating-eval-design-and-hillclimbing/), and the `build-eval` checklist that ships with Claude Code. Where this harness makes a choice, the reason is written next to it below.

## Why the first eval was replaced

The original harness (`eval/run_eval.py`, since removed) reported that keyword search plus source balancing lifted a held-out set from 9 of 13 to 13 of 13. Audited against the guidance, that result does not support a claim:

| Problem | Why it matters | What replaces it |
|---|---|---|
| 13 held-out questions | Four questions changed. An exact paired test on four discordant pairs gives p = 0.125. A 95% interval on 13 of 13 runs from 77% to 100%. | A stratified set large enough that a difference of about 12 points is detectable, with the interval printed beside every number. |
| Substring grading | An answer passed if it contained "300" or "93" anywhere. | A judge that checks each required fact separately and may answer "unclear". |
| Questions written while reading the source | The question reuses the source's words, which favors keyword search, the feature being tested. | Questions generated under an instruction to use the user's vocabulary, with word overlap against the source measured and reported. |
| "Right file retrieved" as the retrieval score | In a library of news, the same fact appears in many files. Retrieving a different file that states it was scored as a miss. | Every retrieved passage is judged against the question's key facts. |
| Unanswerable questions about pizza and faucets | They test nothing the app could plausibly get wrong. | In-domain unanswerable questions: a real document with a detail it does not give, or a real event with an invented name. |
| Held-out set reused | It was looked at again when the reranker and embedder were tried, so it stopped being held out. | A sealed test split with a logged count of every command that touched it. The harness can import the old questions as development cases (`legacy`); in the published run they were left out to stay inside the budget. |
| One run per question | The query rewrite and the answer are both sampled, so one run hides run-to-run variance. | Repeated runs, each with its own rewrite, and a pass-every-run figure. |

## What a case is

One line of `suites/<name>/cases.jsonl`. An answerable case carries the question, a reference answer, one to three key facts a correct answer must convey, verbatim evidence quotes, and the ids of the passages those quotes were found in. An unanswerable case carries the question and a statement of what the library is believed not to contain. The schema is documented at the top of `harness/suite.py`.

## How the question set is built

1. **Sample documents, then write questions.** `sample` draws documents at random within each stratum of the library from a fixed seed, and picks one passage in each at random as the focus. Sampling the document first means the questions cover the library as it is, and not the parts someone found interesting. One case per document.
2. **Generate.** A model reads the document as the passages the app actually stores and writes one question answerable from the focus passage. It may decline a document that cannot support a good question, in which case the next sampled document is used.
3. **Verify the answer key by string match.** Every evidence quote must appear verbatim in a passage of the document, or the case is rejected. For invented-name questions, the invented name must have zero exact-phrase hits in the keyword index.
4. **Audit.** A separate call per case, shown only that case and its evidence, flags ambiguity, a wrong answer key, a key fact that claims more than the evidence, a question that leaks its answer, and unnatural phrasing. Cases judged broken are dropped. `repair` then sends every flagged answerable case to a separate call that fixes only what was flagged, most often a key fact that demanded more than the question asked. The revision must pass the same verbatim evidence check and is audited again; a case still doubtful after that is kept and tagged, and the report counts them. Repair happens before any answer is generated and never looks at a score.
5. **Split.** A seeded random draw within each stratum assigns cases to `dev` or `test`. The split never looks at any system's score. Imported legacy questions always go to `dev`.
6. **Check the set without a model.** `stats` reports duplicates, how many of each question's content words appear in its source passage, and where in the document the evidence sits.

## How retrieval is scored

Each question is run several times, and each run gets its own query rewrite from the app's rewriter. Rewrites are cached and shared by every variant, so variants are compared on identical queries. Retrieval goes through `chat.retrieve`, the same function the app calls; a variant is only the keyword arguments that turn a feature off. The one exception is `baseline_v1`, described below.

| Metric | Meaning |
|---|---|
| `support_full` | The passages shown to the model together state every key fact, whatever files they come from. This is the primary retrieval metric. |
| `hit_passage` | The exact passage the question was written from is among those shown. |
| `hit_source` | The file the question was written from is among those shown. This is the old metric, kept for comparison. |

`support_full` needs a relevance judgment for each (question, passage) pair. Every passage that any variant put in front of the model is judged, in its own call, against the numbered key facts. Judging everything that is scored leaves no unjudged passages that could tilt a comparison. The bulk judging uses a small model; `qrels-validate` re-judges a sample with a stronger model and reports agreement and Cohen's kappa.

For unanswerable cases, `pool` retrieves 20 passages from each of four retrievers and every one is judged for whether it answers the question after all. A passage the small model flags is re-read by the strong model, and a confirmed hit removes the case from scoring and is reported.

## Comparing against the first version

After suite `library` showed that the search was the weak part, the search was rebuilt: a multilingual embedding model, repaired text, a keyword index for every script, translated queries, weighted fusion, 20 passages. To measure that change, the pipeline as it was first shipped is frozen in `harness/baseline_v1.py`: the old rewriter prompt, the old English-only index and ASCII keyword index, 8 passages, and the source cap and boost. It reads the old index, which `main.py reindex` leaves in place beside the new one, so both pipelines run against the same library on the same day. The answer step is shared; only what reaches it differs.

Variants of the rebuilt search switch one thing off each: `top8` (8 passages), `vector` (no keyword search), `bm25` (no vector search), `no_translation`, `equal_weight` (keyword lists weighted like vector lists), `shipped_no_rewrite`, and `balanced` (source cap and boost back on).

## The retrieval lab

`harness/lab.py` and `harness/lab_ml.py` are for finding out why retrieval misses, without paying for it. `deep` saves the top 200 candidates of each retriever for every query. `diagnose` then reports, for each question, whether its evidence passage was among the candidates at all and at what rank, which separates passages the search cannot reach from passages it reaches and ranks too low. `sim` replays the fusion step over the saved lists under different settings (weights, list depth, caps, number of passages), so a setting can be scored on every question in seconds. `lab_ml` does the same for a candidate embedding model before the app is switched to it, and its `census` command counts passages by script and by encoding damage.

The lab scores with `cover`: the gold passages are among those shown, or passages already judged in `qrels` cover every key fact. Passages the lab surfaces for the first time have no judgment, so `cover` is a lower bound.

Anything chosen in the lab was chosen on questions it had seen. The rule this folder follows is that those questions are then spent: suite `library2` draws new documents with a new seed, excludes every document `library` used (`exclude_suites` in `suite.json`), and seals all of its questions before the first run.

## How answers are scored

The answer comes from `chat.build_user_message` and `chat.generate`, which the app itself calls, so the model, system prompt, effort setting and excerpt format are the shipped ones. A test asserts the request is identical to the one `chat.ask` sends.

Three judges grade each answer. Each is a separate call that sees only what it needs, so one dimension cannot color another:

| Judge | Sees | Returns |
|---|---|---|
| facts | question, reference answer, key facts, answer | present, absent, contradicted or unclear for each key fact |
| abstain | question, answer | answered, gap flagged, declined or unclear |
| grounded | the passages as the model saw them, answer | each factual claim, and whether a cited passage, another passage, or no passage states it |

The judge is a different model from the one that writes answers. "Unclear" verdicts are counted and left out of the rates. An answer cut off by the token limit or refused is counted and shown, never graded as wrong. A failed API call goes to `errors.jsonl` and is retried on the next run; it is never a score.

Two controls bracket the result (run on suite `library`; `library2` did not repeat them, to stay inside its budget). `closed_book` asks the same model the question with no passages, which shows how much it could answer from memory. `oracle` hands it the evidence passages directly, which shows the ceiling if retrieval were perfect.

## Checks on the graders

- `selftest`: reference answers must pass; an empty answer, "I don't have anything on that", and a correct answer to a different question must all fail. If any probe lands on the wrong side, grading stops.
- `consistency`: a sample of answers is graded a second time and changed verdicts are counted.
- `calib-export` and `calib-score`: a person labels a sample of answers without seeing the judge's verdicts, balanced between answers the judge passed and failed. The bar is agreement on at least 90% of fact decisions, set before labelling. In the published runs this step is still pending, and the results say so.

## The held-out split

`seal` writes `prereg.json` before anything runs on the test split: a hash of the test questions, the index fingerprint, the models, the number of runs, and the comparisons that will be read as confirmatory. After that, any command on the test split checks the hash and appends to `test_runs.jsonl`. `finalize` refuses to run again. The report prints the seal, whether the hash still matches, and how many commands have touched the split.

## Statistics

Every rate is printed with a 95% bootstrap interval that resamples questions; repeated runs of a question are averaged first, because runs of the same question are not independent. Comparisons between variants are paired on questions, with a sign-flip permutation test. The report states the smallest difference the question count can resolve, so a reader can tell a real zero from an underpowered one.

## Cost control

Every API call goes through one client that records tokens, cost, latency and the model that actually served the request. Paid commands refuse to start without `--budget`, and the client stops before any call that would begin past the cap. A response served by a different model than the one requested is an error.

## Running it

```bash
python -m eval.harness sample snapshot
python -m eval.harness sample sample
python -m eval.harness sample generate --budget 5
python -m eval.harness sample audit --budget 5
python -m eval.harness sample finalize
python -m eval.harness sample retrieve shipped vector --budget 5
python -m eval.harness sample pool --budget 5
python -m eval.harness sample qrels --budget 5
python -m eval.harness sample answer shipped oracle closed_book --budget 5
python -m eval.harness sample judge shipped oracle closed_book --budget 5
python -m eval.harness sample selftest --budget 5
python -m eval.harness sample report
```

`python -m eval.harness --help` lists every command. `python -m pytest tests/test_eval_harness.py` runs the whole pipeline offline against a fake model.

## Known limits

The questions are written by a model, then filtered, audited and repaired by separate model calls; no person has reviewed them yet. They are not a log of real questions, because the app keeps none. Strata are sampled in fixed numbers, so the headline rate is an average over this question set and not an estimate weighted by how often each kind of document is asked about. The relevance judgments come from a small model whose agreement with a stronger one is measured and reported. Results apply to one frozen snapshot of one library.
