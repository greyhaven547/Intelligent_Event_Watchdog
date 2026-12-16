"""End to end: logs in, anomaly, alert, signed webhook with a retry, alert detail out."""

import time
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from event_watchdog.alerting.webhook import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from event_watchdog.api.app import create_app
from event_watchdog.core.config import Settings

SINK = "/api/v1/sim/webhook-sink"


class Loopback(httpx.AsyncBaseTransport):
    """Routes outgoing webhooks straight back into the app under test."""

    app: FastAPI

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await httpx.ASGITransport(app=self.app).handle_async_request(request)


def _incident_logs() -> str:
    """40 normal minutes (1% errors), then 5 minutes at 20% errors, ending in the recent past."""
    start = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=60)
    lines = []
    for minute in range(45):
        ts = (start + timedelta(minutes=minute)).isoformat()
        errors = 20 if minute >= 40 else 1
        lines += [f"{ts} ERROR payments Card processor timeout"] * errors
        lines += [f"{ts} INFO payments Payment authorized"] * (100 - errors)
    return "\n".join(lines)


def test_logs_to_alert_to_retried_webhook(settings: Settings) -> None:
    transport = Loopback()
    app = create_app(settings.model_copy(update={"webhook_backoff_seconds": 0}), transport)
    transport.app = app
    with TestClient(app) as client:
        assert client.put(f"{SINK}/mode", json={"mode": "fail_first"}).status_code == 200
        resp = client.post(
            "/api/v1/logs", content=_incident_logs(), headers={"content-type": "text/plain"}
        )
        assert resp.status_code == 202

        alerts: list[dict] = []
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            alerts = client.get("/api/v1/alerts").json()
            if alerts and alerts[0]["delivery_status"] == "delivered":
                break
            time.sleep(0.2)

        assert len(alerts) == 1
        assert (alerts[0]["service"], alerts[0]["status"]) == ("payments", "open")
        detail = client.get(f"/api/v1/alerts/{alerts[0]['id']}").json()
        assert [d["status_code"] for d in detail["deliveries"]] == [500, 200]
        assert len(detail["anomalies"]) == 1
        assert len(detail["sample_errors"]) == 10
        assert "Card processor timeout" in detail["explanation"]

        sink = client.get(SINK).json()
        assert sink["mode"] == "fail_first"
        assert [r["payload"]["alert_id"] for r in sink["receipts"]] == [alerts[0]["id"]]

        assert client.get("/api/v1/alerts", params={"status": "resolved"}).json() == []
        assert client.get("/api/v1/services").json()[0]["status"] == "critical"


def test_unknown_alert_and_bad_filter(client: TestClient) -> None:
    assert client.get("/api/v1/alerts").json() == []
    assert client.get("/api/v1/alerts/999").json()["error"]["code"] == "not_found"
    assert client.get("/api/v1/alerts", params={"status": "nope"}).status_code == 422


def test_sink_rejects_unsigned_and_malformed_requests(
    client: TestClient, settings: Settings
) -> None:
    def post(body: bytes, signature: str | None = None) -> int:
        ts = str(int(time.time()))
        signature = signature or sign(settings.webhook_secret, ts, body)
        headers = {TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: signature}
        return client.post(SINK, content=body, headers=headers).status_code

    assert client.post(SINK, content=b"{}").status_code == 401
    assert post(b'{"idempotency_key":"alert-1"}', signature="sha256=bad") == 401
    assert post(b"[]") == 400
    assert post(b'{"idempotency_key":"alert-1"}') == 200
    assert client.put(f"{SINK}/mode", json={"mode": "nope"}).status_code == 422
