"""Dashboard pages. Each page polls an HTML fragment under /ui with HTMX."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from event_watchdog.api.deps import SessionDep, SettingsDep
from event_watchdog.api.routes.alerts import list_alerts
from event_watchdog.api.routes.services import list_services
from event_watchdog.core.config import Settings
from event_watchdog.dashboard.views import ago, pct, sparkline
from event_watchdog.models import Alert, DeliveryStatus, WindowStat

RECENT_ALERTS = 8

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters.update(pct=pct, ago=ago)
templates.env.globals.update(sparkline=sparkline)


def _worker_state(request: Request, settings: Settings) -> str:
    if not settings.worker_enabled:
        return "disabled"
    worker = getattr(request.app.state, "worker", None)
    return "running" if worker is not None and worker.running else "stopped"


def _overview(session: Session, settings: Settings) -> dict[str, object]:
    services = list_services(session, settings)
    errors_last_hour = session.scalar(
        select(func.coalesce(func.sum(WindowStat.errors), 0)).where(
            WindowStat.window_seconds == settings.effective_window_seconds,
            WindowStat.window_start >= datetime.now(UTC) - timedelta(hours=1),
        )
    )
    deliveries = dict(
        session.execute(
            select(Alert.delivery_status, func.count()).group_by(Alert.delivery_status)
        ).all()
    )
    delivered = deliveries.get(DeliveryStatus.DELIVERED, 0)
    return {
        "services": services,
        "healthy": sum(s.status == "healthy" for s in services),
        "open_alerts": sum(s.open_alert_id is not None for s in services),
        "errors_last_hour": errors_last_hour,
        "delivered": delivered,
        "finished": delivered + deliveries.get(DeliveryStatus.FAILED, 0),
        "alerts": list_alerts(session, limit=RECENT_ALERTS),
        "window_seconds": settings.effective_window_seconds,
    }


@router.get("/")
def overview(request: Request, session: SessionDep, settings: SettingsDep) -> HTMLResponse:
    context = {
        "page": "overview",
        "worker": _worker_state(request, settings),
        **_overview(session, settings),
    }
    return templates.TemplateResponse(request, "overview.html", context)


@router.get("/ui/overview")
def overview_fragment(request: Request, session: SessionDep, settings: SettingsDep) -> HTMLResponse:
    return templates.TemplateResponse(request, "_overview.html", _overview(session, settings))


@router.get("/ui/worker")
def worker_fragment(request: Request, settings: SettingsDep) -> HTMLResponse:
    context = {"worker": _worker_state(request, settings)}
    return templates.TemplateResponse(request, "_worker.html", context)
