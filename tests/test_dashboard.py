from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from event_watchdog.api.app import create_app
from event_watchdog.api.routes.services import list_services
from event_watchdog.core.config import Settings
from event_watchdog.dashboard.views import ago, bucket_seconds, chart_points, pct, sparkline
from event_watchdog.models import Alert, Anomaly, LogEvent, WebhookDelivery, WindowStat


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
        # The recent alerts list polls its own fragment.
        html = client.get("/ui/overview").text + client.get("/ui/alerts", params={"limit": 8}).text
    assert "<html" not in html  # fragments, not whole pages
    assert "not live" not in html
    assert "0 / 1" in html
    assert ">25</div>" in html
    assert "1 of 2 alerts delivered" in html
    assert "Critical" in html
    assert "2m ago" in html
    assert "&lt;b&gt;" in html  # log-derived text is escaped


def test_old_data_is_not_shown_as_healthy(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"worker_enabled": False}))
    with TestClient(app) as client:
        with app.state.sessionmaker() as s:
            s.add(_window(datetime.now(UTC) - timedelta(hours=11), 100, 1))
            s.commit()
        html = client.get("/ui/overview").text
        assert "This data is not live" in html
        assert "0 / 1" in html
        assert "No recent logs" in html
        assert "Healthy" not in html
        assert "No recent logs" in client.get("/ui/services/payments").text


def _alert(now: datetime, **extra) -> Alert:
    values = {
        "service": "payments",
        "severity": "critical",
        "status": "resolved",
        "reason": "Error ratio 29.4%",
        "explanation": "payments error ratio peaked",
        "opened_at": now - timedelta(minutes=5),
        "resolved_at": now - timedelta(minutes=4),
        "peak_error_ratio": 0.294,
        "baseline_error_ratio": 0.011,
        "delivery_status": "delivered",
    }
    return Alert(**{**values, **extra})


def test_alerts_list_and_detail(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"worker_enabled": False}))
    with TestClient(app) as client:
        now = datetime.now(UTC)
        with app.state.sessionmaker() as s:
            full = _alert(now, sample_errors=["ERROR payments <script>alert(1)</script>"])
            full.anomalies = [
                Anomaly(
                    service="payments",
                    window_start=now - timedelta(minutes=6),
                    window_end=now - timedelta(minutes=5),
                    score=0.87,
                    method="both",
                    features={
                        "error_ratio": 0.294,
                        "baseline_error_ratio": 0.011,
                        "reasons": ["spike", "drift"],
                        "top_features": [
                            {"feature": "novel_errors", "value": 4, "baseline": 0, "deviation": 9}
                        ],
                    },
                )
            ]
            full.deliveries = [
                WebhookDelivery(url="http://sink", attempt=1, error="ConnectTimeout"),
                WebhookDelivery(url="http://sink", attempt=2, status_code=200, latency_ms=22.0),
            ]
            ceiling_only = _alert(now, service="auth", status="open", resolved_at=None)
            s.add_all([full, ceiling_only])
            s.commit()
            full_id, ceiling_id = full.id, ceiling_only.id

        page = client.get("/alerts").text
        assert f'href="/alerts/{full_id}"' in page
        assert f'href="/alerts/{ceiling_id}"' in page
        only_open = client.get("/alerts", params={"status": "open"}).text
        assert f'href="/alerts/{full_id}"' not in only_open
        assert "status=open" in only_open  # polling keeps the filter

        detail = client.get(f"/alerts/{full_id}").text
        assert "0.87" in detail
        assert "Statistics and machine learning" in detail
        assert "Spike, Drift" in detail
        assert "Errors of a new type" in detail
        assert "Attempt 1 failed" in detail and "ConnectTimeout" in detail
        assert "Attempt 2 delivered" in detail and "HTTP 200" in detail
        assert "1m 0s" in detail
        assert "&lt;script&gt;alert(1)" in detail

        fragment = client.get(f"/ui/alerts/{ceiling_id}").text
        assert "No anomaly record" in fragment
        assert "No attempt yet" in fragment

        assert client.get("/alerts/999").status_code == 404
        assert client.get("/ui/alerts/999").status_code == 404


