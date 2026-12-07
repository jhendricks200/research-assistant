"""
Statistics for the evaluation report. Pure functions, no API calls.

The unit of analysis is the question. Repeated runs of one question are averaged
into a per-question score first, and every interval and test resamples questions,
so repeats never inflate the sample size (they are not independent draws). Variants
are compared on the same questions, so differences are tested as paired differences,
which is far more sensitive than comparing two separate intervals.
"""
from __future__ import annotations

import math
import random
from statistics import mean

Z95 = 1.959963984540054


def wilson(k: float, n: int, z: float = Z95) -> tuple[float, float]:
    """Wilson score interval for a proportion. Behaves at 0 and 1, unlike the normal interval."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def bootstrap_ci(values: list[float], n_boot: int = 10000, seed: int = 0, alpha: float = 0.05) -> tuple[float, float]:
    """Percentile bootstrap interval for the mean of per-question scores."""
    if not values:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(n_boot))
    return (means[int(n_boot * alpha / 2)], means[min(n_boot - 1, int(n_boot * (1 - alpha / 2)))])


def paired_diff(a: list[float], b: list[float], n_boot: int = 10000, seed: int = 0) -> dict:
    """
    Paired comparison of two variants on the same questions (a minus b).

    Returns the mean difference, a bootstrap 95% interval, and a two-sided p-value
    from a sign-flip permutation test, which assumes only that under the null the
    two variants are exchangeable within a question.
    """
    assert len(a) == len(b), "paired comparison needs the same questions in the same order"
    d = [x - y for x, y in zip(a, b)]
    n = len(d)
    if n == 0:
        return {"n": 0, "diff": float("nan"), "ci": (float("nan"), float("nan")), "p": float("nan")}
    obs = sum(d) / n
    rng = random.Random(seed)
    boots = sorted(sum(rng.choices(d, k=n)) / n for _ in range(n_boot))
    ci = (boots[int(n_boot * 0.025)], boots[min(n_boot - 1, int(n_boot * 0.975))])
    nonzero = [x for x in d if x != 0]
    if not nonzero:
        p = 1.0
    else:
        target = abs(sum(nonzero))
        hits = 0
        for _ in range(n_boot):
            s = sum(x if rng.random() < 0.5 else -x for x in nonzero)
            if abs(s) >= target - 1e-12:
                hits += 1
        p = (hits + 1) / (n_boot + 1)
    return {"n": n, "diff": obs, "ci": ci, "p": p,
            "better": sum(x > 0 for x in d), "worse": sum(x < 0 for x in d), "same": sum(x == 0 for x in d)}


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value from the discordant pairs (b: only A passed, c: only B passed)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def pass_all_k(per_question_reps: list[list[float]]) -> float:
    """pass^k: share of questions that pass on every one of their k runs."""
    if not per_question_reps:
        return float("nan")
    return mean(1.0 if reps and all(r >= 1.0 for r in reps) else 0.0 for reps in per_question_reps)


def noise_floor(n: int, discordant_rate: float = 0.25) -> float:
    """
    Smallest paired difference in a pass rate that this many questions can separate
    from zero at 95% confidence, given the share of questions on which two variants
    disagree. With every question discordant this is the familiar 1.96/sqrt(n).
    """
    if n == 0:
        return float("nan")
    return Z95 * math.sqrt(discordant_rate / n)


def cohen_kappa(pairs: list[tuple]) -> float:
    """Agreement between two raters beyond chance, for categorical labels."""
    n = len(pairs)
    if n == 0:
        return float("nan")
    labels = sorted({x for p in pairs for x in p}, key=str)
    po = sum(a == b for a, b in pairs) / n
    pe = sum((sum(a == l for a, _ in pairs) / n) * (sum(b == l for _, b in pairs) / n) for l in labels)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def fmt_pct(x: float) -> str:
    return "n/a" if x != x else f"{100 * x:.1f}%"


def fmt_ci(ci: tuple[float, float]) -> str:
    return "n/a" if ci[0] != ci[0] else f"{100 * ci[0]:.0f} to {100 * ci[1]:.0f}"
