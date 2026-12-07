# Results: suite `library2`, test split

Index measured: 148727 passages, id hash `89f256d753bb`. Questions: 55 answerable, 12 unanswerable. Intervals are 95% bootstrap intervals over questions; repeated runs of a question are averaged first.

With 55 answerable questions, a paired difference in a pass rate needs to exceed roughly 13 points to be distinguishable from zero (assuming two variants disagree on a quarter of the questions).

## Pre-registration

Sealed 2026-12-04T14:53:55Z at commit `1c98e43830`, before any run on this split. Test-set fingerprint `bab970663d34` (matches the questions scored here). 2 runs per question. Commands that touched the split since: 6 (listed in `test_runs.jsonl`).

Confirmatory comparisons, fixed in advance:

- H1 answers: On the test split, the rebuilt pipeline (`shipped`: multilingual embeddings, repaired text, all-script keyword index, translated queries, keyword-weighted fusion, 20 passages, no source cap) differs from the pipeline as first shipped (`baseline_v1`) in the share of answerable questions answered with every key fact. Paired sign-flip permutation test over questions, two-sided, alpha 0.05. One answer per question per pipeline. Reported whichever way it comes out.
- H2 retrieval: On the test split, `shipped` differs from `baseline_v1` on `support_full`, two runs per question, each with its own query rewrite. Same test, same alpha. Reported whichever way it comes out.
- E1 answers: Share of answerable test questions `shipped` answers with every key fact, as an estimate with a 95% bootstrap interval.
- E2 unanswerable: Share of in-domain unanswerable test questions where `shipped` flags the gap or declines, as an estimate with a 95% interval, beside the same figure for `baseline_v1`. More passages give a model more chances to answer anyway, so a drop here would be a regression and is reported as one.
- E3 grounding: Share of factual claims in `shipped` answers that a retrieved passage states, as an estimate. Graded for `shipped` only.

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

## Retrieval (2 runs per question, each with its own query rewrite)

| Variant | All key facts in the passages shown | Evidence passage shown | Source file shown | Source file ranked first | Reciprocal rank of first supporting passage |
|---|---|---|---|---|---|
| shipped | 97.3% (93 to 100) | 91.8% (85 to 98) | 95.5% (89 to 100) | 79.1% (68 to 89) | 72.5% (64 to 81) |
| baseline_v1 | 70.0% (58 to 82) | 62.7% (50 to 75) | 70.9% (58 to 84) | 47.3% (35 to 60) | 52.5% (41 to 63) |
| top8 | 89.1% (81 to 96) | 86.4% (77 to 95) | 92.7% (85 to 98) | 79.1% (68 to 89) | 72.2% (63 to 81) |
| vector | 90.0% (82 to 96) | 87.3% (79 to 95) | 94.5% (88 to 99) | 71.8% (61 to 82) | 71.0% (62 to 80) |
| bm25 | 87.3% (79 to 95) | 87.3% (78 to 95) | 89.1% (81 to 96) | 58.2% (45 to 71) | 56.8% (47 to 67) |
| no_translation | 87.3% (78 to 95) | 84.5% (75 to 93) | 88.2% (79 to 95) | 68.2% (56 to 80) | 65.4% (55 to 76) |
| balanced | 86.4% (77 to 95) | 80.9% (71 to 90) | 87.3% (78 to 95) | 74.5% (64 to 85) | 69.7% (60 to 79) |

Passages shown to the model per question: shipped 20.0, baseline_v1 7.0, top8 8.0, vector 20.0, bm25 20.0, no_translation 20.0, balanced 14.6.

