"""Detected anomalies."""

from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import select

from event_watchdog.api.deps import SessionDep
from event_watchdog.models import Anomaly
from event_watchdog.schemas.alerts import AnomalyOut

router = APIRouter(prefix="/api/v1", tags=["detection"])


@router.get("/anomalies", response_model=list[AnomalyOut])
def list_anomalies(
    session: SessionDep,
    service: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[Anomaly]:
    """Newest first."""
    query = select(Anomaly).order_by(Anomaly.window_start.desc(), Anomaly.id.desc()).limit(limit)
    if service:
        query = query.where(Anomaly.service == service)
    return list(session.scalars(query))
