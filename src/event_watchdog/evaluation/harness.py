"""Reproducible evaluation: simulated logs -> real pipeline -> scores, for one or more seeds.

Logs go through the same parsing, ingestion, detection and alert engine as in the app, in a
throwaway in-memory database. The fixed-threshold baseline reads the very same windows. Webhooks are
not sent. The same seed and settings always give the same numbers.
"""

from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from itertools import batched

from sqlalchemy import select

from event_watchdog.alerting.engine import AlertConfig, AlertEngine
from event_watchdog.core.config import Settings
from event_watchdog.core.db import init_db, make_engine, make_sessionmaker
from event_watchdog.detection.engine import DetectionConfig, DetectionEngine, fixed_threshold_flag
from event_watchdog.evaluation.metrics import Fired, merge, score
from event_watchdog.generator.engine import DEFAULT_START, LogGenerator
from event_watchdog.ingest.service import ingest_lines
from event_watchdog.models import Alert, WindowStat

BATCH = 5000
TICK_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class EvalPlan:
    seed: int = 42
    hours: float = 24.0
    repeats: int = 2  # times each incident type is injected
    blips: int = 6
    surges: int = 2


def run_seed(plan: EvalPlan, settings: Settings) -> dict[str, object]:
    """Run one simulated day. Always uses normal (not demo) windows."""
    settings = settings.model_copy(update={"demo_mode": False})
    gen = LogGenerator(plan.seed, rate_scale=settings.generator_rate_scale)
    events = gen.schedule(
        DEFAULT_START, plan.hours, repeats=plan.repeats, blips=plan.blips, surges=plan.surges
    )
    end = DEFAULT_START + timedelta(hours=plan.hours)

    engine = make_engine("sqlite:///:memory:")
    try:
        init_db(engine)
        factory = make_sessionmaker(engine)
        lines: Iterator[str] = gen.generate(DEFAULT_START, end, TICK_SECONDS)
        total_lines = 0
        for batch in batched(lines, BATCH, strict=False):
            total_lines += len(batch)
            ingest_lines(
                factory,
                batch,
                window_seconds=settings.window_seconds,
                sample_per_window=settings.sample_per_window,
                novelty_seconds=settings.novelty_horizon_seconds,
            )
        detector = DetectionEngine(DetectionConfig.from_settings(settings))
        detector.on_window = AlertEngine(AlertConfig.from_settings(settings)).on_window
        windows = detector.process_pending(factory, end + timedelta(hours=1))

        with factory() as session:
            alerts = session.scalars(select(Alert).order_by(Alert.opened_at, Alert.id)).all()
            # The method is the anomaly's final one; a ceiling-only alert has no anomaly.
            watchdog = [
                Fired(a.service, a.opened_at, a.anomalies[0].method if a.anomalies else "ceiling")
                for a in alerts
            ]
            stats = session.scalars(
                select(WindowStat).order_by(WindowStat.window_start, WindowStat.service)
            )
            baseline = [
                Fired(w.service, w.window_end)
                for w in stats
                if fixed_threshold_flag(w, settings.fixed_threshold, settings.min_requests)
            ]
    finally:
        engine.dispose()

    return {
        "seed": plan.seed,
        "hours": plan.hours,
        "lines": total_lines,
        "windows": windows,
        "events": [e.to_dict() for e in events],
        "watchdog": score(watchdog, events),
        "baseline": {
            **score(baseline, events),
            "merged": score(merge(baseline, settings.window_seconds), events),
        },
    }


def eval_settings(settings: Settings) -> dict[str, object]:
    """The settings that decide the numbers, stored with every result."""
    names = (
        "window_seconds", "consecutive_windows", "fixed_threshold", "min_requests", "min_delta",
        "z_threshold", "ewma_alpha", "ewma_threshold", "min_novel_errors", "baseline_windows",
        "min_history", "novelty_horizon_seconds", "iforest_contamination", "iforest_trees",
        "alert_cooldown_seconds", "resolve_windows", "error_ceiling", "generator_rate_scale",
    )  # fmt: skip
    return {name: getattr(settings, name) for name in names}


def run_all(
    seed: int, check_seeds: list[int], hours: float, settings: Settings
) -> dict[str, object]:
    """The main seed plus check seeds, in parallel. Results do not depend on the parallelism."""
    plans = [EvalPlan(seed=s, hours=hours) for s in [seed, *check_seeds]]
    if len(plans) == 1:
        results = [run_seed(plans[0], settings)]
    else:
        with ProcessPoolExecutor(max_workers=min(4, len(plans))) as pool:
            results = list(pool.map(run_seed, plans, [settings] * len(plans)))
    return {"settings": eval_settings(settings), "main": results[0], "checks": results[1:]}
