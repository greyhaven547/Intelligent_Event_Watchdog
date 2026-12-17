"""Live mode: backfill recent clean history, then stream real-time lines into ingestion.

Runs inside the app as an asyncio task. Lines are rendered as text/JSON and go through the same
parse + ingest path as `POST /api/v1/logs`, so the demo exercises the real pipeline.
"""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from event_watchdog.core.config import Settings
from event_watchdog.generator.engine import LogGenerator
from event_watchdog.generator.incidents import Incident
from event_watchdog.ingest.service import ingest_lines

log = logging.getLogger("event_watchdog.generator.live")

BATCH = 5000
MAX_GAP = timedelta(seconds=60)


def next_start(last: datetime, previous_tick: datetime, now: datetime) -> datetime:
    """Where the next batch starts. After a long pause (laptop sleep) the missed time is skipped,
    otherwise hours of logs would have to be generated before the stream is live again."""
    if now - previous_tick <= MAX_GAP:
        return last
    gap = round((now - previous_tick).total_seconds())
    log.warning("live stream paused; skipping the gap", extra={"gap_seconds": gap})
    return now - timedelta(seconds=1)


class LiveGenerator:
    def __init__(self, factory: sessionmaker[Session], settings: Settings) -> None:
        self.factory = factory
        self.settings = settings
        self.gen = LogGenerator(
            settings.generator_seed, rate_scale=settings.effective_generator_rate_scale
        )
        self._task: asyncio.Task[None] | None = None
        self._last: datetime | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def _ingest(self, lines: list[str]) -> None:
        for i in range(0, len(lines), BATCH):
            ingest_lines(
                self.factory,
                lines[i : i + BATCH],
                window_seconds=self.settings.effective_window_seconds,
                sample_per_window=self.settings.sample_per_window,
                novelty_seconds=self.settings.novelty_horizon_seconds,
            )

    def backfill(self, now: datetime) -> int:
        """Preload clean history so detectors have a baseline at demo start."""
        hours = self.settings.effective_backfill_hours
        if hours <= 0:
            return 0
        start = now - timedelta(hours=hours)
        lines = list(self.gen.generate(start, now, tick_seconds=5.0))
        self._ingest(lines)
        log.info("backfill complete", extra={"lines": len(lines), "hours": hours})
        return len(lines)

    async def _run(self) -> None:
        now = datetime.now(UTC)
        await asyncio.to_thread(self.backfill, now)
        self._last = now
        previous_tick = datetime.now(UTC)  # the backfill itself may take a while; not a gap
        while True:
            await asyncio.sleep(1.0)
            now = datetime.now(UTC)
            start = next_start(self._last, previous_tick, now)
            lines = list(self.gen.generate(start, now, tick_seconds=1.0))
            self._last = previous_tick = now
            try:
                await asyncio.to_thread(self._ingest, lines)
            except Exception:
                log.exception("live ingest failed; continuing")

    def start(self) -> None:
        if not self.running:
            self._task = asyncio.create_task(self._run(), name="live-generator")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def inject(self, type_: str, service: str, duration_s: int | None = None) -> Incident:
        return self.gen.inject(type_, service, datetime.now(UTC), duration_s)
