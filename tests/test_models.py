from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from event_watchdog.core.config import Settings
from event_watchdog.core.db import init_db, make_engine
from event_watchdog.models import (
    Alert,
    Anomaly,
    ErrorSignature,
    EvalRun,
    LogEvent,
    Severity,
    WebhookDelivery,
    WindowStat,
)

T0 = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)


def test_create_every_model_and_link_them(session: Session) -> None:
    session.add(LogEvent(ts=T0, service="payments", level="ERROR", message="timeout", raw="..."))
    session.add(
        WindowStat(service="payments", window_start=T0, window_seconds=60, total=100, errors=7)
    )
    session.add(
        ErrorSignature(service="payments", signature="timeout <n>", first_seen=T0, last_seen=T0)
    )
    alert = Alert(service="payments", severity=Severity.HIGH, reason="spike", sample_errors=["x"])
    alert.anomalies.append(
        Anomaly(
            service="payments",
            window_start=T0,
            window_end=T0 + timedelta(minutes=2),
            score=0.9,
            method="both",
            features={"error_ratio": 0.07},
        )
    )
    alert.deliveries.append(WebhookDelivery(url="http://sink", attempt=1, status_code=500))
    alert.deliveries.append(WebhookDelivery(url="http://sink", attempt=2, status_code=200))
    session.add(alert)
    session.add(EvalRun(seed=42, config={"n": 2}))
    session.commit()

    loaded = session.scalars(select(Alert)).one()
    assert loaded.status == "open"
    assert loaded.sample_errors == ["x"]
    assert loaded.anomalies[0].features == {"error_ratio": 0.07}
    assert [d.status_code for d in loaded.deliveries] == [500, 200]
    assert session.scalars(select(WindowStat)).one().error_ratio == pytest.approx(0.07)


def test_datetimes_round_trip_as_utc(session: Session) -> None:
    session.add(WindowStat(service="auth", window_start=T0, window_seconds=60))
    session.commit()
    session.expire_all()
    loaded = session.scalars(select(WindowStat)).one()
    assert loaded.window_start == T0
    assert loaded.window_start.tzinfo is not None


def test_naive_datetime_rejected(session: Session) -> None:
    session.add(WindowStat(service="auth", window_start=datetime(2026, 1, 1), window_seconds=60))
    with pytest.raises(Exception, match="naive datetime"):
        session.commit()


def test_window_stats_unique_per_service_window(session: Session) -> None:
    session.add(WindowStat(service="auth", window_start=T0, window_seconds=60))
    session.add(WindowStat(service="auth", window_start=T0, window_seconds=60))
    with pytest.raises(IntegrityError):
        session.commit()


def test_outdated_database_fails_with_a_clear_message(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alerts (id INTEGER PRIMARY KEY)"))
    with pytest.raises(RuntimeError, match="older version"):
        init_db(engine)
    engine.dispose()


def test_empty_window_error_ratio_is_zero() -> None:
    assert WindowStat(service="auth", window_start=T0, window_seconds=60, total=0).error_ratio == 0
