"""Alert engine (ADR 0004): one alert per incident, hysteresis, cooldown and severity.

Runs for every scored window inside the detection transaction. All state lives in the database
and all times are window times, so replaying the same logs always gives the same alerts.
"""

import logging
import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from event_watchdog.core.config import Settings
from event_watchdog.detection.engine import WindowVerdict
from event_watchdog.explain.template import AlertFacts, explain
from event_watchdog.ingest.parser import ERROR_LEVELS
from event_watchdog.models import (
    Alert,
    AlertStatus,
    DetectionMethod,
    LogEvent,
    Severity,
    WindowStat,
)

log = logging.getLogger("event_watchdog.alerting")

MAX_SAMPLE_ERRORS = 10
USER_FACING = frozenset({"gateway"})
_LEVELS = (Severity.WARNING, Severity.HIGH, Severity.CRITICAL)


def severity_rank(severity: str) -> int:
    return _LEVELS.index(Severity(severity))


@dataclass(frozen=True, slots=True)
class AlertConfig:
    cooldown_seconds: int = 600
    resolve_windows: int = 5
    min_requests: int = 5
    error_ceiling: float = 0.5
    ceiling_min_seconds: int = 10
    ceiling_min_errors: int = 5
    high_ratio: float = 0.10
    critical_ratio: float = 0.25
    long_windows: int = 15

    @classmethod
    def from_settings(cls, s: Settings) -> "AlertConfig":
        return cls(
            cooldown_seconds=s.effective_alert_cooldown_seconds,
            resolve_windows=s.resolve_windows,
            min_requests=s.min_requests,
            error_ceiling=s.error_ceiling,
            ceiling_min_seconds=s.ceiling_min_seconds,
            ceiling_min_errors=s.ceiling_min_errors,
            high_ratio=s.severity_high_ratio,
            critical_ratio=s.severity_critical_ratio,
            long_windows=s.severity_long_windows,
        )


