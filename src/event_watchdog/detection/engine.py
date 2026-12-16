"""Detection engine: score completed windows, apply persistence, write anomalies (ADR 0003).

Per window:
  1. Baseline from the service's clean (unflagged) history.
  2. Statistical detector and Isolation Forest both evaluate.
  3. Flagged if stats fires, or the Isolation Forest fires *and* the error ratio or novel errors are
     above baseline (so a pure traffic surge never counts).
  4. After N consecutive flagged windows an Anomaly is written; further flagged windows extend it.
"""

import logging
import math
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from event_watchdog.core.config import Settings
from event_watchdog.detection.base import (
    DetectionContext,
    Detector,
    WindowSnap,
    compute_baseline,
)
from event_watchdog.detection.iforest import IForestConfig, IsolationForestDetector
from event_watchdog.detection.stats import EWMA_SPAN, StatisticalDetector, StatsConfig
from event_watchdog.models import Anomaly, DetectionMethod, ErrorSignature, LogEvent, WindowStat

log = logging.getLogger("event_watchdog.detection")


@dataclass(frozen=True, slots=True)
class DetectionConfig:
    window_seconds: int = 60
    consecutive_windows: int = 2
    min_requests: int = 5
    min_history: int = 10
    baseline_windows: int = 60
    novelty_horizon_seconds: int = 600
    stats: StatsConfig = field(default_factory=StatsConfig)
    iforest: IForestConfig = field(default_factory=IForestConfig)

    @classmethod
    def from_settings(cls, s: Settings) -> "DetectionConfig":
        return cls(
            window_seconds=s.effective_window_seconds,
            consecutive_windows=s.effective_consecutive_windows,
            min_requests=s.min_requests,
            min_history=s.min_history,
            baseline_windows=s.baseline_windows,
            novelty_horizon_seconds=s.novelty_horizon_seconds,
            stats=StatsConfig(
                z_threshold=s.z_threshold,
                ewma_alpha=s.ewma_alpha,
                ewma_threshold=s.ewma_threshold,
                min_delta=s.min_delta,
                min_novel_errors=s.min_novel_errors,
            ),
            iforest=IForestConfig(
                train_windows=s.iforest_train_windows,
                min_train=s.iforest_min_train,
                retrain_every=s.iforest_retrain_every,
                contamination=s.iforest_contamination,
                trees=s.iforest_trees,
            ),
        )


def fixed_threshold_flag(stat: WindowStat, threshold: float, min_requests: int = 5) -> bool:
    """Evaluation baseline only: fire on every window whose error ratio breaches a fixed value."""
    return stat.total >= min_requests and stat.error_ratio >= threshold


@dataclass(slots=True)
class _History:
    clean: deque[WindowSnap]
    recent: deque[WindowSnap]
    last_start: datetime | None = None

    def __init__(self, clean_len: int, recent_len: int) -> None:
        self.clean = deque(maxlen=clean_len)
        self.recent = deque(maxlen=recent_len)
        self.last_start = None


@dataclass(slots=True)
class WindowVerdict:
    flagged: bool
    method: str | None
    score: float
    features: dict
    anomaly: Anomaly | None = None
    baseline: float | None = None  # expected error ratio; None while the window is not scorable
    exit_ratio: float | None = None  # below this, a window counts as recovered (ADR 0004)


