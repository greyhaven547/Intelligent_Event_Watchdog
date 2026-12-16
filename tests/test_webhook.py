import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy.orm import Session

from event_watchdog.alerting.sink import SinkMode, SinkState
from event_watchdog.alerting.webhook import (
    IDEMPOTENCY_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    WebhookDispatcher,
    sign,
    verify,
)
from event_watchdog.core.config import Settings
from event_watchdog.core.db import make_engine, make_sessionmaker
from event_watchdog.models import Alert, WebhookDelivery

BODY = b'{"alert_id":1}'
Handler = Callable[[httpx.Request], httpx.Response]


def _check(signature: str, *, body: bytes = BODY, ts: str = "1000", now: float = 1000) -> bool:
    return verify("secret", ts, body, signature, tolerance=300, now=now)


def test_signature_verification() -> None:
    good = sign("secret", "1000", BODY)
    assert good.startswith("sha256=")
    assert _check(good)
    assert not _check(good, body=b'{"alert_id":2}')  # body changed
    assert not _check(good, ts="1001")  # timestamp changed
    assert not _check(good, now=1301)  # too old: replay
    assert not _check(sign("other", "1000", BODY))  # wrong secret
    assert not _check("")
    assert not _check("sha256=é")  # non-ASCII must not crash
    assert not _check(good, ts="soon")


@pytest.fixture
def alert(session: Session) -> Alert:
    row = Alert(
        service="payments",
        severity="high",
        reason="spike",
        opened_at=datetime(2026, 1, 5, tzinfo=UTC),
        peak_error_ratio=0.2,
    )
    session.add(row)
    session.commit()
    return row


def _dispatcher(settings: Settings, handler: Handler) -> WebhookDispatcher:
    fast = settings.model_copy(update={"webhook_backoff_seconds": 0})
    factory = make_sessionmaker(make_engine(settings.database_url))
    return WebhookDispatcher(factory, fast, httpx.MockTransport(handler))


def _codes(session: Session, alert: Alert) -> list[int | None]:
    session.expire_all()
    return [d.status_code for d in alert.deliveries]


def test_retry_then_success_with_stable_idempotency_key(
    settings: Settings, session: Session, alert: Alert
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500 if len(requests) == 1 else 200, text="answer")

    dispatcher = _dispatcher(settings, handler)
    assert dispatcher.pending_ids() == [alert.id]
    asyncio.run(dispatcher.deliver(alert.id))

    assert _codes(session, alert) == [500, 200]
    assert [d.attempt for d in alert.deliveries] == [1, 2]
    assert alert.deliveries[1].response_snippet == "answer"
    assert alert.delivery_status == "delivered"
    assert dispatcher.pending_ids() == []
    assert {r.headers[IDEMPOTENCY_HEADER] for r in requests} == {f"alert-{alert.id}"}
    ts = requests[0].headers[TIMESTAMP_HEADER]
    expected = sign(settings.webhook_secret, ts, requests[0].content)
    assert requests[0].headers[SIGNATURE_HEADER] == expected
    assert json.loads(requests[0].content)["service"] == "payments"


def test_gives_up_after_max_attempts(settings: Settings, session: Session, alert: Alert) -> None:
    asyncio.run(_dispatcher(settings, lambda _: httpx.Response(503)).deliver(alert.id))
    assert _codes(session, alert) == [503, 503, 503]
    assert alert.delivery_status == "failed"


def test_client_errors_are_not_retried(settings: Settings, session: Session, alert: Alert) -> None:
    asyncio.run(_dispatcher(settings, lambda _: httpx.Response(401)).deliver(alert.id))
    assert _codes(session, alert) == [401]
    assert alert.delivery_status == "failed"


def test_timeouts_are_retried_and_logged(
    settings: Settings, session: Session, alert: Alert
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    asyncio.run(_dispatcher(settings, handler).deliver(alert.id))
    assert _codes(session, alert) == [None, None, None]
    assert alert.deliveries[0].error == "ReadTimeout: too slow"


def test_attempts_made_before_a_restart_still_count(
    settings: Settings, session: Session, alert: Alert
) -> None:
    session.add(WebhookDelivery(alert_id=alert.id, url="x", attempt=1, status_code=500))
    session.add(WebhookDelivery(alert_id=alert.id, url="x", attempt=2, status_code=500))
    session.commit()
    asyncio.run(_dispatcher(settings, lambda _: httpx.Response(500)).deliver(alert.id))
    assert _codes(session, alert) == [500, 500, 500]


def test_backoff_doubles(
    settings: Settings, session: Session, alert: Alert, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    dispatcher = _dispatcher(settings, lambda _: httpx.Response(500))
    dispatcher.settings = settings  # default 1 s base
    monkeypatch.setattr("event_watchdog.alerting.webhook.asyncio.sleep", fake_sleep)
    asyncio.run(dispatcher.deliver(alert.id))
    assert waits == [1.0, 2.0]


def test_sink_modes_and_duplicates() -> None:
    sink = SinkState(mode=SinkMode.FAIL_FIRST)
    assert sink.receive("alert-1", {})[0] == 500
    assert sink.receive("alert-1", {}) == (200, {"received": True, "duplicate": False})
    assert sink.receive("alert-1", {}) == (200, {"received": True, "duplicate": True})
    assert len(sink.receipts) == 1
    sink.mode = SinkMode.ALWAYS_FAIL
    assert sink.receive("alert-2", {})[0] == 500
    assert sink.receive("alert-2", {})[0] == 500
