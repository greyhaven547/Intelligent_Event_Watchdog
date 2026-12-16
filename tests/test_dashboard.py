from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from event_watchdog.api.app import create_app
from event_watchdog.api.routes.services import list_services
from event_watchdog.core.config import Settings
from event_watchdog.dashboard.views import ago, pct, sparkline
from event_watchdog.models import Alert, WindowStat


def _window(start: datetime, total: int, errors: int, **extra) -> WindowStat:
    return WindowStat(
        service="payments",
        window_start=start,
        window_seconds=60,
        total=total,
        errors=errors,
        **extra,
    )


def test_service_health_uses_completed_scored_windows(session: Session, settings: Settings) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    session.add_all(
        [
            _window(
                now - timedelta(seconds=150), 100, 1, processed=True, baseline_error_ratio=0.01
            ),
            _window(
                now - timedelta(seconds=90),
                100,
                20,
                processed=True,
                flagged=True,
                baseline_error_ratio=0.012,
            ),
            _window(now - timedelta(seconds=30), 2, 0),  # still filling up
        ]
    )
    session.commit()
    [health] = list_services(session, settings)
    assert health.status == "degraded"
    assert health.error_ratio == 0.2
    assert health.baseline_error_ratio == 0.012
    assert health.trend == [0.01, 0.2]


def test_overview_without_data(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "No logs yet" in page.text
    assert "No alerts yet" in page.text
    assert 'hx-get="/ui/overview" hx-trigger="every 5s"' in page.text
    assert "worker running" in client.get("/ui/worker").text
    assert "/ui/overview" not in client.get("/openapi.json").text


def test_overview_shows_health_alerts_and_webhook_rate(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"worker_enabled": False}))
    with TestClient(app) as client:
        now = datetime.now(UTC)
        with app.state.sessionmaker() as s:
            s.add(_window(now - timedelta(seconds=90), 100, 25))
            s.add(_window(now - timedelta(hours=2), 100, 50))  # too old for the last-hour tile
            for status, delivery in [("open", "delivered"), ("resolved", "failed")]:
                s.add(
                    Alert(
                        service="payments",
                        severity="critical",
                        status=status,
                        reason="Error ratio <b>25%</b>",
                        opened_at=now - timedelta(minutes=2),
                        delivery_status=delivery,
                    )
                )
            s.commit()
        html = client.get("/ui/overview").text
    assert "<html" not in html  # a fragment, not a whole page
    assert "0 / 1" in html
    assert ">25</div>" in html
    assert "1 of 2 alerts delivered" in html
    assert "Critical" in html
    assert "2m ago" in html
    assert "&lt;b&gt;" in html  # log-derived text is escaped


def test_formatting_helpers() -> None:
    now = datetime(2026, 1, 5, tzinfo=UTC)
    assert [ago(now - timedelta(seconds=s), now) for s in (5, 125, 7300, 200000)] == [
        "5s ago",
        "2m ago",
        "2h ago",
        "2d ago",
    ]
    assert (pct(0.294), pct(None)) == ("29.4%", "n/a")


def test_sparkline_geometry() -> None:
    quiet = sparkline([0.0, 0.01], 0.01)
    assert quiet.last_y > 30  # 1% stays near the bottom: the scale never zooms below 10%
    spike = sparkline([0.0, 0.5], 0.01)
    assert spike.last_y == 3  # the peak touches the top
    assert len(spike.hits) == 2
    assert sparkline([0.1], 0.0).last_x == 3  # a single window does not divide by zero
