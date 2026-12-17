import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from event_watchdog.api.app import create_app
from event_watchdog.core.config import Settings
from event_watchdog.generator.live import next_start

NOW = datetime.now(UTC).replace(microsecond=0)


def _ts(offset_s: float = 0) -> str:
    return (NOW - timedelta(seconds=offset_s)).isoformat().replace("+00:00", "Z")


def _ndjson(n: int, level: str = "INFO", svc: str = "auth") -> str:
    return "\n".join(
        f'{{"ts":"{_ts(120)}","level":"{level}","service":"{svc}","message":"m{i}"}}'
        for i in range(n)
    )


def test_batch_ndjson_accepted(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/logs", content=_ndjson(3), headers={"content-type": "application/x-ndjson"}
    )
    assert resp.status_code == 202
    body = resp.json()
    assert (body["accepted"], body["malformed"], body["services"]) == (3, 0, ["auth"])


def test_plain_text_with_malformed_lines(client: TestClient) -> None:
    text = (
        f"{_ts(60)} ERROR payments Card declined\n"
        "this is not a log line\n\n"
        f"{_ts(60)} INFO payments ok"
    )
    resp = client.post("/api/v1/logs", content=text, headers={"content-type": "text/plain"})
    body = resp.json()
    assert (body["accepted"], body["malformed"]) == (2, 1)
    assert body["malformed_examples"][0].startswith("line 2:")


def test_batch_limit_5000_lines(client: TestClient) -> None:
    ok = client.post(
        "/api/v1/logs", content=_ndjson(5000), headers={"content-type": "application/x-ndjson"}
    )
    assert ok.status_code == 202
    too_many = client.post(
        "/api/v1/logs", content=_ndjson(5001), headers={"content-type": "application/x-ndjson"}
    )
    assert too_many.status_code == 413
    assert too_many.json()["error"]["code"] == "payload_too_large"


def test_unsupported_content_type(client: TestClient) -> None:
    resp = client.post("/api/v1/logs", content="{}", headers={"content-type": "application/xml"})
    assert resp.status_code == 415


def test_upload_file(client: TestClient, tmp_path: Path) -> None:
    lines = [f"{_ts(30)} ERROR checkout Cart not found" for _ in range(7000)]
    resp = client.post(
        "/api/v1/logs/upload",
        files={"file": ("app.log", "\n".join(lines).encode(), "text/plain")},
    )
    assert resp.status_code == 202
    assert resp.json()["accepted"] == 7000  # split into batches of 5000 internally


def test_upload_rejects_wrong_extension(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/logs/upload", files={"file": ("app.exe", b"x", "application/octet-stream")}
    )
    assert resp.status_code == 415


def test_services_and_stats(client: TestClient) -> None:
    lines = [f"{_ts(90)} INFO payments ok" for _ in range(8)] + [
        f"{_ts(90)} ERROR payments boom"
    ] * 2
    client.post("/api/v1/logs", content="\n".join(lines), headers={"content-type": "text/plain"})

    services = client.get("/api/v1/services").json()
    assert len(services) == 1
    svc = services[0]
    assert svc["service"] == "payments"
    assert svc["status"] == "healthy"
    assert svc["error_ratio"] == 0.2
    assert svc["requests_last_window"] == 10

    stats = client.get("/api/v1/stats", params={"service": "payments"}).json()
    assert len(stats) == 1
    assert (stats[0]["total"], stats[0]["errors"]) == (10, 2)

    assert client.get("/api/v1/stats", params={"service": "nope"}).json() == []
    old = client.get(
        "/api/v1/stats", params={"from": "2020-01-01T00:00:00Z", "to": "2020-01-02T00:00:00Z"}
    )
    assert old.json() == []
    bad = client.get(
        "/api/v1/stats", params={"from": "2020-01-02T00:00:00Z", "to": "2020-01-01T00:00:00Z"}
    )
    assert bad.status_code == 400


def test_inject_incident_requires_live_generator(client: TestClient) -> None:
    resp = client.post("/api/v1/sim/incidents", json={"service": "payments", "type": "error_spike"})
    assert resp.status_code == 409


def test_demo_mode_generates_enough_traffic_for_short_windows(settings: Settings) -> None:
    assert settings.effective_generator_rate_scale == 1.0
    demo = settings.model_copy(update={"demo_mode": True})
    assert demo.effective_generator_rate_scale == 10.0


def test_live_stream_skips_a_long_pause_but_not_a_slow_tick() -> None:
    last = datetime(2026, 1, 5, tzinfo=UTC)
    slow = last + timedelta(seconds=20)
    assert next_start(last, last, slow) == last
    after_sleep = last + timedelta(hours=11)
    assert next_start(last, last, after_sleep) == after_sleep - timedelta(seconds=1)
    # A long backfill is not a pause: the time it took is still generated.
    ready = last + timedelta(seconds=90)
    assert next_start(last, ready, ready + timedelta(seconds=1)) == last


def test_live_generator_streams_and_accepts_incidents(settings: Settings) -> None:
    live_settings = settings.model_copy(
        update={"live_generator": True, "demo_backfill_hours": 0.05, "demo_mode": True}
    )
    with TestClient(create_app(live_settings)) as c:
        deadline = time.monotonic() + 15
        services: list = []
        while time.monotonic() < deadline and len(services) < 5:
            time.sleep(0.3)
            services = c.get("/api/v1/services").json()
        assert len(services) == 5  # backfill populated all services

        resp = c.post(
            "/api/v1/sim/incidents",
            json={"service": "payments", "type": "dependency_timeout", "duration_seconds": 30},
        )
        assert resp.status_code == 201
        assert resp.json()["affected"] == ["payments", "checkout"]

        bad = c.post("/api/v1/sim/incidents", json={"service": "nope", "type": "error_spike"})
        assert bad.status_code == 422
        bad_type = c.post("/api/v1/sim/incidents", json={"service": "auth", "type": "meteor"})
        assert bad_type.status_code == 422
