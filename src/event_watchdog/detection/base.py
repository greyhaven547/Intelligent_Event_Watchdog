"""Detector interface, shared context and the per-service baseline."""

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from event_watchdog.models import WindowStat

# Floor for the expected error ratio when computing sampling noise: a service whose baseline is
# exactly 0 errors should still tolerate one stray error in a small window.
MIN_BASELINE_P = 0.005
MAD_TO_SIGMA = 1.4826  # makes MAD comparable to a standard deviation for normal data


@dataclass(frozen=True, slots=True)
class WindowSnap:
    """Lightweight, session-free copy of a scored window, kept in the engine's history cache."""

    service: str
    window_start: datetime
    window_seconds: int
    total: int
    errors: int
    p95_latency_ms: float | None
    novel_errors: int
    flagged: bool

    @property
    def error_ratio(self) -> float:
        return self.errors / self.total if self.total else 0.0

    @classmethod
    def of(cls, w: "WindowStat | WindowSnap") -> "WindowSnap":
        return cls(w.service, w.window_start, w.window_seconds, w.total, w.errors,
                   w.p95_latency_ms, w.novel_errors, bool(w.flagged))  # fmt: skip


@dataclass(frozen=True, slots=True)
class Baseline:
    center: float  # pooled error ratio of clean history (sum errors / sum requests)
    sigma: float  # robust spread, never below binomial sampling noise for this window's volume
    n: int  # clean windows used


def compute_baseline(clean: Sequence[WindowSnap], current_total: int) -> Baseline:
    """Pooled rate, not the median of per-window ratios: for sparse errors (0-1 per window)
    the median is 0 and badly underestimates normal, which made 1-error windows look like spikes.
    """
    total = sum(w.total for w in clean)
    center = sum(w.errors for w in clean) / total if total else 0.0
    ratios = [w.error_ratio for w in clean]
    med = statistics.median(ratios)
    mad = statistics.median(abs(r - med) for r in ratios)
    p = max(center, MIN_BASELINE_P)
    binomial = math.sqrt(p * (1 - p) / max(current_total, 1))
    return Baseline(center, max(MAD_TO_SIGMA * mad, binomial, 1e-4), len(clean))


@dataclass(slots=True)
class DetectionContext:
    current: WindowStat
    clean_history: list[WindowSnap]  # newest first, unflagged only (training/baseline data)
    recent: list[WindowSnap]  # newest first, all processed windows (for EWMA and persistence)
    baseline: Baseline
    novelty_ready: bool = True  # service has enough history that its normal errors are known


@dataclass(slots=True)
class DetectorResult:
    flagged: bool
    score: float  # 0..1, higher is more anomalous
    details: dict[str, Any] = field(default_factory=dict)


class Detector(Protocol):
    name: str

    def evaluate(self, ctx: DetectionContext) -> DetectorResult: ...
