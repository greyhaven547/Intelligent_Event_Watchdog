from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from event_watchdog.core.config import Settings
from event_watchdog.core.db import make_engine, make_sessionmaker
from event_watchdog.ingest.parser import parse_lines
from event_watchdog.ingest.service import ingest_events, ingest_lines, window_start_for
from event_watchdog.models import ErrorSignature, LogEvent, WindowStat

W0 = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)


def _line(
    sec: float, level: str = "INFO", svc: str = "auth", msg: str = "ok", lat: int = 10
) -> str:
    whole, frac = divmod(sec, 1)
    ts = f"2026-12-16T09:{int(whole) // 60:02d}:{int(whole) % 60:02d}.{int(frac * 1000):03d}Z"
    return f"{ts} {level} {svc} {msg} latency_ms={lat}"


def _ingest(session: Session, lines: list[str], k: int = 20) -> None:
    ingest_events(session, parse_lines(lines).events, window_seconds=60, sample_per_window=k)
    session.commit()


def _stat(session: Session, svc: str = "auth", start: datetime = W0) -> WindowStat:
    return session.scalars(
        select(WindowStat).where(WindowStat.service == svc, WindowStat.window_start == start)
    ).one()


def test_window_bucketing_boundaries() -> None:
    assert window_start_for(datetime(2026, 12, 16, 9, 0, 59, 999000, tzinfo=UTC), 60) == W0
    assert window_start_for(datetime(2026, 12, 16, 9, 1, 0, tzinfo=UTC), 60).minute == 1
    assert window_start_for(datetime(2026, 12, 16, 9, 0, 7, tzinfo=UTC), 5).second == 5


def test_counts_are_exact_across_batches_and_windows(session: Session) -> None:
    _ingest(session, [_line(1), _line(2, "ERROR", msg="boom"), _line(3, "WARN")])
    _ingest(
        session, [_line(30, "ERROR", msg="boom"), _line(59.9), _line(60), _line(61, svc="payments")]
    )

    w = _stat(session)
    assert (w.total, w.errors, w.warnings) == (5, 2, 1)
    assert w.error_ratio == 0.4
    nxt = _stat(session, start=datetime(2026, 12, 16, 9, 1, tzinfo=UTC))
    assert nxt.total == 1
    assert _stat(session, "payments", datetime(2026, 12, 16, 9, 1, tzinfo=UTC)).total == 1


def test_sample_is_bounded_and_keeps_room_for_errors(session: Session) -> None:
    # 100 INFO lines may only use half of the 20 slots.
    _ingest(session, [_line(i * 0.5) for i in range(100)])
    w = _stat(session)
    assert (w.sampled_lines, w.dropped_lines) == (10, 90)

    # Errors arriving later still get the other half.
    _ingest(session, [_line(55 + i * 0.1, "ERROR", msg="boom") for i in range(30)])
    w = _stat(session)
    assert w.total == 130  # every line counted
    assert w.errors == 30
    assert (w.sampled_lines, w.dropped_lines) == (20, 110)
    stored_errors = session.scalar(select(func.count()).where(LogEvent.level == "ERROR"))
    assert stored_errors == 10
    assert session.scalar(select(func.count()).select_from(LogEvent)) == 20


def test_errors_take_sample_slots_before_info_in_one_batch(session: Session) -> None:
    lines = [_line(i * 0.1) for i in range(50)] + [_line(10 + i * 0.1, "ERROR") for i in range(25)]
    _ingest(session, lines)
    levels = session.scalars(select(LogEvent.level)).all()
    assert len(levels) == 20
    assert set(levels) == {"ERROR"}


def test_new_signatures_counted_once(session: Session) -> None:
    _ingest(
        session,
        [_line(1, "ERROR", msg="Timeout after 30ms"), _line(2, "ERROR", msg="Timeout after 45ms")],
    )
    assert _stat(session).new_signatures == 1
    _ingest(
        session, [_line(65, "ERROR", msg="Timeout after 99ms"), _line(66, "ERROR", msg="Disk full")]
    )
    nxt = _stat(session, start=datetime(2026, 12, 16, 9, 1, tzinfo=UTC))
    assert nxt.new_signatures == 1  # only "Disk full" is new
    sig = session.scalars(
        select(ErrorSignature).where(ErrorSignature.signature == "Timeout after <n>ms")
    ).one()
    assert sig.count == 3


def test_p95_latency_merges_across_batches(session: Session) -> None:
    _ingest(session, [_line(i * 0.1, lat=10) for i in range(90)])
    _ingest(session, [_line(20 + i * 0.1, lat=2500) for i in range(10)])
    assert _stat(session).p95_latency_ms == 3000.0


def test_ingest_lines_reports_malformed(settings: Settings, session: Session) -> None:
    factory = make_sessionmaker(make_engine(settings.database_url))
    result = ingest_lines(
        factory, [_line(1), "nope", _line(2, "ERROR")], window_seconds=60, sample_per_window=20
    )
    assert (result.accepted, result.malformed, result.services) == (2, 1, ["auth"])
