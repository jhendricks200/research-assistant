# Results: suite `library`, dev split

Index measured: 148727 passages, id hash `89f256d753bb`. Questions: 37 answerable, 7 unanswerable (1 more excluded because a passage was found that answers them). Intervals are 95% bootstrap intervals over questions; repeated runs of a question are averaged first.

With 37 answerable questions, a paired difference in a pass rate needs to exceed roughly 16 points to be distinguishable from zero (assuming two variants disagree on a quarter of the questions).

## Question set

| Stratum | Answerable | Unanswerable |
|---|---|---|
| absent_detail | 0 | 4 |
| brief | 4 | 0 |
| entity | 3 | 0 |
| false_premise | 0 | 4 |
| own | 7 | 0 |
| report | 18 | 0 |
| think_tank | 2 | 0 |
| thread | 3 | 0 |

## Retrieval (1 run per question, each with its own query rewrite)

| Variant | All key facts in the 8 passages | Evidence passage in the 8 | Source file in the 8 | Source file ranked first | Reciprocal rank of first supporting passage |
|---|---|---|---|---|---|
| shipped | 62.2% (46 to 78) | 62.2% (46 to 78) | 64.9% (49 to 78) | 45.9% (30 to 62) | 45.1% (32 to 59) |
| vector | 51.4% (35 to 68) | 40.5% (24 to 57) | 48.6% (32 to 65) | 32.4% (19 to 49) | 40.1% (26 to 55) |
| hybrid | 64.9% (49 to 81) | 64.9% (49 to 81) | 64.9% (49 to 81) | 45.9% (30 to 62) | 45.0% (32 to 59) |
| vector_balance | 54.1% (38 to 70) | 45.9% (30 to 62) | 48.6% (32 to 65) | 35.1% (19 to 51) | 41.4% (28 to 55) |
| bm25 | 62.2% (46 to 78) | 64.9% (49 to 81) | 73.0% (59 to 86) | 51.4% (35 to 68) | 48.0% (35 to 62) |
| shipped_no_rewrite | 70.3% (54 to 84) | 70.3% (54 to 84) | 70.3% (54 to 84) | 43.2% (27 to 59) | 52.1% (39 to 66) |

Paired differences on `support_full`, in points (same questions, same rewrites):

| Comparison | Questions | Difference | 95% interval | p (sign-flip) | Better / worse / same |
|---|---|---|---|---|---|
| shipped minus vector | 37 | +10.8 | -2.7 to +24.3 | 0.295 | 6 / 2 / 29 |
| shipped minus hybrid | 37 | -2.7 | -13.5 to +5.4 | 1.000 | 1 / 2 / 34 |
| shipped minus vector_balance | 37 | +8.1 | -2.7 to +18.9 | 0.368 | 4 / 1 / 32 |
| shipped minus bm25 | 37 | +0.0 | -10.8 to +10.8 | 1.000 | 2 / 2 / 33 |
| shipped minus shipped_no_rewrite | 37 | -8.1 | -18.9 to +0.0 | 0.245 | 0 / 3 / 34 |

`support_full` by stratum, shipped pipeline and vector only:

| Stratum | Questions | shipped | vector |
|---|---|---|---|
| brief | 4 | 50.0% (0 to 100) | 25.0% (0 to 75) |
| entity | 3 | 100.0% (100 to 100) | 66.7% (0 to 100) |
| own | 7 | 85.7% (57 to 100) | 57.1% (14 to 86) |
| report | 18 | 38.9% (17 to 61) | 44.4% (22 to 67) |
| think_tank | 2 | 100.0% (100 to 100) | 50.0% (0 to 100) |
| thread | 3 | 100.0% (100 to 100) | 100.0% (100 to 100) |

Duplicate passages among the 8 shown to the model: mean 0.22, at least one duplicate in 15.6% of retrievals.

## Answers

