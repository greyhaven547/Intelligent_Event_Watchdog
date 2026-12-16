"""Background worker: an asyncio task that scores newly completed windows and purges old data."""

import asyncio
import contextlib
import logging
import time
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from event_watchdog.alerting.engine import AlertConfig, AlertEngine
from event_watchdog.core.config import Settings
from event_watchdog.core.db import WRITE_LOCK
from event_watchdog.detection.engine import DetectionConfig, DetectionEngine, purge_expired

log = logging.getLogger("event_watchdog.worker")


class DetectionWorker:
    def __init__(self, factory: sessionmaker[Session], settings: Settings) -> None:
        self.factory = factory
        self.settings = settings
        self.engine = DetectionEngine(DetectionConfig.from_settings(settings))
        self.engine.on_window = AlertEngine(AlertConfig.from_settings(settings)).on_window
        self._task: asyncio.Task[None] | None = None
        self._last_purge = 0.0
        self.windows_processed = 0
        self.last_run: datetime | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def run_once(self, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        done = self.engine.process_pending(
            self.factory, now, self.settings.window_grace_seconds, lock=WRITE_LOCK
        )
        self.windows_processed += done
        self.last_run = now
        if time.monotonic() - self._last_purge >= self.settings.purge_interval_seconds:
            self._last_purge = time.monotonic()
            with WRITE_LOCK:
                purged = purge_expired(
                    self.factory,
                    now,
                    raw_hours=self.settings.raw_retention_hours,
                    stats_days=self.settings.stats_retention_days,
                )
            if any(purged.values()):
                log.info("retention purge", extra=purged)
        return done

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.run_once)
            except Exception:
                log.exception("detection worker iteration failed; continuing")
            await asyncio.sleep(self.settings.worker_interval_seconds)

    def start(self) -> None:
        if not self.running:
            self._task = asyncio.create_task(self._run(), name="detection-worker")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
