"""Fixed-bucket latency histogram.

A window can receive lines across many batches, and a p95 cannot be merged from partial p95s.
A histogram can be merged exactly and stays bounded (one small JSON list per window).
p95 is reported as the upper bound of the bucket that holds the 95th percentile.
"""

from bisect import bisect_left
from collections.abc import Iterable

# Upper bounds in ms. The final bucket catches everything above the last bound.
BUCKETS_MS: tuple[float, ...] = (
    5, 10, 25, 50, 75, 100, 150, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000, 10000,
)  # fmt: skip
OVERFLOW_MS = 30000.0


def empty_hist() -> list[int]:
    return [0] * (len(BUCKETS_MS) + 1)


def add_to_hist(hist: list[int], latencies: Iterable[float]) -> list[int]:
    out = list(hist) if hist else empty_hist()
    for value in latencies:
        out[bisect_left(BUCKETS_MS, value)] += 1
    return out


def percentile_from_hist(hist: list[int] | None, q: float = 0.95) -> float | None:
    if not hist:
        return None
    total = sum(hist)
    if total == 0:
        return None
    rank = q * total
    running = 0
    for idx, count in enumerate(hist):
        running += count
        if running >= rank:
            return float(BUCKETS_MS[idx]) if idx < len(BUCKETS_MS) else OVERFLOW_MS
    return OVERFLOW_MS