Paired differences on `support_full`, in points (same questions; ablations of the shipped pipeline share its query plans, `baseline_v1` uses the old rewriter's queries):

| Comparison | Questions | Difference | 95% interval | p (sign-flip) | Better / worse / same |
|---|---|---|---|---|---|
| shipped minus baseline_v1 | 55 | +27.3 | +16.4 to +39.1 | 0.000 | 17 / 0 / 38 |
| shipped minus top8 | 55 | +8.2 | +1.8 to +15.5 | 0.062 | 5 / 0 / 50 |
| shipped minus vector | 55 | +7.3 | +0.9 to +14.5 | 0.079 | 6 / 1 / 48 |
| shipped minus bm25 | 55 | +10.0 | +3.6 to +18.2 | 0.016 | 7 / 0 / 48 |
| shipped minus no_translation | 55 | +10.0 | +3.6 to +18.2 | 0.030 | 6 / 0 / 49 |
| shipped minus balanced | 55 | +10.9 | +3.6 to +19.1 | 0.016 | 7 / 0 / 48 |

`support_full` by stratum, shipped pipeline and `baseline_v1`:

| Stratum | Questions | shipped | baseline_v1 |
|---|---|---|---|
| brief | 5 | 80.0% (40 to 100) | 80.0% (40 to 100) |
| entity | 4 | 100.0% (100 to 100) | 100.0% (100 to 100) |
| own | 11 | 100.0% (100 to 100) | 95.5% (86 to 100) |
| report | 26 | 98.1% (94 to 100) | 46.2% (27 to 65) |
| think_tank | 4 | 100.0% (100 to 100) | 75.0% (50 to 100) |
| thread | 5 | 100.0% (100 to 100) | 100.0% (100 to 100) |

Rewrite variance: on 1 of 55 questions the shipped pipeline's `support_full` changed between runs, with nothing differing except the sampled query rewrite.

Duplicate passages among those shown to the model: mean 0.32, at least one duplicate in 18.7% of retrievals.

## Answers

| Variant | Runs | Correct (all key facts) | Passes every run | Key facts conveyed | Contradicts a key fact | Declines an answerable question | Unanswerable handled correctly | Not scored |
|---|---|---|---|---|---|---|---|---|
| shipped | 1 | 94.4% (87 to 100) | 94.4% | 95.4% (90 to 100) | 0.0% (0 to 0) | 0.0% (0 to 0) | 91.7% (75 to 100) | 1 clipped or refused, 0 errors |
| baseline_v1 | 1 | 69.2% (56 to 81) | 69.2% | 70.2% (58 to 83) | 0.0% (0 to 0) | 10.9% (4 to 20) | 100.0% (100 to 100) | 0 clipped or refused, 0 errors |

Paired differences on `correct`, in points:

| Comparison | Questions | Difference | 95% interval | p (sign-flip) | Better / worse / same |
|---|---|---|---|---|---|
| shipped minus baseline_v1 | 51 | +27.5 | +15.7 to +39.2 | 0.000 | 14 / 0 / 37 |

Grounding, shipped pipeline: 100.0% (100 to 100) of answers contain no claim that the passages fail to state. Of 461 factual claims checked, 0 had no supporting passage. Where a claim carries a citation, the cited passage states it in 99.5% (99 to 100) of answers' claims.

What happened on each answerable question (shipped pipeline, share of runs):

| Outcome | Share |
|---|---|
| Passages held the facts and the answer conveyed them | 94.4% (51) |
| Answer conveyed the facts although the passages did not hold them all | 0.0% (0) |
| Passages held the facts but the answer missed or contradicted one | 3.7% (2) |
| Passages lacked a fact and the answer said the sources did not cover it | 1.9% (1) |
| Passages lacked a fact and the answer asserted an answer regardless | 0.0% (0) |

Cost and latency, shipped pipeline, answer call only: median 3.3 s (90th percentile 5.2 s), mean $0.0294 per answer.

## Checks on the eval itself

- Question set, model-free checks: `{"duplicate_questions": 0, "lexical_overlap_with_gold_passage": {"new": {"n": 55, "mean": 0.408, "median": 0.438}}, "focus_position_in_document": {"n": 48, "first_third": 14, "middle_third": 19, "last_third": 15}, "audit": {"ok": 64, "review": 3}}`
- API spend recorded for this suite: $13.47 over 4609 calls.