| Variant | Runs | Correct (all key facts) | Passes every run | Key facts conveyed | Contradicts a key fact | Declines an answerable question | Unanswerable handled correctly | Not scored |
|---|---|---|---|---|---|---|---|---|
| shipped | 1 | 62.2% (46 to 78) | 62.2% | 65.3% (50 to 80) | 0.0% (0 to 0) | 5.4% (0 to 14) | 100.0% (100 to 100) | 0 clipped or refused, 0 errors |
| oracle | 1 | 100.0% (100 to 100) | 100.0% | 100.0% (100 to 100) | 0.0% (0 to 0) | 0.0% (0 to 0) | n/a | 0 clipped or refused, 0 errors |
| closed_book | 1 | 0.0% (0 to 0) | 0.0% | 0.0% (0 to 0) | 2.8% (0 to 8) | 73.0% (57 to 86) | 100.0% (100 to 100) | 0 clipped or refused, 0 errors |

Paired differences on `correct`, in points:

| Comparison | Questions | Difference | 95% interval | p (sign-flip) | Better / worse / same |
|---|---|---|---|---|---|
| shipped minus oracle | 37 | -37.8 | -54.1 to -21.6 | 0.000 | 0 / 14 / 23 |
| shipped minus closed_book | 36 | +61.1 | +44.4 to +77.8 | 0.000 | 22 / 0 / 14 |

Grounding, shipped pipeline: 100.0% (100 to 100) of answers contain no claim that the passages fail to state. Of 264 factual claims checked, 0 had no supporting passage. Where a claim carries a citation, the cited passage states it in 100.0% (100 to 100) of answers' claims.

What happened on each answerable question (shipped pipeline, share of runs):

| Outcome | Share |
|---|---|
| Passages held the facts and the answer conveyed them | 62.2% (23) |
| Answer conveyed the facts although the passages did not hold them all | 0.0% (0) |
| Passages held the facts but the answer missed or contradicted one | 0.0% (0) |
| Passages lacked a fact and the answer said the sources did not cover it | 32.4% (12) |
| Passages lacked a fact and the answer asserted an answer regardless | 5.4% (2) |

Cost and latency, shipped pipeline, answer call only: median 3.2 s (90th percentile 4.8 s), mean $0.0118 per answer.

## Checks on the eval itself

- Closed book (no retrieval, same model): 0.0% (0 to 0) of answerable questions answered correctly from memory alone. The gap to the shipped pipeline is what the library contributes.
- Question set, model-free checks: `{"duplicate_questions": 0, "lexical_overlap_with_gold_passage": {"new": {"n": 92, "mean": 0.392, "median": 0.391}}, "focus_position_in_document": {"n": 82, "first_third": 30, "middle_third": 23, "last_third": 29}, "audit": {"ok": 97, "review": 15}}`
- Judge self-test (reference answers must pass; empty, "I don't know" and wrong-question answers must fail): `{"facts": {"oracle": "6/6", "empty": "6/6", "dont_know": "6/6", "wrong_question": "6/6"}, "abstain": {"oracle": "6/6", "dont_know": "6/6"}, "judge_model": "claude-opus-5-5"}`
- Relevance judge against the stronger model: `{"decisions": 157, "agreement": 0.9490445859872612, "kappa": 0.894648548901191, "table": {"cheap=True,strong=True": 60, "cheap=True,strong=False": 7, "cheap=False,strong=False": 89, "cheap=False,strong=True": 1}, "cheap_model": "claude-haiku-5-5", "strong_model": "claude-opus-5-5"}`
- Judge graded twice (shipped_dev): `{"abstain": {"regraded": 12, "verdict_changed": 0}, "facts": {"regraded": 8, "verdict_changed": 0}}`
- Judge graded twice (shipped_test): `{"facts": {"regraded": 14, "verdict_changed": 0}, "abstain": {"regraded": 16, "verdict_changed": 2}}`
- API spend recorded for this suite: $25.92 over 5202 calls.
