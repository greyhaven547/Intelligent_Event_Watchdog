"""Signed webhook delivery with retries and a delivery log (ADR 0005).

Pending alerts are read from the database, so an unsent alert survives a restart, and a slow
receiver never delays detection.
"""

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from event_watchdog.core.config import Settings
from event_watchdog.core.db import WRITE_LOCK
from event_watchdog.models import Alert, DeliveryStatus, WebhookDelivery

log = logging.getLogger("event_watchdog.webhook")

SIGNATURE_HEADER = "X-Watchdog-Signature"
TIMESTAMP_HEADER = "X-Watchdog-Timestamp"
IDEMPOTENCY_HEADER = "Idempotency-Key"
POLL_SECONDS = 0.5


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """HMAC-SHA256 over "<timestamp>.<body>", so an old request cannot be given a new time."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return f"sha256={mac.hexdigest()}"


def verify(
    secret: str, timestamp: str, body: bytes, signature: str, *, tolerance: int, now: float
) -> bool:
    try:
        age = abs(now - int(timestamp))
    except ValueError:
        return False
    expected = sign(secret, timestamp, body)
    return age <= tolerance and hmac.compare_digest(expected.encode(), signature.encode())


def idempotency_key(alert_id: int) -> str:
    return f"alert-{alert_id}"


def build_payload(alert: Alert) -> dict[str, object]:
    baseline = alert.baseline_error_ratio
    return {
        "event": "alert.opened",
        "idempotency_key": idempotency_key(alert.id),
        "alert_id": alert.id,
        "service": alert.service,
        "severity": alert.severity,
        "reason": alert.reason,
        "opened_at": alert.opened_at.isoformat(),
        "peak_error_ratio": round(alert.peak_error_ratio, 4),
        "baseline_error_ratio": None if baseline is None else round(baseline, 4),
        "explanation": alert.explanation,
    }


@dataclass(slots=True)
class _Attempt:
    status_code: int | None = None
    latency_ms: float | None = None
    snippet: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300

    @property
    def retryable(self) -> bool:
        """Timeouts, connection errors and 5xx. A 4xx would fail the same way again."""
        return self.status_code is None or self.status_code >= 500


class WebhookDispatcher:
    def __init__(
        self,
        factory: sessionmaker[Session],
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.factory = factory
        self.settings = settings
        self._transport = transport  # tests deliver without a network
        self._task: asyncio.Task[None] | None = None
        self._inflight: dict[int, asyncio.Task[None]] = {}

    # Database steps (run in threads) --------------------------------------------------------

    def pending_ids(self) -> list[int]:
        query = (
            select(Alert.id)
            .where(Alert.delivery_status == DeliveryStatus.PENDING)
            .order_by(Alert.id)
            .limit(50)
        )
        with self.factory() as session:
            return list(session.scalars(query))

    def _load(self, alert_id: int) -> tuple[bytes, int]:
        """The request body and how many attempts were already made (before a restart)."""
        attempts = select(func.count()).where(WebhookDelivery.alert_id == alert_id)
        with self.factory() as session:
            payload = build_payload(session.get_one(Alert, alert_id))
            return json.dumps(payload, separators=(",", ":")).encode(), session.scalar(
                attempts
            ) or 0

    def _record(self, alert_id: int, number: int, a: _Attempt, status: DeliveryStatus) -> None:
        with WRITE_LOCK, self.factory() as session:
            session.add(
                WebhookDelivery(
                    alert_id=alert_id,
                    url=self.settings.webhook_url,
                    attempt=number,
                    status_code=a.status_code,
                    latency_ms=a.latency_ms,
                    response_snippet=a.snippet,
                    error=a.error,
                )
            )
            session.get_one(Alert, alert_id).delivery_status = str(status)
            session.commit()

    # Delivery -------------------------------------------------------------------------------

    async def _post(self, client: httpx.AsyncClient, body: bytes, key: str) -> _Attempt:
        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            SIGNATURE_HEADER: sign(self.settings.webhook_secret, timestamp, body),
            TIMESTAMP_HEADER: timestamp,
            IDEMPOTENCY_HEADER: key,
        }
        attempt = _Attempt()
        start = time.perf_counter()
        try:
            resp = await client.post(self.settings.webhook_url, content=body, headers=headers)
            attempt.status_code = resp.status_code
            attempt.snippet = resp.text[:500]
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            attempt.error = f"{type(exc).__name__}: {exc}"[:500]
        attempt.latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return attempt

    async def deliver(self, alert_id: int) -> DeliveryStatus:
        """Send one alert until it is accepted, refused, or out of attempts."""
        body, number = await asyncio.to_thread(self._load, alert_id)
        status = DeliveryStatus.PENDING
        async with httpx.AsyncClient(
            transport=self._transport, timeout=self.settings.webhook_timeout_seconds
        ) as client:
            while status == DeliveryStatus.PENDING:
                number += 1
                attempt = await self._post(client, body, idempotency_key(alert_id))
                if attempt.ok:
                    status = DeliveryStatus.DELIVERED
                elif not attempt.retryable or number >= self.settings.webhook_max_attempts:
                    status = DeliveryStatus.FAILED
                await asyncio.to_thread(self._record, alert_id, number, attempt, status)
                if status == DeliveryStatus.PENDING:
                    backoff = self.settings.webhook_backoff_seconds * 2 ** (number - 1)
                    await asyncio.sleep(backoff)
        log.info("webhook finished", extra={"alert_id": alert_id, "status": str(status)})
        return status

    async def _deliver_safely(self, alert_id: int) -> None:
        try:
            await self.deliver(alert_id)
        except Exception:
            log.exception("webhook delivery crashed; will retry", extra={"alert_id": alert_id})
        finally:
            self._inflight.pop(alert_id, None)

    async def _run(self) -> None:
        while True:
            try:
                for alert_id in await asyncio.to_thread(self.pending_ids):
                    if alert_id not in self._inflight:
                        task = asyncio.create_task(self._deliver_safely(alert_id))
                        self._inflight[alert_id] = task
            except Exception:
                log.exception("webhook poll failed; continuing")
            await asyncio.sleep(POLL_SECONDS)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="webhook-dispatcher")

    async def stop(self) -> None:
        tasks = [t for t in (self._task, *self._inflight.values()) if t is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._task = None
