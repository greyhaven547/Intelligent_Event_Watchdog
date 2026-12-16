"""Service health and per-window stats."""

import statistics
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from event_watchdog.api.deps import SessionDep, SettingsDep
from event_watchdog.models import Alert, AlertStatus, WindowStat
from event_watchdog.schemas.logs import ServiceHealth, WindowStatOut

router = APIRouter(prefix="/api/v1", tags=["health"])

TREND_WINDOWS = 30
MAX_STATS_ROWS = 2000


@router.get("/services", response_model=list[ServiceHealth])
def list_services(session: SessionDep, settings: SettingsDep) -> list[ServiceHealth]:
    """Health per service, from completed windows. The baseline is the one the detector used."""
    ws = settings.effective_window_seconds
    now = datetime.now(UTC)
    services = session.scalars(
        select(WindowStat.service).where(WindowStat.window_seconds == ws).distinct()
    ).all()
    open_alerts = {
        a.service: a.id
        for a in session.scalars(select(Alert).where(Alert.status == AlertStatus.OPEN)).all()
    }

    out: list[ServiceHealth] = []
    for service in sorted(services):
        recent = list(
            session.scalars(
                select(WindowStat)
                .where(WindowStat.service == service, WindowStat.window_seconds == ws)
                .order_by(WindowStat.window_start.desc())
                .limit(TREND_WINDOWS + 1)
            ).all()
        )
        # Leave out the window that is still filling up, unless it is all we have.
        recent = [w for w in recent if w.window_end <= now][:TREND_WINDOWS] or recent[:1]
        latest = recent[0]
        flagged = next((w.flagged for w in recent if w.processed), False)
        baseline = next(
            (w.baseline_error_ratio for w in recent if w.baseline_error_ratio is not None), None
        )
        if baseline is None:  # nothing scored yet
            baseline = statistics.median(w.error_ratio for w in recent)
        recent.reverse()
        alert_id = open_alerts.get(service)
        status = "critical" if alert_id else "degraded" if flagged else "healthy"
        out.append(
            ServiceHealth(
                service=service,
                status=status,
                error_ratio=round(latest.error_ratio, 4),
                baseline_error_ratio=round(baseline, 4),
                requests_last_window=latest.total,
                last_window_start=latest.window_start,
                open_alert_id=alert_id,
                trend=[round(w.error_ratio, 4) for w in recent],
            )
        )
    return out


@router.get("/stats", response_model=list[WindowStatOut])
def list_stats(
    session: SessionDep,
    settings: SettingsDep,
    service: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_STATS_ROWS)] = MAX_STATS_ROWS,
) -> list[WindowStatOut]:
    """Per-window stats, oldest first. Defaults to the last hour. Returns the newest `limit`."""
    to = _aware(to) if to else datetime.now(UTC)
    from_ = _aware(from_) if from_ else to - timedelta(hours=1)
    if from_ >= to:
        raise HTTPException(400, "'from' must be earlier than 'to'")
    query = select(WindowStat).where(
        WindowStat.window_seconds == settings.effective_window_seconds,
        WindowStat.window_start >= from_,
        WindowStat.window_start < to,
    )
    if service:
        query = query.where(WindowStat.service == service)
    rows = list(
        session.scalars(
            query.order_by(WindowStat.window_start.desc(), WindowStat.service).limit(limit)
        ).all()
    )
    rows.reverse()
    return [
        WindowStatOut(
            service=w.service,
            window_start=w.window_start,
            window_seconds=w.window_seconds,
            total=w.total,
            errors=w.errors,
            warnings=w.warnings,
            error_ratio=round(w.error_ratio, 4),
            p95_latency_ms=w.p95_latency_ms,
            new_signatures=w.new_signatures,
            flagged=w.flagged,
            sampled_lines=w.sampled_lines,
            dropped_lines=w.dropped_lines,
        )
        for w in rows
    ]


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