def test_service_page_chart_and_errors(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"worker_enabled": False}))
    with TestClient(app) as client:
        now = datetime.now(UTC)
        base = now.replace(second=0, microsecond=0) - timedelta(minutes=5)
        with app.state.sessionmaker() as s:
            s.add(_window(base, 100, 1, baseline_error_ratio=0.01, trigger_error_ratio=0.05))
            s.add(_window(base + timedelta(minutes=1), 100, 25))
            s.add(_window(base + timedelta(minutes=5), 3, 3))  # still filling up
            s.add(
                Anomaly(
                    service="payments",
                    window_start=base + timedelta(minutes=1),
                    window_end=base + timedelta(minutes=2),
                    score=0.9,
                    method="stats",
                )
            )
            for level, message in [("ERROR", "Card <i>timeout</i>"), ("INFO", "Payment ok")]:
                s.add(LogEvent(ts=base, service="payments", level=level, message=message, raw="x"))
            s.commit()

        page = client.get("/services/payments", params={"range": "1h"})
        assert page.status_code == 200
        assert "Card &lt;i&gt;timeout" in page.text
        assert "Payment ok" not in page.text
        assert "range=1h" in page.text
        assert "Error rate" in client.get("/ui/services/payments").text
        assert "Card &lt;i&gt;timeout" in client.get("/ui/services/payments/errors").text

        chart = client.get("/ui/services/payments/chart").json()
        assert [p["ratio"] for p in chart["points"]] == [0.01, 0.25]
        assert [p["anomaly"] for p in chart["points"]] == [False, True]
        assert [p["trigger"] for p in chart["points"]] == [0.05, None]

        missing = client.get("/services/nope")
        assert missing.status_code == 404
        assert "No data for" in missing.text
        assert client.get("/ui/services/nope").status_code == 404


HTMX = {"HX-Request": "true"}


def test_controls_only_exist_in_demo_mode(client: TestClient) -> None:
    assert 'href="/controls"' not in client.get("/").text
    page = client.get("/controls")
    assert page.status_code == 404
    assert "Controls are off" in page.text
    form = {"mode": "always_fail"}
    assert client.post("/ui/controls/webhook-mode", data=form, headers=HTMX).status_code == 404


def test_controls_inject_incidents_and_set_webhook_mode(settings: Settings) -> None:
    demo = {"demo_mode": True, "live_generator": True, "demo_backfill_hours": 0}
    app = create_app(settings.model_copy(update=demo))
    incident = {"service": "payments", "type": "dependency_timeout", "seconds": "30"}
    with TestClient(app) as client:
        page = client.get("/controls").text
        assert 'href="/controls"' in page
        assert "<option selected>payments</option>" in page
        assert "Nothing received" in page

        # Without HTMX's header (a form on another website) nothing happens.
        assert client.post("/ui/controls/incident", data=incident).status_code == 403
        assert app.state.live_generator.gen.incidents == []

        done = client.post("/ui/controls/incident", data=incident, headers=HTMX)
        assert "dependency timeout" in done.text
        assert 'href="/services/checkout"' in done.text  # the knock-on service is linked too
        assert len(app.state.live_generator.gen.incidents) == 1

        for bad in ({"seconds": "1"}, {"seconds": ""}, {"type": "meteor"}):
            answer = client.post("/ui/controls/incident", data={**incident, **bad}, headers=HTMX)
            assert answer.status_code == 200
            assert "Choose a scenario" in answer.text
        unknown = {**incident, "service": "nope"}
        answer = client.post("/ui/controls/incident", data=unknown, headers=HTMX)
        assert "unknown service" in answer.text

        saved = client.post("/ui/controls/webhook-mode", data={"mode": "fail_first"}, headers=HTMX)
        assert "fail the first attempt" in saved.text
        assert client.get("/api/v1/sim/webhook-sink").json()["mode"] == "fail_first"

        app.state.sink.mode = "off"
        app.state.sink.receive(
            "alert-7", {"alert_id": 7, "service": "payments", "severity": "high"}
        )
        assert 'href="/alerts/7"' in client.get("/ui/controls/receipts").text


def test_evaluation_placeholder_shows_no_numbers(client: TestClient) -> None:
    page = client.get("/evaluation")
    assert page.status_code == 200
    assert "No results yet" in page.text


def test_chart_points_merge_windows_without_losing_counts() -> None:
    assert bucket_seconds(900, 5) == 5
    assert bucket_seconds(3600, 5) == 10
    assert bucket_seconds(21600, 5) == 60
    assert bucket_seconds(21600, 60) == 60
    t0 = datetime(2026, 1, 5, tzinfo=UTC)
    windows = [_window(t0, 10, 5), _window(t0 + timedelta(minutes=1), 90, 0)]
    [point] = chart_points(windows, [], 120)
    assert (point["total"], point["errors"], point["ratio"]) == (100, 5, 0.05)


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
