"""Simulation endpoints (demo and testing): incident injection and the webhook receiver."""

import json
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from event_watchdog.alerting.sink import SinkState
from event_watchdog.alerting.webhook import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify
from event_watchdog.api.deps import SettingsDep
from event_watchdog.api.routes.logs import read_limited
from event_watchdog.generator.live import LiveGenerator
from event_watchdog.schemas.alerts import SinkModeBody, SinkStatus
from event_watchdog.schemas.logs import IncidentOut, IncidentRequest

router = APIRouter(prefix="/api/v1/sim", tags=["simulation"])

MAX_WEBHOOK_BYTES = 64 * 1024


@router.post("/incidents", status_code=201, response_model=IncidentOut)
def inject_incident(body: IncidentRequest, request: Request) -> IncidentOut:
    live: LiveGenerator | None = getattr(request.app.state, "live_generator", None)
    if live is None or not live.running:
        raise HTTPException(
            409, "live generator is not running (start with WATCHDOG_LIVE_GENERATOR)"
        )
    if body.service not in live.gen.services:
        raise HTTPException(
            422, f"unknown service {body.service!r}; use {sorted(live.gen.services)}"
        )
    inc = live.inject(body.type, body.service, body.duration_seconds)
    return IncidentOut(
        id=inc.id,
        kind=inc.kind,
        type=inc.type,
        service=inc.service,
        start=inc.start,
        end=inc.end,
        affected=list(inc.affected),
    )


@router.post("/webhook-sink")
async def webhook_sink(request: Request, settings: SettingsDep) -> JSONResponse:
    """Simulated receiver. Checks the signature first, then applies the failure mode."""
    body = await read_limited(request, MAX_WEBHOOK_BYTES)
    valid = verify(
        settings.webhook_secret,
        request.headers.get(TIMESTAMP_HEADER, ""),
        body,
        request.headers.get(SIGNATURE_HEADER, ""),
        tolerance=settings.webhook_tolerance_seconds,
        now=time.time(),
    )
    if not valid:
        raise HTTPException(401, "missing, wrong or expired signature")
    try:
        payload = json.loads(body)
        key = str(payload["idempotency_key"])
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(400, "body must be a JSON object with an idempotency_key") from exc
    sink: SinkState = request.app.state.sink
    status, answer = sink.receive(key, payload)
    return JSONResponse(answer, status_code=status)


@router.get("/webhook-sink", response_model=SinkStatus)
async def sink_status(request: Request) -> SinkStatus:
    """Current failure mode and the last 50 accepted webhooks, newest first."""
    sink: SinkState = request.app.state.sink
    return SinkStatus(mode=sink.mode, receipts=list(sink.receipts))


@router.put("/webhook-sink/mode", response_model=SinkModeBody)
async def set_sink_mode(body: SinkModeBody, request: Request) -> SinkModeBody:
    request.app.state.sink.mode = body.mode
    return body
