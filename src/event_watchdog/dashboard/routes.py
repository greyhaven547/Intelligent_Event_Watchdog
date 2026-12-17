"""Dashboard pages. Each page polls an HTML fragment under /ui with HTMX."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from event_watchdog.alerting.sink import SinkMode, SinkState
from event_watchdog.api.deps import SessionDep, SettingsDep
from event_watchdog.api.routes.alerts import list_alerts
from event_watchdog.api.routes.services import list_services
from event_watchdog.api.routes.sim import inject_incident
from event_watchdog.core.config import Settings
from event_watchdog.dashboard.views import (
    METHODS,
    ago,
    bucket_seconds,
    chart_points,
    duration,
    feature_rows,
    is_stale,
    pct,
    sparkline,
)
from event_watchdog.evaluation.report import columns, comparison, event_rows, pooled
from event_watchdog.generator.incidents import IncidentType, NoiseType
from event_watchdog.ingest.parser import ERROR_LEVELS
from event_watchdog.models import (
    Alert,
    AlertStatus,
    Anomaly,
    DeliveryStatus,
    EvalRun,
    LogEvent,
    WindowStat,
)
from event_watchdog.schemas.logs import IncidentRequest

RECENT_ALERTS = 8
MAX_ALERTS = 100
RECENT_ERRORS = 15
MAX_RECEIPTS = 10
# (type, label, suggested seconds in demo mode)
SCENARIOS = {
    "Incidents (should alert)": [
        (IncidentType.ERROR_SPIKE, "Error spike", 60),
        (IncidentType.GRADUAL_DEGRADATION, "Gradual degradation", 180),
        (IncidentType.DEPLOY_REGRESSION, "Bad deploy", 60),
        (IncidentType.DEPENDENCY_TIMEOUT, "Dependency timeout", 60),
        (IncidentType.NEW_EXCEPTION_SIGNATURE, "New exception type", 60),
    ],
    "Harmless noise (should not alert)": [
        (NoiseType.ERROR_BLIP, "Short error blip", 5),
        (NoiseType.TRAFFIC_SURGE, "Traffic surge", 60),
    ],
}
SINK_MODES = {
    SinkMode.OFF: ("Accept everything", "Every webhook is delivered on the first attempt."),
    SinkMode.FAIL_FIRST: ("Fail the first attempt", "The retry then succeeds."),
    SinkMode.ALWAYS_FAIL: ("Always fail", "The webhook fails after all attempts."),
}
RANGES = {"15m": ("15 min", 900), "1h": ("1 hour", 3600), "6h": ("6 hours", 21600)}

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters.update(pct=pct, ago=ago, duration=duration)
templates.env.globals.update(sparkline=sparkline, feature_rows=feature_rows, methods=METHODS)


def _worker_state(request: Request, settings: Settings) -> str:
    if not settings.worker_enabled:
        return "disabled"
    worker = getattr(request.app.state, "worker", None)
    return "running" if worker is not None and worker.running else "stopped"


def _page(request: Request, settings: Settings, page: str) -> dict[str, object]:
    """What the shared layout needs on every page."""
    return {"page": page, "worker": _worker_state(request, settings), "demo": settings.demo_mode}


def _overview(session: Session, settings: Settings) -> dict[str, object]:
    services = list_services(session, settings)
    now = datetime.now(UTC)
    ws = settings.effective_window_seconds
    ends = {s.service: s.last_window_start + timedelta(seconds=ws) for s in services}
    stale = {name for name, end in ends.items() if is_stale(end, ws, now)}
    errors_last_hour = session.scalar(
        select(func.coalesce(func.sum(WindowStat.errors), 0)).where(
            WindowStat.window_seconds == ws,
            WindowStat.window_start >= now - timedelta(hours=1),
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
        "stale": stale,
        "newest": max(ends.values(), default=None),
        "healthy": sum(s.status == "healthy" and s.service not in stale for s in services),
        "open_alerts": sum(s.open_alert_id is not None for s in services),
        "errors_last_hour": errors_last_hour,
        "delivered": delivered,
        "finished": delivered + deliveries.get(DeliveryStatus.FAILED, 0),
        "window_seconds": ws,
    }


@router.get("/")
def overview(request: Request, session: SessionDep, settings: SettingsDep) -> HTMLResponse:
    context = {
        **_page(request, settings, "overview"),
        "alerts": list_alerts(session, limit=RECENT_ALERTS),
        "alerts_limit": RECENT_ALERTS,
        **_overview(session, settings),
    }
    return templates.TemplateResponse(request, "overview.html", context)


@router.get("/ui/overview")
def overview_fragment(request: Request, session: SessionDep, settings: SettingsDep) -> HTMLResponse:
    return templates.TemplateResponse(request, "_overview.html", _overview(session, settings))


def _service(session: Session, settings: Settings, name: str) -> dict[str, object] | None:
    health = next((s for s in list_services(session, settings) if s.service == name), None)
    if health is None:
        return None
    alert = session.get(Alert, health.open_alert_id) if health.open_alert_id else None
    ws = settings.effective_window_seconds
    window_end = health.last_window_start + timedelta(seconds=ws)
    stale = is_stale(window_end, ws, datetime.now(UTC))
    return {"s": health, "alert": alert, "window_end": window_end, "stale": stale}


def _recent_errors(session: Session, name: str) -> list[LogEvent]:
    query = (
        select(LogEvent)
        .where(LogEvent.service == name, LogEvent.level.in_(sorted(ERROR_LEVELS)))
        .order_by(LogEvent.ts.desc(), LogEvent.id.desc())
        .limit(RECENT_ERRORS)
    )
    return list(session.scalars(query))


@router.get("/services/{name}")
def service_page(
    name: str, request: Request, session: SessionDep, settings: SettingsDep, range: str = "15m"
) -> HTMLResponse:
    context = {"name": name, **_page(request, settings, "service")}
    detail = _service(session, settings, name)
    if detail is None:
        context |= {
            "title": f"No data for “{name}”",
            "hint": "This service has not sent any logs yet.",
            "back": "/",
        }
        return templates.TemplateResponse(request, "not_found.html", context, 404)
    range = range if range in RANGES else "15m"
    bucket = bucket_seconds(RANGES[range][1], settings.effective_window_seconds)
    context |= {"range": range, "ranges": RANGES, "bucket": bucket, **detail}
    context["errors"] = _recent_errors(session, name)
    return templates.TemplateResponse(request, "service.html", context)


@router.get("/ui/services/{name}")
def service_fragment(
    name: str, request: Request, session: SessionDep, settings: SettingsDep
) -> HTMLResponse:
    detail = _service(session, settings, name)
    if detail is None:
        raise HTTPException(404, f"no data for service {name!r}")
    return templates.TemplateResponse(request, "_service.html", detail)


@router.get("/ui/services/{name}/errors")
def service_errors_fragment(name: str, request: Request, session: SessionDep) -> HTMLResponse:
    context = {"errors": _recent_errors(session, name)}
    return templates.TemplateResponse(request, "_service_errors.html", context)


@router.get("/ui/services/{name}/chart")
def service_chart(
    name: str, session: SessionDep, settings: SettingsDep, range: str = "15m"
) -> JSONResponse:
    """Chart data: completed windows only, merged so long ranges stay readable."""
    seconds = RANGES.get(range, RANGES["15m"])[1]
    ws = settings.effective_window_seconds
    bucket = bucket_seconds(seconds, ws)
    now = datetime.now(UTC)
    start = datetime.fromtimestamp((int(now.timestamp()) - seconds) // bucket * bucket, UTC)
    windows = session.scalars(
        select(WindowStat)
        .where(
            WindowStat.service == name,
            WindowStat.window_seconds == ws,
            WindowStat.window_start >= start,
            WindowStat.window_start <= now - timedelta(seconds=ws),
        )
        .order_by(WindowStat.window_start)
    ).all()
    anomalies = session.scalars(
        select(Anomaly).where(Anomaly.service == name, Anomaly.window_end > start)
    ).all()
    return JSONResponse(
        {
            "from": int(start.timestamp() * 1000),
            "to": int(now.timestamp() * 1000),
            "points": chart_points(windows, list(anomalies), bucket),
        }
    )


def _alerts(session: Session, status: str, limit: int) -> dict[str, object]:
    """An unknown status falls back to all alerts."""
    status = status if status in set(AlertStatus) else ""
    found = list_alerts(session, status=AlertStatus(status) if status else None, limit=limit)
    return {"alerts": found, "status": status, "alerts_limit": limit}


@router.get("/alerts")
def alerts_page(
    request: Request, session: SessionDep, settings: SettingsDep, status: str = ""
) -> HTMLResponse:
    context = _page(request, settings, "alerts")
    context |= _alerts(session, status, MAX_ALERTS)
    return templates.TemplateResponse(request, "alerts.html", context)


@router.get("/ui/alerts")
def alerts_fragment(
    request: Request,
    session: SessionDep,
    status: str = "",
    limit: Annotated[int, Query(ge=1, le=MAX_ALERTS)] = MAX_ALERTS,
) -> HTMLResponse:
    context = _alerts(session, status, limit)
    return templates.TemplateResponse(request, "_alerts_table.html", context)


@router.get("/alerts/{alert_id}")
def alert_page(
    alert_id: int, request: Request, session: SessionDep, settings: SettingsDep
) -> HTMLResponse:
    context = _page(request, settings, "alerts")
    alert = session.get(Alert, alert_id)
    if alert is None:
        context |= {
            "title": f"Alert #{alert_id} not found",
            "hint": "It may be from an older database.",
            "back": "/alerts",
        }
        return templates.TemplateResponse(request, "not_found.html", context, 404)
    return templates.TemplateResponse(request, "alert.html", {**context, "a": alert})


@router.get("/ui/alerts/{alert_id}")
def alert_fragment(alert_id: int, request: Request, session: SessionDep) -> HTMLResponse:
    alert = session.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(404, f"alert {alert_id} not found")
    return templates.TemplateResponse(request, "_alert.html", {"a": alert})


def _controls_allowed(request: Request, settings: SettingsDep) -> None:
    """Demo mode only. Changes also need HTMX's own header: another website open in the same
    browser cannot send it, so it cannot press these buttons."""
    if not settings.demo_mode:
        raise HTTPException(404, "controls are only available in demo mode")
    if request.method != "GET" and "hx-request" not in request.headers:
        raise HTTPException(403, "use the dashboard's controls page")


CONTROLS = [Depends(_controls_allowed)]


def _sink(request: Request) -> dict[str, object]:
    sink: SinkState = request.app.state.sink
    receipts = [
        {"at": datetime.fromisoformat(str(r["at"])), "payload": r["payload"]}
        for r in list(sink.receipts)[:MAX_RECEIPTS]
    ]
    return {"mode": sink.mode, "receipts": receipts}


@router.get("/controls")
def controls_page(request: Request, settings: SettingsDep) -> HTMLResponse:
    context = _page(request, settings, "controls")
    if not settings.demo_mode:
        context |= {
            "title": "Controls are off",
            "hint": "They simulate incidents, so they only exist with WATCHDOG_DEMO_MODE=true.",
            "back": "/",
        }
        return templates.TemplateResponse(request, "not_found.html", context, 404)
    live = request.app.state.live_generator
    context |= {
        "services": sorted(live.gen.services) if live else [],
        "scenarios": SCENARIOS,
        "modes": SINK_MODES,
        **_sink(request),
    }
    return templates.TemplateResponse(request, "controls.html", context)


@router.post("/ui/controls/incident", dependencies=CONTROLS)
def inject(
    request: Request,
    service: Annotated[str, Form()] = "",
    type: Annotated[str, Form()] = "",
    seconds: Annotated[str, Form()] = "",
) -> HTMLResponse:
    context: dict[str, object] = {}
    try:
        body = IncidentRequest.model_validate(
            {"service": service, "type": type, "duration_seconds": seconds}
        )
        context["incident"] = inject_incident(body, request)
    except ValidationError:
        context["error"] = "Choose a scenario and a duration from 5 to 3600 seconds."
    except HTTPException as exc:
        context["error"] = str(exc.detail)
    return templates.TemplateResponse(request, "_injected.html", context)


@router.post("/ui/controls/webhook-mode", dependencies=CONTROLS)
def set_webhook_mode(request: Request, mode: Annotated[SinkMode, Form()]) -> HTMLResponse:
    request.app.state.sink.mode = mode
    return HTMLResponse(f"Saved: {SINK_MODES[mode][0].lower()}.")


@router.get("/ui/controls/receipts", dependencies=CONTROLS)
def receipts_fragment(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "_receipts.html", _sink(request))


@router.get("/evaluation")
def evaluation_page(request: Request, session: SessionDep, settings: SettingsDep) -> HTMLResponse:
    context = _page(request, settings, "evaluation")
    run = session.scalar(select(EvalRun).order_by(EvalRun.id.desc()).limit(1))
    context["run"] = run
    if run is not None:
        main = {
            **run.config,
            "watchdog": run.watchdog_metrics,
            "baseline": run.baseline_metrics,
        }
        checks = run.config["checks"]
        context |= {
            "headings": columns(run.config["settings"]["fixed_threshold"]),
            "main_rows": comparison(main["watchdog"], main["baseline"]),
            "incidents": event_rows(main),
            "noise_count": sum(e["kind"] == "noise" for e in main["events"]),
            "check_seeds": [c["seed"] for c in checks],
            "check_rows": comparison(pooled(checks, "watchdog"), pooled(checks, "baseline"))
            if checks
            else [],
        }
    return templates.TemplateResponse(request, "evaluation.html", context)


@router.get("/ui/worker")
def worker_fragment(request: Request, settings: SettingsDep) -> HTMLResponse:
    context = {"worker": _worker_state(request, settings)}
    return templates.TemplateResponse(request, "_worker.html", context)
