"""Quantiles, frame metrics and paired bootstrap intervals. Standard library only.

Quantile convention: Hyndman and Fan type 7 (linear interpolation between order statistics,
position (n - 1) q). It is what numpy and `statistics.quantiles(method="inclusive")` do.

A tail quantile is refused unless about ten observations lie beyond it: p95 needs 200, p99
needs 1000, p99.9 needs 10000. Fewer give a number that is really the maximum.
"""

from __future__ import annotations

import functools
import math
import random
import statistics
from collections import deque

QUANTILE_CONVENTION = "Hyndman-Fan type 7"
TAIL_OBSERVATIONS = 10
QUANTILES = {"p50": 0.50, "p95": 0.95, "p99": 0.99, "p999": 0.999}

# A stutter: a frame over twice the median of the frames before it, and at least 4 ms longer.
# Neighbouring long frames are one stutter.
STUTTER_RATIO = 2.0
STUTTER_EXCESS_MS = 4.0
STUTTER_WINDOW = 60
STUTTER_MIN_HISTORY = 10
STUTTER_RULE = (f"over {STUTTER_RATIO:g}x the median of the previous {STUTTER_WINDOW} frames and at least "
                f"{STUTTER_EXCESS_MS:g} ms longer; neighbouring long frames count once")


class TooFew(ValueError):
    """Not enough observations for the summary that was asked for."""


def quantile(values, q: float) -> float:
    xs = sorted(values)
    if not xs:
        raise TooFew("no observations")
    pos = (len(xs) - 1) * q
    low = math.floor(pos)
    high = min(low + 1, len(xs) - 1)
    return xs[low] + (xs[high] - xs[low]) * (pos - low)


def needed(q: float) -> int:
    return 1 if q < 0.9 else math.ceil(round(TAIL_OBSERVATIONS / (1 - q), 6))


def _need(values, count: int, what: str) -> None:
    if len(values) < count:
        raise TooFew(f"{what} needs {count} observations, this run has {len(values)}")


def slowest_mean(values, share: float = 0.01) -> float:
    """Mean of the slowest 1% of frames, rounded up to a whole frame."""
    _need(values, needed(1 - share), "slowest-1% mean")
    k = math.ceil(round(len(values) * share, 9))
    return statistics.fmean(sorted(values)[-k:])


def stutters(frame_ms) -> int:
    window: deque = deque(maxlen=STUTTER_WINDOW)
    count, inside = 0, False
    for ms in frame_ms:
        slow = False
        if len(window) >= STUTTER_MIN_HISTORY:
            usual = statistics.median(window)
            slow = ms > STUTTER_RATIO * usual and ms - usual >= STUTTER_EXCESS_MS
        count += slow and not inside
        inside = slow
        window.append(ms)
    return count


def fps(frame_ms) -> float:
    """Frames per elapsed second. Not the mean of per-frame rates, which overstates it."""
    total = math.fsum(frame_ms)
    if not total:
        raise TooFew("no elapsed time")
    return 1000 * len(frame_ms) / total


def stutters_per_minute(frame_ms) -> float:
    total = math.fsum(frame_ms)
    if not total:
        raise TooFew("no elapsed time")
    return stutters(frame_ms) * 60000 / total


FRAME_REDUCERS = {"fps": (fps, "fps", "higher"), "stutters_per_min": (stutters_per_minute, "per min", "lower")}
REDUCERS = (*QUANTILES, "mean", "max", "sum", "slowest1_mean", *FRAME_REDUCERS)


def reduce_run(values, reducer: str) -> float:
    if not values:
        raise TooFew("no observations")
    if reducer in QUANTILES:
        _need(values, needed(QUANTILES[reducer]), reducer)
        return quantile(values, QUANTILES[reducer])
    if reducer == "mean":
        return statistics.fmean(values)
    if reducer == "max":
        return max(values)
    if reducer == "sum":
        return math.fsum(values)
    if reducer == "slowest1_mean":
        return slowest_mean(values)
    return FRAME_REDUCERS[reducer][0](values)


def frame_summary(frame_ms) -> dict:
    """Everything reported for a frame-time trace. A summary the trace is too short for is null."""
    def maybe(f, *args):
        try:
            return f(*args)
        except TooFew:
            return None

    worst = maybe(slowest_mean, frame_ms)
    return {
        "frames": len(frame_ms),
        "elapsed_s": math.fsum(frame_ms) / 1000,
        "fps": maybe(fps, frame_ms),
        **{f"{name}_ms": maybe(reduce_run, frame_ms, name) for name in QUANTILES},
        "slowest1_mean_ms": worst,
        "slowest1_fps": 1000 / worst if worst else None,
        "stutters": stutters(frame_ms),
        "stutters_per_min": maybe(stutters_per_minute, frame_ms),
        "max_ms": max(frame_ms, default=None),
        "stutter_rule": STUTTER_RULE,
        "quantiles": QUANTILE_CONVENTION,
    }


@functools.cache
def t_quantile(p: float, df: int) -> float:
    """Student's t quantile for p > 0.5, by bisection on a Simpson integral of the density."""
    scale = math.exp(math.lgamma((df + 1) / 2) - math.lgamma(df / 2)) / math.sqrt(df * math.pi)

    def upper_half(x: float) -> float:
        n = 2000
        h = x / n
        total = 1 + (1 + x * x / df) ** (-(df + 1) / 2)
        for i in range(1, n):
            total += (4 if i % 2 else 2) * (1 + (i * h) ** 2 / df) ** (-(df + 1) / 2)
        return scale * total * h / 3

    low, high = 0.0, 100.0
    for _ in range(50):
        mid = (low + high) / 2
        low, high = (mid, high) if upper_half(mid) < p - 0.5 else (low, mid)
    return (low + high) / 2


def bootstrap_means(pairs, seed: int, resamples: int) -> list[float]:
    """Sorted means of whole pairs drawn with replacement."""
    rng = random.Random(seed)
    n = len(pairs)
    return sorted(math.fsum(rng.choices(pairs, k=n)) / n for _ in range(resamples))


def expanded_tail(alpha: float, n: int) -> float:
    """The percentile to read so that a bootstrap of n pairs is not too narrow.

    A plain percentile interval from 5 or 6 pairs covers about 85%, not 95%. Reading it at
    normal_cdf(-sqrt(n / (n - 1)) * t) restores the width a t interval would have
    (Hesterberg 2015, "What teachers should know about the bootstrap", section 5.3).
    """
    return statistics.NormalDist().cdf(-math.sqrt(n / (n - 1)) * t_quantile(1 - alpha, n - 1))


def interval(pairs, seed: int, resamples: int, level: float = 0.95) -> tuple[float, float]:
    means = bootstrap_means(pairs, seed, resamples)
    tail = expanded_tail((1 - level) / 2, len(pairs))
    return quantile(means, tail), quantile(means, 1 - tail)


def one_sided_bounds(pairs, seed: int, resamples: int, level: float = 0.95) -> tuple[float, float]:
    """The lower and the upper one-sided bound, each at `level` on its own."""
    means = bootstrap_means(pairs, seed, resamples)
    tail = expanded_tail(1 - level, len(pairs))
    return quantile(means, tail), quantile(means, 1 - tail)
