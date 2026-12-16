"""Alert rules, driven through the real detection engine on small fixed series."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from event_watchdog.alerting.engine import AlertConfig, AlertEngine
from event_watchdog.detection.engine import DetectionConfig, DetectionEngine, WindowVerdict
from event_watchdog.detection.iforest import IForestConfig
from event_watchdog.explain.template import AlertFacts, explain
from event_watchdog.models import Alert, LogEvent, WindowStat

T0 = datetime(2026, 1, 5, tzinfo=UTC)
NORMAL = [1, 0, 2, 1, 1]  # errors per 100 requests: a steady 1% baseline
WARM_UP = NORMAL * 8  # 40 windows


class Pipeline:
    """Feeds windows of 100 requests through detection and alerting."""

    def __init__(
        self, session: Session, service: str = "payments", seconds: int = 60, n: int = 2, **cfg
    ) -> None:
        self.session, self.service, self.seconds = session, service, seconds
        self.detector = DetectionEngine(
            DetectionConfig(
                window_seconds=seconds, consecutive_windows=n, iforest=IForestConfig(trees=20)
            )
        )
        self.alerter = AlertEngine(AlertConfig(**cfg))
        self.i = 0

    def feed(self, errors: list[int], total: int = 100) -> None:
        for count in errors:
            start = T0 + timedelta(seconds=self.i * self.seconds)
            stat = WindowStat(
                service=self.service,
                window_start=start,
                window_seconds=self.seconds,
                total=total,
                errors=count,
                novel_errors=0,
            )
            self.session.add(stat)
            if count >= 10:
                self.session.add(
                    LogEvent(
                        ts=start,
                        service=self.service,
                        level="ERROR",
                        message="Timeout",
                        signature="Timeout after <n>ms",
                        raw=f"raw line {self.i}",
                    )
                )
            self.session.flush()
            verdict = self.detector.process_window(self.session, stat)
            self.alerter.on_window(self.session, stat, verdict)
            self.i += 1
        self.session.commit()

    @property
    def alerts(self) -> list[Alert]:
        return list(self.session.scalars(select(Alert).order_by(Alert.id)))


def test_one_incident_gives_one_alert_with_evidence(session: Session) -> None:
    p = Pipeline(session)
    p.feed([*WARM_UP, *[20] * 10])
    [alert] = p.alerts
    assert alert.status == "open"
    assert alert.opened_at == T0 + timedelta(minutes=42)  # end of the second bad window
    assert alert.severity == "high"
    assert alert.reason == "Error ratio 20.0% vs baseline 1.0% for 2 windows"
    assert alert.sample_errors == ["raw line 41", "raw line 40"]
    assert 'sampled lines: "Timeout after <n>ms"' in alert.explanation
    assert [a.alert_id for a in alert.anomalies] == [alert.id]


def test_alert_resolves_after_five_healthy_windows(session: Session) -> None:
    p = Pipeline(session)
    p.feed([*WARM_UP, *[20] * 5, *[1] * 4])
    assert p.alerts[0].status == "open"
    p.feed([1])
    assert p.alerts[0].status == "resolved"
    assert p.alerts[0].resolved_at == T0 + timedelta(minutes=50)


def test_two_separated_incidents_give_two_alerts(session: Session) -> None:
    p = Pipeline(session)
    p.feed([*WARM_UP, *[20] * 5, *NORMAL * 5, *[20] * 5])
    assert [a.status for a in p.alerts] == ["resolved", "open"]


def test_flapping_error_ratio_keeps_one_alert_open(session: Session) -> None:
    p = Pipeline(session)
    # Bad pairs separated by four healthy windows: never five healthy in a row.
    p.feed([*WARM_UP, *[20, 20, 1, 1, 1, 1] * 5])
    assert [a.status for a in p.alerts] == ["open"]
    assert len(p.alerts[0].anomalies) == 5  # deduplicated onto the same alert


def test_ratio_between_exit_and_trigger_levels_does_not_resolve(session: Session) -> None:
    p = Pipeline(session)
    p.feed([*WARM_UP, *[20] * 3])
    [alert] = p.alerts

    # Drive the alert engine directly with a fixed exit level of 3%. (Through the full pipeline
    # the rolling baseline would slowly absorb a small unflagged rise, see ADR 0004.)
    def unflagged(errors: int, times: int) -> None:
        for _ in range(times):
            start = T0 + timedelta(minutes=p.i)
            stat = WindowStat(
                service="payments", window_start=start, window_seconds=60, total=100, errors=errors
            )
            verdict = WindowVerdict(False, None, 0.0, {}, baseline=0.01, exit_ratio=0.03)
            p.alerter.on_window(session, stat, verdict)
            p.i += 1

    unflagged(errors=4, times=10)  # not anomalous, but not recovered either
    assert (alert.status, alert.healthy_streak) == ("open", 0)
    unflagged(errors=2, times=5)
    assert alert.status == "resolved"


def test_no_refire_during_cooldown_then_fires_after(session: Session) -> None:
    p = Pipeline(session)
    p.feed([*WARM_UP, *[20] * 3, *[1] * 5])  # resolved, cooldown runs for 10 minutes
    p.feed([20] * 4)
    assert len(p.alerts) == 1
    p.feed([20] * 8)  # still failing when the cooldown ends
    assert len(p.alerts) == 2
    assert p.alerts[1].opened_at == p.alerts[0].resolved_at + timedelta(seconds=600)


def test_higher_severity_overrides_cooldown(session: Session) -> None:
    p = Pipeline(session)
    p.feed([*WARM_UP, *[20] * 3, *[1] * 5, *[40] * 3])
    assert [a.severity for a in p.alerts] == ["high", "critical"]


def test_severity_rules() -> None:
    engine = AlertEngine(AlertConfig())
    assert engine.severity("payments", 0.06, 2) == "warning"
    assert engine.severity("payments", 0.12, 2) == "high"
    assert engine.severity("payments", 0.30, 2) == "critical"
    assert engine.severity("payments", 0.06, 15) == "high"  # long incident
    assert engine.severity("gateway", 0.06, 2) == "high"  # user-facing
    assert engine.severity("gateway", 0.30, 20) == "critical"


def test_open_alert_escalates_but_never_downgrades(session: Session) -> None:
    p = Pipeline(session)
    p.feed([*WARM_UP, *[20] * 2])
    p.feed([40])
    assert p.alerts[0].severity == "critical"
    p.feed([15])
    assert p.alerts[0].severity == "critical"
    assert p.alerts[0].peak_error_ratio == 0.4


def test_ceiling_alerts_immediately_without_a_baseline(session: Session) -> None:
    p = Pipeline(session)
    p.feed([60])  # very first window: no detector can score it yet
    [alert] = p.alerts
    assert alert.reason == "Error ratio 60.0% breached the 50% ceiling"
    assert alert.baseline_error_ratio is None
    assert "no baseline is known yet" in alert.explanation
    assert alert.anomalies == []


def test_ceiling_needs_two_short_demo_windows(session: Session) -> None:
    p = Pipeline(session, seconds=5, n=3)
    p.feed([1, 60, 1, 60])  # isolated 5 s blips
    assert p.alerts == []
    p.feed([60])
    assert len(p.alerts) == 1


def test_ceiling_ignores_tiny_samples(session: Session) -> None:
    p = Pipeline(session)
    p.feed([4], total=5)  # 80% errors, but only four of them
    assert p.alerts == []


def test_explanation_is_deterministic_and_uses_only_given_facts() -> None:
    facts = AlertFacts("auth", 0.21, 0.012, 3, 60, "both", ("spike", "novelty"), "KeyError")
    assert (
        explain(facts)
        == explain(facts)
        == (
            "auth error ratio peaked at 21.0% (normal is 1.2%) over 3 minutes. "
            "The statistical detector and the Isolation Forest model both flagged it, because of "
            "a sudden jump in the error ratio and errors of a type first seen in the last few "
            'minutes. Most common error in the sampled lines: "KeyError".'
        )
    )
