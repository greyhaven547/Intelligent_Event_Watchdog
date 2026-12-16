"""Ops endpoints: liveness (/healthz) and readiness (/readyz)."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from event_watchdog.api.deps import SessionDep

router = APIRouter(tags=["ops"])
log = logging.getLogger("event_watchdog.health")


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
def readyz(request: Request, session: SessionDep) -> JSONResponse:
    body: dict[str, object] = {"status": "ready", "database": "ok"}
    healthy = True
    try:
        session.execute(text("SELECT 1"))
    except Exception:
        log.exception("readiness: database check failed")
        body["database"] = "error"
        healthy = False

    worker = getattr(request.app.state, "worker", None)
    if request.app.state.settings.worker_enabled:
        running = worker is not None and worker.running
        body["worker"] = "running" if running else "stopped"
        body["windows_processed"] = worker.windows_processed if worker else 0
        healthy = healthy and running
    else:
        body["worker"] = "disabled"

    if not healthy:
        body["status"] = "unavailable"
    return JSONResponse(body, status_code=200 if healthy else 503)