class DetectionEngine:
    def __init__(self, cfg: DetectionConfig) -> None:
        self.cfg = cfg
        self.stats = StatisticalDetector(cfg.stats)
        self.iforest: Detector = IsolationForestDetector(cfg.iforest)
        self._clean_len = max(cfg.iforest.train_windows, cfg.baseline_windows)
        self._recent_len = max(EWMA_SPAN, cfg.consecutive_windows)
        self._novelty_warmup = math.ceil(cfg.novelty_horizon_seconds / cfg.window_seconds)
        self._cache: dict[tuple[str, int], _History] = {}
        # Called for every scored window, inside the same transaction (used by the alert engine).
        self.on_window: Callable[[Session, WindowStat, WindowVerdict], object] | None = None

    # History --------------------------------------------------------------------------------
    #
    # Each service's recent and clean history is cached in memory and appended to as windows are
    # scored, instead of re-reading up to 240 rows per window. The cache is (re)loaded from the
    # database on first use, and dropped when a window arrives out of order.

    def _load_history(self, session: Session, stat: WindowStat) -> _History:
        base = select(WindowStat).where(
            WindowStat.service == stat.service,
            WindowStat.window_seconds == stat.window_seconds,
            WindowStat.processed.is_(True),
            WindowStat.window_start < stat.window_start,
        )
        clean = session.scalars(
            base.where(WindowStat.flagged.is_(False))
            .order_by(WindowStat.window_start.desc())
            .limit(self._clean_len)
        ).all()
        recent = session.scalars(
            base.order_by(WindowStat.window_start.desc()).limit(self._recent_len)
        ).all()
        hist = _History(self._clean_len, self._recent_len)
        hist.clean.extend(WindowSnap.of(w) for w in reversed(clean))
        hist.recent.extend(WindowSnap.of(w) for w in reversed(recent))
        hist.last_start = recent[0].window_start if recent else None
        return hist

    def _history_for(self, session: Session, stat: WindowStat) -> tuple[_History, bool]:
        key = (stat.service, stat.window_seconds)
        hist = self._cache.get(key)
        in_order = hist is not None and (
            hist.last_start is None or stat.window_start > hist.last_start
        )
        if not in_order:
            hist = self._load_history(session, stat)
            out_of_order = key in self._cache
            if out_of_order:
                self._cache.pop(key)
                return hist, False
            self._cache[key] = hist
        return hist, True

    def reset_cache(self) -> None:
        self._cache.clear()
        self.iforest.forget()

    # Scoring --------------------------------------------------------------------------------

    def process_window(self, session: Session, stat: WindowStat) -> WindowVerdict:
        """Score one completed window, mark it processed, and write/extend an Anomaly."""
        hist, cached = self._history_for(session, stat)
        clean = list(reversed(hist.clean))  # newest first
        recent = list(reversed(hist.recent))
        verdict = self._score(session, stat, clean, recent)
        if cached:
            snap = WindowSnap.of(stat)
            hist.recent.append(snap)
            if not stat.flagged:
                hist.clean.append(snap)
            hist.last_start = stat.window_start
        return verdict

    def _score(
        self, session: Session, stat: WindowStat, clean: list[WindowSnap], recent: list[WindowSnap]
    ) -> WindowVerdict:
        stat.processed = True
        stat.flagged = False

        if len(clean) < self.cfg.min_history or stat.total < self.cfg.min_requests:
            return WindowVerdict(False, None, 0.0, {"skipped": "warming_up_or_low_volume"})

        baseline = compute_baseline(clean[: self.cfg.baseline_windows], stat.total)
        trigger_delta = max(self.cfg.stats.z_threshold * baseline.sigma, self.cfg.stats.min_delta)
        exit_ratio = baseline.center + trigger_delta / 2  # halfway back to normal
        stat.baseline_error_ratio = float(baseline.center)  # kept for the dashboard's trend chart
        stat.trigger_error_ratio = float(baseline.center + trigger_delta)
        novelty_ready = len(clean) >= self.cfg.min_history + self._novelty_warmup
        ctx = DetectionContext(stat, clean, recent, baseline, novelty_ready)
        s_res = self.stats.evaluate(ctx)
        i_res = self.iforest.evaluate(ctx)

        # Guard: an Isolation Forest flag only counts if errors are actually elevated.
        elevated = stat.error_ratio >= baseline.center + max(
            2 * baseline.sigma, self.cfg.stats.min_delta / 2
        )
        i_counts = i_res.flagged and (elevated or (novelty_ready and stat.novel_errors >= 1))

        features = {**s_res.details, **i_res.details, "total": stat.total,
                    "p95_latency_ms": stat.p95_latency_ms, "iforest_flag": i_res.flagged,
                    "iforest_counted": i_counts}  # fmt: skip
        if not (s_res.flagged or i_counts):
            return WindowVerdict(
                False, None, 0.0, features, baseline=baseline.center, exit_ratio=exit_ratio
            )

        stat.flagged = True
        method = (
            DetectionMethod.BOTH
            if s_res.flagged and i_counts
            else DetectionMethod.STATS
            if s_res.flagged
            else DetectionMethod.IFOREST
        )
        score = max(s_res.score if s_res.flagged else 0.0, i_res.score if i_counts else 0.0)
        verdict = WindowVerdict(
            True, str(method), score, features, baseline=baseline.center, exit_ratio=exit_ratio
        )
        verdict.anomaly = self._persist(session, stat, recent, verdict)
        return verdict

    def _persist(
        self, session: Session, stat: WindowStat, recent: list[WindowSnap], v: WindowVerdict
    ) -> Anomaly | None:
        n = self.cfg.consecutive_windows
        run: list[WindowStat | WindowSnap] = [stat]
        for w in recent:  # newest first; stop at the first unflagged window
            if not w.flagged:
                break
            run.append(w)
        if len(run) < n:
            return None

        ws = timedelta(seconds=stat.window_seconds)
        window_end = stat.window_start + ws
        previous_end = recent[0].window_start + ws if len(run) > 1 else None

        if len(run) > n and previous_end is not None:
            existing = session.scalar(
                select(Anomaly)
                .where(Anomaly.service == stat.service, Anomaly.window_end == previous_end)
                .order_by(Anomaly.id.desc())
            )
            if existing is not None:
                existing.window_end = window_end
                if existing.method != v.method:
                    existing.method = str(DetectionMethod.BOTH)
                # `recent` only holds the last few windows, so count by extension, not len(run).
                windows = int(existing.features.get("windows", n)) + 1
                if v.score >= existing.score:
                    existing.score = v.score
                    existing.features = {**v.features, "windows": windows}
                else:
                    existing.features = {**existing.features, "windows": windows}
                return existing

        first = run[-1]  # oldest window of the consecutive run
        anomaly = Anomaly(
            service=stat.service,
            window_start=first.window_start,
            window_end=window_end,
            score=v.score,
            method=v.method,
            features={**v.features, "windows": len(run)},
        )
        session.add(anomaly)
        session.flush()
        return anomaly

    # Batch processing -----------------------------------------------------------------------

    def process_pending(
        self, factory: sessionmaker[Session], now: datetime, grace_seconds: float = 2.0,
        batch: int = 100, lock=None,
    ) -> int:  # fmt: skip
        """Process every completed, unprocessed window (oldest first). Returns windows done.

        Windows are committed in chunks of `batch`. If a chunk fails, the cache is dropped and
        the chunk is retried one window at a time so a single bad row is skipped, not fatal.
        """
        cutoff = now - timedelta(seconds=self.cfg.window_seconds + grace_seconds)
        done = 0
        while True:
            with factory() as session:
                ids = session.scalars(
                    select(WindowStat.id)
                    .where(
                        WindowStat.processed.is_(False),
                        WindowStat.window_seconds == self.cfg.window_seconds,
                        WindowStat.window_start <= cutoff,
                    )
                    .order_by(WindowStat.window_start, WindowStat.service)
                    .limit(batch)
                ).all()
            if not ids:
                return done
            try:
                done += self._run_chunk(factory, ids, lock)
            except Exception:
                log.exception("chunk failed; retrying window by window")
                self.reset_cache()
                for wid in ids:
                    try:
                        done += self._run_chunk(factory, [wid], lock)
                    except Exception:
                        self.reset_cache()
                        log.exception(
                            "failed to process window; skipping", extra={"window_id": wid}
                        )
                        _mark_processed(factory, wid)

    def _run_chunk(self, factory: sessionmaker[Session], ids: list[int], lock) -> int:
        done = 0
        if lock is not None:
            lock.acquire()
        try:
            with factory() as session:
                for wid in ids:
                    stat = session.get(WindowStat, wid)
                    if stat is not None and not stat.processed:
                        verdict = self.process_window(session, stat)
                        if self.on_window is not None:
                            self.on_window(session, stat, verdict)
                        done += 1
                session.commit()
        finally:
            if lock is not None:
                lock.release()
        return done


def _mark_processed(factory: sessionmaker[Session], wid: int) -> None:
    """Skip a window that could not be scored, so one bad row never blocks the worker."""
    with factory() as session:
        stat = session.get(WindowStat, wid)
        if stat is not None:
            stat.processed = True
            stat.flagged = False
            session.commit()


def purge_expired(
    factory: sessionmaker[Session], now: datetime, *, raw_hours: int, stats_days: int,
    batch: int = 5000,
) -> dict[str, int]:  # fmt: skip
    """Delete raw lines and aggregates past retention, in batches (ADR 0002)."""
    targets = (
        (LogEvent, LogEvent.ts, now - timedelta(hours=raw_hours)),
        (WindowStat, WindowStat.window_start, now - timedelta(days=stats_days)),
        (ErrorSignature, ErrorSignature.last_seen, now - timedelta(days=stats_days)),
    )
    counts: dict[str, int] = {}
    for model, column, cutoff in targets:
        total = 0
        while True:
            with factory() as session:
                ids = session.scalars(select(model.id).where(column < cutoff).limit(batch)).all()
                if not ids:
                    break
                session.execute(delete(model).where(model.id.in_(ids)))
                session.commit()
                total += len(ids)
        counts[model.__tablename__] = total
    return counts
