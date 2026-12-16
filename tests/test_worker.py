import time
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from event_watchdog.api.app import create_app
from event_watchdog.core.config import Settings
from event_watchdog.core.db import make_engine, make_sessionmaker
from event_watchdog.detection.engine import DetectionConfig, DetectionEngine, purge_expired
from event_watchdog.ingest.parser import parse_lines
from event_watchdog.ingest.service import ingest_events
from event_watchdog.models import ErrorSignature, LogEvent, WindowStat

NOW = datetime(2026, 1, 5, 12, 0, 30, tzinfo=UTC)


def _window(service: str, start: datetime) -> WindowStat:
    return WindowStat(
        service=service, window_start=start, window_seconds=60, total=50, errors=0, warnings=0,
        new_signatures=0, novel_errors=0, flagged=False, processed=False, sampled_lines=0,
        dropped_lines=0,
    )  # fmt: skip


def test_process_pending_only_scores_completed_windows(
    settings: Settings, session: Session
) -> None:
    session.add_all(
        [
            _window("auth", NOW - timedelta(minutes=5)),
            _window("auth", NOW - timedelta(seconds=95)),  # ended 35 s ago: complete
            _window("auth", NOW.replace(second=0)),  # still in progress
        ]
    )
    session.commit()
    factory = make_sessionmaker(make_engine(settings.database_url))
    done = DetectionEngine(DetectionConfig(window_seconds=60)).process_pending(factory, NOW, 2.0)
    assert done == 2
    session.expire_all()
    pending = session.scalars(select(WindowStat).where(WindowStat.processed.is_(False))).all()
    assert [w.window_start for w in pending] == [NOW.replace(second=0)]


def test_purge_expired_respects_both_retention_tiers(settings: Settings, session: Session) -> None:
    old, fresh = NOW - timedelta(hours=30), NOW - timedelta(hours=1)
    for ts in (old, fresh):
        session.add(LogEvent(ts=ts, service="auth", level="ERROR", message="m", raw="m"))
    session.add(_window("auth", NOW - timedelta(days=40)))
    session.add(_window("auth", old))  # raw lines expire after 24 h, aggregates are kept 30 days
    session.add(
        ErrorSignature(service="auth", signature="s", first_seen=old, last_seen=old, count=1)
    )
    session.commit()

    factory = make_sessionmaker(make_engine(settings.database_url))
    counts = purge_expired(factory, NOW, raw_hours=24, stats_days=30, batch=1)
    assert counts == {"log_events": 1, "window_stats": 1, "error_signatures": 0}
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(LogEvent)) == 1
    assert session.scalar(select(func.count()).select_from(WindowStat)) == 1


def test_novel_errors_last_for_the_novelty_horizon(session: Session) -> None:
    def ingest(minute: int) -> WindowStat:
        ts = (NOW + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")
        events = parse_lines(
            [f"{ts} ERROR auth KeyError in loader", f"{ts} ERROR auth KeyError in loader"]
        ).events
        ingest_events(session, events, window_seconds=60, sample_per_window=20, novelty_seconds=600)
        session.commit()
        return session.scalars(select(WindowStat).order_by(WindowStat.window_start.desc())).first()

    first = ingest(0)
    assert (first.new_signatures, first.novel_errors) == (1, 2)
    later = ingest(5)
    assert (later.new_signatures, later.novel_errors) == (0, 2)  # still novel after 5 minutes
    much_later = ingest(11)
    assert much_later.novel_errors == 0  # known after the 10-minute horizon


def test_worker_runs_in_app_and_readyz_reports_it(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        old = (datetime.now(UTC) - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
        client.post(
            "/api/v1/logs",
            content="\n".join(f"{old} INFO auth ok" for _ in range(10)),
            headers={"content-type": "text/plain"},
        )
        body: dict = {}
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            body = client.get("/readyz").json()
            if body.get("windows_processed", 0) >= 1:
                break
            time.sleep(0.2)
        assert body["worker"] == "running"
        assert body["windows_processed"] >= 1
        assert client.get("/api/v1/anomalies").json() == []


def test_readyz_without_worker(settings: Settings) -> None:
    with TestClient(create_app(settings.model_copy(update={"worker_enabled": False}))) as client:
        body = client.get("/readyz").json()
        assert body["worker"] == "disabled"
        assert body["status"] == "ready"
