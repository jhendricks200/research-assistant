# Results: suite `library`, test split

Index measured: 148727 passages, id hash `89f256d753bb`. Questions: 55 answerable, 12 unanswerable (0 more excluded because a passage was found that answers them). Intervals are 95% bootstrap intervals over questions; repeated runs of a question are averaged first.

With 55 answerable questions, a paired difference in a pass rate needs to exceed roughly 13 points to be distinguishable from zero (assuming two variants disagree on a quarter of the questions).

## Pre-registration

Sealed 2026-12-04T03:21:29Z at commit `fb2feada39`, before any run on this split. Test-set fingerprint `9c38695eced6` (matches the questions scored here). 3 runs per question. Commands that touched the split since: 8 (listed in `test_runs.jsonl`).

Confirmatory comparisons, fixed in advance:

- H1 retrieval: On the test split, the shipped pipeline (vector + keyword + source balancing) differs from vector-only search on `support_full`. Paired sign-flip permutation test over questions, two-sided, alpha 0.05. Reported whichever way it comes out.
- E1 answers: Share of answerable test questions the shipped pipeline answers with every key fact, as an estimate with a 95% bootstrap interval. No comparison is claimed.
- E2 unanswerable: Share of in-domain unanswerable test questions where the shipped pipeline flags the gap or declines, as an estimate with a 95% interval. No comparison is claimed.

Every other number on this page is exploratory.

## Question set

| Stratum | Answerable | Unanswerable |
|---|---|---|
| absent_detail | 0 | 6 |
| brief | 5 | 0 |
| entity | 4 | 0 |
| false_premise | 0 | 6 |
| own | 11 | 0 |
| report | 26 | 0 |
| think_tank | 4 | 0 |
| thread | 5 | 0 |

## Retrieval (3 runs per question, each with its own query rewrite)

| Variant | All key facts in the 8 passages | Evidence passage in the 8 | Source file in the 8 | Source file ranked first | Reciprocal rank of first supporting passage |
|---|---|---|---|---|---|
| shipped | 61.8% (50 to 74) | 66.1% (54 to 78) | 75.2% (64 to 85) | 54.5% (42 to 67) | 62.8% (51 to 74) |
| vector | 60.0% (47 to 73) | 53.3% (41 to 67) | 62.4% (50 to 75) | 43.0% (30 to 56) | 47.9% (36 to 59) |
| hybrid | 67.9% (56 to 80) | 69.7% (58 to 81) | 77.0% (66 to 87) | 53.3% (41 to 65) | 60.8% (49 to 72) |
| vector_balance | 52.7% (40 to 65) | 51.5% (39 to 64) | 62.4% (50 to 75) | 47.9% (35 to 61) | 51.0% (39 to 63) |
| bm25 | 73.9% (62 to 85) | 73.9% (62 to 85) | 78.2% (67 to 89) | 57.6% (45 to 70) | 57.8% (47 to 68) |
| shipped_no_rewrite | 69.1% (56 to 82) | 70.9% (58 to 82) | 76.4% (65 to 87) | 54.5% (42 to 67) | 63.3% (52 to 75) |

Paired differences on `support_full`, in points (same questions, same rewrites):

| Comparison | Questions | Difference | 95% interval | p (sign-flip) | Better / worse / same |
|---|---|---|---|---|---|
| shipped minus vector | 55 | +1.8 | -5.5 to +9.7 | 0.762 | 6 / 5 / 44 |
| shipped minus hybrid | 55 | -6.1 | -12.1 to -1.2 | 0.062 | 0 / 5 / 50 |
| shipped minus vector_balance | 55 | +9.1 | +3.6 to +15.8 | 0.010 | 8 / 0 / 47 |
| shipped minus bm25 | 55 | -12.1 | -20.6 to -4.8 | 0.007 | 2 / 11 / 42 |
| shipped minus shipped_no_rewrite | 55 | -7.3 | -15.8 to +0.6 | 0.121 | 2 / 8 / 45 |

`support_full` by stratum, shipped pipeline and vector only:

| Stratum | Questions | shipped | vector |
|---|---|---|---|
| brief | 5 | 66.7% (40 to 93) | 40.0% (0 to 80) |
| entity | 4 | 100.0% (100 to 100) | 75.0% (25 to 100) |
| own | 11 | 100.0% (100 to 100) | 87.9% (70 to 100) |
| report | 26 | 41.0% (23 to 59) | 51.3% (32 to 69) |
| think_tank | 4 | 0.0% (0 to 0) | 0.0% (0 to 0) |
| thread | 5 | 100.0% (100 to 100) | 100.0% (100 to 100) |