class AlertEngine:
    def __init__(self, cfg: AlertConfig) -> None:
        self.cfg = cfg

    def severity(self, service: str, peak_ratio: float, windows: int) -> Severity:
        """Level from the peak error ratio, raised one step for gateway or a long incident."""
        rank = int(peak_ratio >= self.cfg.high_ratio) + int(peak_ratio >= self.cfg.critical_ratio)
        if service in USER_FACING or windows >= self.cfg.long_windows:
            rank += 1
        return _LEVELS[min(rank, len(_LEVELS) - 1)]

    def on_window(self, session: Session, stat: WindowStat, v: WindowVerdict) -> Alert | None:
        """Update or open the service's alert. Returns an alert only when a new one opens."""
        alert = session.scalar(
            select(Alert).where(Alert.service == stat.service, Alert.status == AlertStatus.OPEN)
        )
        over_ceiling = self._over_ceiling(stat)
        if alert is not None:
            self._update(alert, stat, v, breached=v.flagged or over_ceiling)
            return None
        if v.anomaly is None and not (over_ceiling and self._ceiling_sustained(session, stat)):
            return None
        return self._open(session, stat, v)

    # Ceiling --------------------------------------------------------------------------------

    def _over_ceiling(self, w: WindowStat) -> bool:
        return (
            w.total >= self.cfg.min_requests
            and w.errors >= self.cfg.ceiling_min_errors
            and w.error_ratio >= self.cfg.error_ceiling
        )

    def _ceiling_sustained(self, session: Session, stat: WindowStat) -> bool:
        """One 60 s window is enough; 5 s demo windows need two, so a short blip cannot alert."""
        needed = math.ceil(self.cfg.ceiling_min_seconds / stat.window_seconds) - 1
        if needed <= 0:
            return True
        previous = session.scalars(
            select(WindowStat).where(
                WindowStat.service == stat.service,
                WindowStat.window_seconds == stat.window_seconds,
                WindowStat.window_start < stat.window_start,
                WindowStat.window_start
                >= stat.window_start - timedelta(seconds=needed * stat.window_seconds),
            )
        ).all()
        return len(previous) == needed and all(self._over_ceiling(w) for w in previous)

    # Open -----------------------------------------------------------------------------------

    def _open(self, session: Session, stat: WindowStat, v: WindowVerdict) -> Alert | None:
        start = v.anomaly.window_start if v.anomaly else stat.window_start
        windows = int(v.anomaly.features.get("windows", 1)) if v.anomaly else 1
        peak = self._peak_ratio(session, stat, start)
        severity = self.severity(stat.service, peak, windows)
        if self._in_cooldown(session, stat, severity):
            return None  # re-checked on every further bad window, so a long incident still alerts

        samples, top_signature = self._evidence(session, stat.service, start, stat.window_end)
        facts = AlertFacts(
            service=stat.service,
            peak_error_ratio=peak,
            baseline_error_ratio=v.baseline,
            windows=windows,
            window_seconds=stat.window_seconds,
            method=v.anomaly.method if v.anomaly else str(DetectionMethod.CEILING),
            reasons=tuple(v.features.get("reasons", ())) if v.anomaly else (),
            top_signature=top_signature,
        )
        alert = Alert(
            service=stat.service,
            severity=str(severity),
            status=str(AlertStatus.OPEN),
            reason=self._reason(v, peak, windows),
            explanation=explain(facts),
            opened_at=stat.window_end,
            peak_error_ratio=peak,
            baseline_error_ratio=v.baseline,
            breach_windows=windows,
            healthy_streak=0,
            sample_errors=samples,
        )
        session.add(alert)
        session.flush()
        if v.anomaly is not None:
            v.anomaly.alert_id = alert.id
        log.info(
            "alert opened",
            extra={"alert_id": alert.id, "service": alert.service, "severity": alert.severity},
        )
        return alert

    @staticmethod
    def _peak_ratio(session: Session, stat: WindowStat, start: datetime) -> float:
        windows = session.scalars(
            select(WindowStat).where(
                WindowStat.service == stat.service,
                WindowStat.window_seconds == stat.window_seconds,
                WindowStat.window_start >= start,
                WindowStat.window_start < stat.window_start,
            )
        )
        return max([stat.error_ratio, *(w.error_ratio for w in windows)])

    def _reason(self, v: WindowVerdict, peak: float, windows: int) -> str:
        if v.anomaly is None:
            return f"Error ratio {peak:.1%} breached the {self.cfg.error_ceiling:.0%} ceiling"
        plural = "" if windows == 1 else "s"
        return (
            f"Error ratio {peak:.1%} vs baseline {v.baseline or 0:.1%} for {windows} window{plural}"
        )

    def _in_cooldown(self, session: Session, stat: WindowStat, severity: Severity) -> bool:
        """True if a recently resolved alert of the same or higher severity silences this one."""
        last = session.scalar(
            select(Alert)
            .where(Alert.service == stat.service, Alert.status == AlertStatus.RESOLVED)
            .order_by(Alert.resolved_at.desc())
            .limit(1)
        )
        if last is None or last.resolved_at is None:
            return False
        cooling = stat.window_end < last.resolved_at + timedelta(seconds=self.cfg.cooldown_seconds)
        return cooling and severity_rank(severity) <= severity_rank(last.severity)

    @staticmethod
    def _evidence(
        session: Session, service: str, start: datetime, end: datetime
    ) -> tuple[list[str], str | None]:
        """Copy sample error lines into the alert, so they outlive the raw-line purge."""
        rows = session.scalars(
            select(LogEvent)
            .where(
                LogEvent.service == service,
                LogEvent.level.in_(sorted(ERROR_LEVELS)),
                LogEvent.ts >= start,
                LogEvent.ts < end,
            )
            .order_by(LogEvent.ts.desc(), LogEvent.id.desc())
            .limit(200)
        ).all()
        counts = Counter(r.signature for r in rows if r.signature)
        top = min(counts, key=lambda sig: (-counts[sig], sig)) if counts else None
        return [r.raw for r in rows[:MAX_SAMPLE_ERRORS]], top

    # Update and resolve -----------------------------------------------------------------------

    def _update(self, alert: Alert, stat: WindowStat, v: WindowVerdict, breached: bool) -> None:
        if v.anomaly is not None and v.anomaly.alert_id is None:
            v.anomaly.alert_id = alert.id  # dedupe: attach instead of opening a second alert
        if breached:
            alert.healthy_streak = 0
            alert.breach_windows += 1
            alert.peak_error_ratio = max(alert.peak_error_ratio, stat.error_ratio)
            severity = self.severity(alert.service, alert.peak_error_ratio, alert.breach_windows)
            if severity_rank(severity) > severity_rank(alert.severity):  # only ever escalates
                alert.severity = str(severity)
            return

        # The exit level sits below the trigger level. Without a baseline (warm-up or very low
        # traffic) half the ceiling is used instead.
        exit_ratio = v.exit_ratio if v.exit_ratio is not None else self.cfg.error_ceiling / 2
        if stat.error_ratio >= exit_ratio:
            alert.healthy_streak = 0
            return
        alert.healthy_streak += 1
        if alert.healthy_streak >= self.cfg.resolve_windows:
            alert.status = str(AlertStatus.RESOLVED)
            alert.resolved_at = stat.window_end
            log.info("alert resolved", extra={"alert_id": alert.id, "service": alert.service})
