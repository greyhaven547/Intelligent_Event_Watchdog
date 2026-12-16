"""Statistical detector: robust z-score (median/MAD), EWMA drift, and novel error signatures."""

import math
from dataclasses import dataclass

from event_watchdog.detection.base import DetectionContext, DetectorResult

EWMA_SPAN = 10  # recent windows folded into the EWMA


@dataclass(frozen=True, slots=True)
class StatsConfig:
    z_threshold: float = 4.0
    ewma_alpha: float = 0.3
    ewma_threshold: float = 3.0
    min_delta: float = 0.02
    min_novel_errors: int = 2


class StatisticalDetector:
    name = "stats"

    def __init__(self, cfg: StatsConfig) -> None:
        self.cfg = cfg

    def evaluate(self, ctx: DetectionContext) -> DetectorResult:
        cfg, base = self.cfg, ctx.baseline
        ratio = ctx.current.error_ratio
        delta = ratio - base.center

        # 1. Spike: robust z-score of this window's error ratio.
        z = delta / base.sigma
        spike = z >= cfg.z_threshold and delta >= cfg.min_delta

        # 2. Drift: EWMA over recent windows (flagged ones included, so a ramp keeps building).
        ewma = base.center
        for w in reversed(ctx.recent[:EWMA_SPAN]):
            ewma = cfg.ewma_alpha * w.error_ratio + (1 - cfg.ewma_alpha) * ewma
        ewma = cfg.ewma_alpha * ratio + (1 - cfg.ewma_alpha) * ewma
        ewma_sigma = base.sigma * math.sqrt(cfg.ewma_alpha / (2 - cfg.ewma_alpha))
        ewma_z = (ewma - base.center) / ewma_sigma
        # The current window must itself be moderately elevated (half the spike threshold),
        # otherwise the EWMA tail after an incident keeps flagging recovered windows and creates
        # a second, false anomaly (caught by test_clean_spike_detected_as_one_anomaly).
        drift = (
            ewma_z >= cfg.ewma_threshold
            and ewma - base.center >= cfg.min_delta
            and z >= cfg.z_threshold / 2
            and delta >= cfg.min_delta / 2
        )

        # 3. Novelty: errors with a recently first-seen signature.
        novel = ctx.current.novel_errors
        novelty = ctx.novelty_ready and (
            novel >= cfg.min_novel_errors or (novel >= 1 and delta >= cfg.min_delta)
        )

        reasons = [
            n for n, hit in (("spike", spike), ("drift", drift), ("novelty", novelty)) if hit
        ]
        score = max(
            min(1.0, max(z, 0) / (2 * cfg.z_threshold)) if spike else 0.0,
            min(1.0, max(ewma_z, 0) / (2 * cfg.ewma_threshold)) if drift else 0.0,
            min(1.0, 0.5 + 0.1 * novel) if novelty else 0.0,
        )
        return DetectorResult(
            flagged=bool(reasons),
            score=round(score, 4),
            details={
                "error_ratio": round(ratio, 4),
                "baseline_error_ratio": round(base.center, 4),
                "z": round(z, 2),
                "ewma": round(ewma, 4),
                "ewma_z": round(ewma_z, 2),
                "novel_errors": novel,
                "reasons": reasons,
            },
        )
