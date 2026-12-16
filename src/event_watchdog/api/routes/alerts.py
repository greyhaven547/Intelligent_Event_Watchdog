"""Alerts with their evidence and webhook delivery history."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from event_watchdog.api.deps import SessionDep
from event_watchdog.models import Alert, AlertStatus
from event_watchdog.schemas.alerts import AlertDetail, AlertOut

router = APIRouter(prefix="/api/v1/alerts", tags=["alerts"])


@router.get("", response_model=list[AlertOut])
def list_alerts(
    session: SessionDep,
    status: AlertStatus | None = None,
    service: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[Alert]:
    """Newest first."""
    query = select(Alert).order_by(Alert.opened_at.desc(), Alert.id.desc()).limit(limit)
    if status:
        query = query.where(Alert.status == status)
    if service:
        query = query.where(Alert.service == service)
    return list(session.scalars(query))


@router.get("/{alert_id}", response_model=AlertDetail)
def get_alert(alert_id: int, session: SessionDep) -> Alert:
    alert = session.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(404, f"alert {alert_id} not found")
    return alert
