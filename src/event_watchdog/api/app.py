"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from event_watchdog import __version__
from event_watchdog.alerting.sink import SinkState
from event_watchdog.alerting.webhook import WebhookDispatcher
from event_watchdog.api.errors import register_error_handlers
from event_watchdog.api.routes import alerts, anomalies, evaluation, health, logs, services, sim
from event_watchdog.core.config import Settings, get_settings
from event_watchdog.core.db import init_db, make_engine, make_sessionmaker
from event_watchdog.core.logging import RequestIdMiddleware, configure_logging
from event_watchdog.dashboard import routes as dashboard
from event_watchdog.detection.worker import DetectionWorker
from event_watchdog.generator.live import LiveGenerator


def create_app(
    settings: Settings | None = None, webhook_transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    """Build the app. `webhook_transport` lets tests deliver webhooks without a network."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    engine = make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_db(engine)
        worker: DetectionWorker | None = None
        if settings.worker_enabled:
            worker = DetectionWorker(app.state.sessionmaker, settings)
            worker.start()
        app.state.worker = worker
        dispatcher = WebhookDispatcher(app.state.sessionmaker, settings, webhook_transport)
        dispatcher.start()
        live: LiveGenerator | None = None
        if settings.live_generator:
            live = LiveGenerator(app.state.sessionmaker, settings)
            live.start()
        app.state.live_generator = live
        yield
        if live:
            await live.stop()
        if worker:
            await worker.stop()
        await dispatcher.stop()
        engine.dispose()

    app = FastAPI(
        title="Event Watchdog",
        version=__version__,
        description="Log parsing, anomaly detection, signed webhook alerts and health trends.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.sink = SinkState()

    app.add_middleware(RequestIdMiddleware)
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(logs.router)
    app.include_router(services.router)
    app.include_router(anomalies.router)
    app.include_router(alerts.router)
    app.include_router(sim.router)
    app.include_router(evaluation.router)
    app.include_router(dashboard.router)
    return app
