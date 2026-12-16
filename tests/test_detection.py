from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from random import Random

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from event_watchdog.detection.base import DetectionContext, DetectorResult
from event_watchdog.detection.engine import (
    DetectionConfig,
    DetectionEngine,
    WindowVerdict,
    fixed_threshold_flag,
)
from event_watchdog.detection.iforest import IForestConfig
from event_watchdog.models import Anomaly, WindowStat

T0 = datetime(2026, 1, 5, tzinfo=UTC)
WS = 60
BASE_P = 0.01


@dataclass
class Row:
    total: int
    errors: int
    novel: int = 0
    p95: float | None = 200.0


def baseline_rows(n: int, rng: Random, p: float = BASE_P, scale: float = 1.0) -> list[Row]:
    rows = []
    for _ in range(n):
        total = int((100 + rng.randint(-10, 10)) * scale)
        errors = sum(rng.random() < p for _ in range(total))
        rows.append(Row(total, errors, 0, 200 + rng.uniform(-20, 20)))
    return rows


def make_engine(n: int = 2) -> DetectionEngine:
    return DetectionEngine(
        DetectionConfig(window_seconds=WS, consecutive_windows=n, iforest=IForestConfig(trees=50))
    )


def run(
    session: Session, rows: list[Row], engine: DetectionEngine | None = None
) -> tuple[list[WindowVerdict], list[Anomaly]]:
    engine = engine or make_engine()
    verdicts = []
    for i, r in enumerate(rows):
        w = WindowStat(
            service="payments",
            window_start=T0 + timedelta(seconds=i * WS),
            window_seconds=WS,
            total=r.total,
            errors=r.errors,
            warnings=0,
            p95_latency_ms=r.p95,
            new_signatures=0,
            novel_errors=r.novel,
            flagged=False,
            processed=False,
            sampled_lines=0,
            dropped_lines=0,
        )
        session.add(w)
        session.flush()
        verdicts.append(engine.process_window(session, w))
        session.flush()
    session.commit()
    return verdicts, list(session.scalars(select(Anomaly).order_by(Anomaly.id)).all())


