"""Detected anomalies."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from event_watchdog.api.deps import SessionDep
from event_watchdog.models import Anomaly

router = APIRouter(prefix="/api/v1", tags=["detection"])


class AnomalyOut(BaseModel):
    id: int
    service: str
    window_start: datetime
    window_end: datetime
    score: float
    method: str
    features: dict[str, Any]
    alert_id: int | None


@router.get("/anomalies", response_model=list[AnomalyOut])
def list_anomalies(
    session: SessionDep,
    service: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AnomalyOut]:
    """Newest first."""
    query = select(Anomaly).order_by(Anomaly.window_start.desc(), Anomaly.id.desc()).limit(limit)
    if service:
        query = query.where(Anomaly.service == service)
    return [
        AnomalyOut(
            id=a.id,
            service=a.service,
            window_start=a.window_start,
            window_end=a.window_end,
            score=a.score,
            method=a.method,
            features=a.features,
            alert_id=a.alert_id,
        )
        for a in session.scalars(query).all()
    ]
