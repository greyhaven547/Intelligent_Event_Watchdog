"""Simulation endpoints (demo and testing). The webhook sink arrives with alerting."""

from fastapi import APIRouter, HTTPException, Request

from event_watchdog.generator.live import LiveGenerator
from event_watchdog.schemas.logs import IncidentOut, IncidentRequest

router = APIRouter(prefix="/api/v1/sim", tags=["simulation"])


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