def idx(dt: datetime) -> int:
    return int((dt - T0).total_seconds() // WS)


def test_clean_spike_detected_as_one_anomaly(session: Session) -> None:
    rng = Random(1)
    rows = baseline_rows(120, rng) + baseline_rows(5, rng, p=0.25) + baseline_rows(10, rng)
    _, anomalies = run(session, rows)
    assert len(anomalies) == 1
    a = anomalies[0]
    assert idx(a.window_start) == 120  # starts at the first spike window
    assert idx(a.window_end) in (125, 126)  # ends with the spike (one tail window at most)
    assert a.method in ("stats", "both")
    assert a.features["windows"] >= 5
    assert a.score > 0.5


def test_single_blip_ignored(session: Session) -> None:
    rng = Random(2)
    rows = baseline_rows(120, rng) + baseline_rows(1, rng, p=0.3) + baseline_rows(20, rng)
    verdicts, anomalies = run(session, rows)
    assert verdicts[120].flagged  # the blip itself is flagged...
    assert anomalies == []  # ...but one window is never enough


def test_slow_ramp_detected_early(session: Session) -> None:
    rng = Random(3)
    ramp = [baseline_rows(1, rng, p=BASE_P + 0.15 * i / 30)[0] for i in range(30)]
    _, anomalies = run(session, baseline_rows(120, rng) + ramp)
    assert anomalies
    first = idx(anomalies[0].window_start) - 120
    assert first < 15, f"ramp detected only at step {first}"  # before the ratio reaches ~8%


def test_traffic_surge_with_steady_error_ratio_ignored(session: Session) -> None:
    rng = Random(4)
    rows = baseline_rows(120, rng) + baseline_rows(20, rng, scale=3.0)  # generator's surge size
    verdicts, anomalies = run(session, rows)
    assert anomalies == []
    assert not any(v.flagged for v in verdicts[120:])


class AlwaysFlag:
    """Stand-in detector (the interface makes detectors swappable) that flags every window."""

    name = "iforest"

    def evaluate(self, ctx: DetectionContext) -> DetectorResult:
        return DetectorResult(True, 0.9, {"iforest_score": 0.9})


def test_iforest_flag_only_counts_when_errors_are_elevated(session: Session) -> None:
    rng = Random(4)
    engine = make_engine()
    engine.iforest = AlwaysFlag()
    surge = baseline_rows(20, rng, scale=3.0)
    spike = baseline_rows(3, rng, p=0.25)
    verdicts, anomalies = run(session, baseline_rows(120, rng) + surge + spike, engine)
    # Volume surge: the model "fires", the guard discards it.
    assert not any(v.flagged for v in verdicts[120:140])
    assert all(v.features["iforest_flag"] for v in verdicts[120:140])
    # Real error spike: model flag counts, together with stats.
    assert all(v.method == "both" for v in verdicts[140:])
    assert len(anomalies) == 1


@pytest.mark.parametrize("seed", [5, 6, 7])
def test_flat_noisy_series_has_no_false_positives(session: Session, seed: int) -> None:
    _, anomalies = run(session, baseline_rows(500, Random(seed)))
    assert anomalies == []


def test_latency_only_change_does_not_alert(session: Session) -> None:
    rng = Random(8)
    slow = [Row(r.total, r.errors, 0, 2500.0) for r in baseline_rows(10, rng)]
    _, anomalies = run(session, baseline_rows(120, rng) + slow)
    assert anomalies == []


def test_long_incident_never_becomes_the_new_normal(session: Session) -> None:
    rng = Random(9)
    verdicts, anomalies = run(session, baseline_rows(120, rng) + baseline_rows(60, rng, p=0.2))
    assert all(v.flagged for v in verdicts[120:])  # still anomalous after an hour
    assert len(anomalies) == 1
    assert anomalies[0].features["windows"] == 60


def test_novel_error_signature_detected(session: Session) -> None:
    rng = Random(10)
    novel = [Row(r.total, r.errors + 2, 3, r.p95) for r in baseline_rows(6, rng)]
    verdicts, anomalies = run(session, baseline_rows(120, rng) + novel)
    assert len(anomalies) == 1
    assert "novelty" in verdicts[121].features["reasons"]


def test_persistence_requires_n_consecutive_windows(session: Session) -> None:
    rng = Random(11)
    engine = make_engine(n=3)
    base = baseline_rows(120, rng)
    two = baseline_rows(2, rng, p=0.3)
    _, anomalies = run(session, base + two + baseline_rows(5, rng), engine)
    assert anomalies == []

    three = baseline_rows(3, rng, p=0.3)
    _, anomalies = run(session, [], engine)  # no-op, same session
    assert anomalies == []
    session.query(WindowStat).delete()
    session.commit()
    _, anomalies = run(session, base + three, make_engine(n=3))
    assert len(anomalies) == 1
    assert idx(anomalies[0].window_start) == 120


def test_warm_up_and_low_volume_windows_are_not_scored(session: Session) -> None:
    rng = Random(12)
    early = baseline_rows(5, rng, p=0.3)  # spikes before any history exists
    tiny = [Row(3, 3)] * 5  # 100% errors but only 3 requests
    verdicts, anomalies = run(session, early + baseline_rows(60, rng) + tiny)
    assert anomalies == []
    assert not any(v.flagged for v in verdicts)
    assert session.scalar(select(func.count()).where(WindowStat.processed.is_(False))) == 0


def test_fixed_threshold_baseline() -> None:
    w = WindowStat(service="x", window_start=T0, window_seconds=60, total=100, errors=6)
    assert fixed_threshold_flag(w, 0.05)
    assert not fixed_threshold_flag(w, 0.07)
    tiny = WindowStat(service="x", window_start=T0, window_seconds=60, total=2, errors=2)
    assert not fixed_threshold_flag(tiny, 0.05)
