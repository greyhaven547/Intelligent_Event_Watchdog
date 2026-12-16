"""Isolation Forest detector, trained per service on clean recent windows.

Avoiding training on anomalous data:
1. Training rows are only windows that were *not* flagged (the clean history).
2. A model is only trained once a service has `min_train` clean windows.
3. `contamination` stays small (1%) because the training set is already cleaned.
4. Models are retrained every `retrain_every` windows, so the baseline follows slow, benign
   change, while incident windows (flagged) never enter it.
"""

import math
import statistics
from dataclasses import dataclass, field

import numpy as np
from sklearn.ensemble import IsolationForest

from event_watchdog.detection.base import DetectionContext, DetectorResult, WindowSnap
from event_watchdog.models import WindowStat

FEATURES = ("error_ratio", "errors", "log_total", "p95_latency_ms", "novel_errors")


def feature_vector(w: WindowStat | WindowSnap, p95_fill: float) -> list[float]:
    return [
        w.error_ratio,
        float(w.errors),
        math.log1p(w.total),
        w.p95_latency_ms if w.p95_latency_ms is not None else p95_fill,
        float(w.novel_errors),
    ]


@dataclass(frozen=True, slots=True)
class IForestConfig:
    train_windows: int = 240
    min_train: int = 30
    retrain_every: int = 60
    contamination: float = 0.01
    trees: int = 100
    random_state: int = 42


@dataclass(slots=True)
class _Model:
    forest: IsolationForest
    p95_fill: float
    medians: list[float]
    spreads: list[float]
    windows_since_train: int = 0
    train_size: int = 0
    feature_names: tuple[str, ...] = field(default=FEATURES)


class IsolationForestDetector:
    name = "iforest"

    def __init__(self, cfg: IForestConfig) -> None:
        self.cfg = cfg
        self._models: dict[str, _Model] = {}

    def _train(self, history: list[WindowSnap]) -> _Model:
        p95s = [w.p95_latency_ms for w in history if w.p95_latency_ms is not None]
        p95_fill = statistics.median(p95s) if p95s else 0.0
        x = np.array([feature_vector(w, p95_fill) for w in history], dtype=float)
        forest = IsolationForest(
            n_estimators=self.cfg.trees,
            contamination=self.cfg.contamination,
            random_state=self.cfg.random_state,
        ).fit(x)
        medians = np.median(x, axis=0)
        spreads = np.median(np.abs(x - medians), axis=0) * 1.4826
        spreads = np.maximum(spreads, np.maximum(np.abs(medians) * 0.1, 1e-3))
        return _Model(forest, p95_fill, medians.tolist(), spreads.tolist(), 0, len(history))

    def _model_for(self, service: str, clean: list[WindowSnap]) -> _Model | None:
        model = self._models.get(service)
        stale = model is None or model.windows_since_train >= self.cfg.retrain_every
        if stale and len(clean) >= self.cfg.min_train:
            model = self._train(clean[: self.cfg.train_windows])
            self._models[service] = model
        return model

    def evaluate(self, ctx: DetectionContext) -> DetectorResult:
        model = self._model_for(ctx.current.service, ctx.clean_history)
        if model is None:
            return DetectorResult(False, 0.0, {"iforest": "warming_up"})
        model.windows_since_train += 1

        x = np.array([feature_vector(ctx.current, model.p95_fill)], dtype=float)
        raw = float(model.forest.score_samples(x)[0])
        flagged = bool(raw < float(model.forest.offset_))  # same rule as predict(), one call
        anomaly_score = -raw  # ~0.5 normal, ->1 anomalous

        # Which features are furthest from this service's normal (robust z per feature).
        dev = [
            (name, (val - med) / spread)
            for name, val, med, spread in zip(
                FEATURES, x[0].tolist(), model.medians, model.spreads, strict=True
            )
        ]
        top = sorted(dev, key=lambda d: abs(d[1]), reverse=True)[:3]
        return DetectorResult(
            flagged=flagged,
            score=round(anomaly_score, 4),
            details={
                "iforest_score": round(anomaly_score, 4),
                "top_features": [
                    {
                        "feature": name,
                        "value": round(float(x[0][FEATURES.index(name)]), 4),
                        "baseline": round(float(model.medians[FEATURES.index(name)]), 4),
                        "deviation": round(float(d), 2),
                    }
                    for name, d in top
                ],
            },
        )

    def forget(self, service: str | None = None) -> None:
        if service is None:
            self._models.clear()
        else:
            self._models.pop(service, None)