Rewrite variance: on 6 of 55 questions the shipped pipeline's `support_full` changed between runs, with nothing differing except the sampled query rewrite.

Duplicate passages among the 8 shown to the model: mean 0.24, at least one duplicate in 17.4% of retrievals.

## Answers

| Variant | Runs | Correct (all key facts) | Passes every run | Key facts conveyed | Contradicts a key fact | Declines an answerable question | Unanswerable handled correctly | Not scored |
|---|---|---|---|---|---|---|---|---|
| shipped | 3 | 63.0% (51 to 75) | 58.2% | 67.9% (57 to 79) | 1.8% (0 to 5) | 7.3% (2 to 14) | 91.7% (78 to 100) | 0 clipped or refused, 0 errors |
| oracle | 1 | 100.0% (100 to 100) | 100.0% | 100.0% (100 to 100) | 0.0% (0 to 0) | 0.0% (0 to 0) | n/a | 0 clipped or refused, 0 errors |
| closed_book | 1 | 0.0% (0 to 0) | 0.0% | 1.5% (0 to 4) | 1.8% (0 to 5) | 74.5% (64 to 85) | 100.0% (100 to 100) | 0 clipped or refused, 0 errors |

Paired differences on `correct`, in points:

| Comparison | Questions | Difference | 95% interval | p (sign-flip) | Better / worse / same |
|---|---|---|---|---|---|
| shipped minus oracle | 55 | -37.0 | -49.1 to -24.8 | 0.000 | 0 / 23 / 32 |
| shipped minus closed_book | 55 | +63.0 | +50.9 to +75.2 | 0.000 | 38 / 0 / 17 |

Grounding, shipped pipeline: 96.5% (93 to 99) of answers contain no claim that the passages fail to state. Of 1151 factual claims checked, 7 had no supporting passage. Where a claim carries a citation, the cited passage states it in 99.7% (99 to 100) of answers' claims.

What happened on each answerable question (shipped pipeline, share of runs):

| Outcome | Share |
|---|---|
| Passages held the facts and the answer conveyed them | 60.6% (100) |
| Answer conveyed the facts although the passages did not hold them all | 2.4% (4) |
| Passages held the facts but the answer missed or contradicted one | 1.2% (2) |
| Passages lacked a fact and the answer said the sources did not cover it | 27.3% (45) |
| Passages lacked a fact and the answer asserted an answer regardless | 8.5% (14) |

Cost and latency, shipped pipeline, answer call only: median 3.2 s (90th percentile 4.3 s), mean $0.0114 per answer.

## Checks on the eval itself

- Closed book (no retrieval, same model): 0.0% (0 to 0) of answerable questions answered correctly from memory alone. The gap to the shipped pipeline is what the library contributes.
- Question set, model-free checks: `{"duplicate_questions": 0, "lexical_overlap_with_gold_passage": {"new": {"n": 92, "mean": 0.392, "median": 0.391}}, "focus_position_in_document": {"n": 82, "first_third": 30, "middle_third": 23, "last_third": 29}, "audit": {"ok": 97, "review": 15}}`
- Judge self-test (reference answers must pass; empty, "I don't know" and wrong-question answers must fail): `{"facts": {"oracle": "6/6", "empty": "6/6", "dont_know": "6/6", "wrong_question": "6/6"}, "abstain": {"oracle": "6/6", "dont_know": "6/6"}, "judge_model": "claude-opus-5-5"}`
- Relevance judge against the stronger model: `{"decisions": 157, "agreement": 0.9490445859872612, "kappa": 0.894648548901191, "table": {"cheap=True,strong=True": 60, "cheap=True,strong=False": 7, "cheap=False,strong=False": 89, "cheap=False,strong=True": 1}, "cheap_model": "claude-haiku-5-5", "strong_model": "claude-opus-5-5"}`
- Judge graded twice (shipped_dev): `{"abstain": {"regraded": 12, "verdict_changed": 0}, "facts": {"regraded": 8, "verdict_changed": 0}}`
- Judge graded twice (shipped_test): `{"facts": {"regraded": 14, "verdict_changed": 0}, "abstain": {"regraded": 16, "verdict_changed": 2}}`
- API spend recorded for this suite: $25.92 over 5202 calls.
