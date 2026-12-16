"""Ingestion: parsed lines -> exact window counts + a bounded raw sample (ADR 0002).

Every line updates `window_stats` (exact totals). Raw lines are stored only while the window has
free sample slots. Error and warning lines may use every slot; INFO/DEBUG lines may only use the
first half, so at least half the slots are always left for errors.

Lines that arrive late for a window the detector already scored are counted, but that window is
not re-scored.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from event_watchdog.core.db import WRITE_LOCK
from event_watchdog.ingest.latency import add_to_hist, percentile_from_hist
from event_watchdog.ingest.parser import ParsedLine, ParseResult, parse_lines
from event_watchdog.ingest.signature import error_signature
from event_watchdog.models import ErrorSignature, LogEvent, WindowStat


@dataclass(slots=True)
class IngestResult:
    accepted: int = 0
    malformed: int = 0
    malformed_examples: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    windows: int = 0
    sampled: int = 0
    dropped: int = 0

    def merge(self, other: "IngestResult") -> None:
        self.accepted += other.accepted
        self.malformed += other.malformed
        room = 5 - len(self.malformed_examples)
        self.malformed_examples.extend(other.malformed_examples[: max(room, 0)])
        self.services = sorted(set(self.services) | set(other.services))
        self.windows += other.windows
        self.sampled += other.sampled
        self.dropped += other.dropped


def window_start_for(ts: datetime, window_seconds: int) -> datetime:
    epoch = math.floor(ts.timestamp())
    return datetime.fromtimestamp(epoch - epoch % window_seconds, UTC)


def _sample_priority(event: ParsedLine) -> int:
    return 0 if event.is_error else 1 if event.is_warning else 2


def _update_signatures(
    session: Session, stat: WindowStat, events: Sequence[ParsedLine], novelty_seconds: int
) -> dict[int, str]:
    """Upsert error signatures.

    `new_signatures` counts signatures never seen before (only in the window they first appear).
    `novel_errors` counts error lines whose signature was first seen within `novelty_seconds`,
    so a new failure mode stays visible for as long as it keeps happening.
    """
    sig_by_event: dict[int, str] = {}
    counts: Counter[str] = Counter()
    first: dict[str, datetime] = {}
    last: dict[str, datetime] = {}
    for idx, ev in enumerate(events):
        if not ev.is_error:
            continue
        sig = error_signature(ev.message)
        sig_by_event[idx] = sig
        counts[sig] += 1
        first[sig] = min(first.get(sig, ev.ts), ev.ts)
        last[sig] = max(last.get(sig, ev.ts), ev.ts)

    first_seen_by_sig: dict[str, datetime] = {}
    for sig, n in counts.items():
        row = session.scalar(
            select(ErrorSignature).where(
                ErrorSignature.service == stat.service, ErrorSignature.signature == sig
            )
        )
        if row is None:
            session.add(
                ErrorSignature(
                    service=stat.service,
                    signature=sig,
                    first_seen=first[sig],
                    last_seen=last[sig],
                    count=n,
                )
            )
            stat.new_signatures += 1
            first_seen_by_sig[sig] = first[sig]
        else:
            row.count += n
            row.first_seen = min(row.first_seen, first[sig])
            row.last_seen = max(row.last_seen, last[sig])
            first_seen_by_sig[sig] = row.first_seen

    for idx, sig in sig_by_event.items():
        if (events[idx].ts - first_seen_by_sig[sig]).total_seconds() <= novelty_seconds:
            stat.novel_errors += 1
    return sig_by_event


def ingest_events(
    session: Session,
    events: Iterable[ParsedLine],
    *,
    window_seconds: int,
    sample_per_window: int,
    novelty_seconds: int = 600,
) -> IngestResult:
    """Aggregate parsed events into window_stats and the raw sample. Caller commits."""
    groups: dict[tuple[str, datetime], list[ParsedLine]] = defaultdict(list)
    for ev in events:
        groups[(ev.service, window_start_for(ev.ts, window_seconds))].append(ev)

    result = IngestResult()
    info_cap = math.ceil(sample_per_window / 2)

    # Sorted so a signature's first window is processed first.
    for service, wstart in sorted(groups):
        evs = sorted(groups[(service, wstart)], key=lambda e: e.ts)
        stat = session.scalar(
            select(WindowStat).where(
                WindowStat.service == service,
                WindowStat.window_start == wstart,
                WindowStat.window_seconds == window_seconds,
            )
        )
        if stat is None:
            stat = WindowStat(
                service=service,
                window_start=wstart,
                window_seconds=window_seconds,
                total=0,
                errors=0,
                warnings=0,
                new_signatures=0,
                novel_errors=0,
                flagged=False,
                processed=False,
                sampled_lines=0,
                dropped_lines=0,
            )
            session.add(stat)

        stat.total += len(evs)
        stat.errors += sum(1 for e in evs if e.is_error)
        stat.warnings += sum(1 for e in evs if e.is_warning)

        latencies = [e.latency_ms for e in evs if e.latency_ms is not None]
        if latencies:
            stat.latency_hist = add_to_hist(stat.latency_hist or [], latencies)
            stat.p95_latency_ms = percentile_from_hist(stat.latency_hist)

        sig_by_event = _update_signatures(session, stat, evs, novelty_seconds)

        order = sorted(range(len(evs)), key=lambda i: (_sample_priority(evs[i]), evs[i].ts))
        for i in order:
            ev = evs[i]
            has_room = stat.sampled_lines < sample_per_window
            if has_room and (ev.is_error or ev.is_warning or stat.sampled_lines < info_cap):
                session.add(
                    LogEvent(
                        ts=ev.ts,
                        service=ev.service,
                        level=ev.level,
                        message=ev.message,
                        signature=sig_by_event.get(i),
                        request_id=ev.request_id,
                        latency_ms=ev.latency_ms,
                        raw=ev.raw,
                    )
                )
                stat.sampled_lines += 1
                result.sampled += 1
            else:
                stat.dropped_lines += 1
                result.dropped += 1

    result.accepted = sum(len(v) for v in groups.values())
    result.services = sorted({svc for svc, _ in groups})
    result.windows = len(groups)
    return result


def ingest_lines(
    factory: sessionmaker[Session],
    lines: Iterable[str],
    *,
    window_seconds: int,
    sample_per_window: int,
    novelty_seconds: int = 600,
) -> IngestResult:
    """Parse and ingest one batch in a single transaction."""
    parsed: ParseResult = parse_lines(lines)
    with WRITE_LOCK, factory() as session:
        try:
            result = ingest_events(
                session,
                parsed.events,
                window_seconds=window_seconds,
                sample_per_window=sample_per_window,
                novelty_seconds=novelty_seconds,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
    result.malformed = parsed.malformed
    result.malformed_examples = parsed.malformed_examples
    return result
