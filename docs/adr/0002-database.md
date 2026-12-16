# ADR 0002: SQLite via SQLAlchemy

**Status:** Accepted

## Context
The brief requires a free-tier database. The MVP window is 4 to 6 hours, and the app runs locally for a demo and an evaluation.

## Decision
Use SQLite through SQLAlchemy 2.0. The connection string comes from settings (`WATCHDOG_DATABASE_URL`). No SQLite-specific SQL is allowed, so moving to Postgres is a config change.

## Alternatives
- **Postgres:** production-grade and free, but needs Docker or an install, which costs setup time and adds a demo failure point.
- **SQL Server Express:** free, but Windows-centric and heavier.

## Consequences
- Zero setup: the database is a file, created on startup.
- SQLite allows one writer at a time. Fine for one process and one worker. Not suitable for multiple app instances, which is a non-goal.
- Raw lines would grow without limit, so storage is split into two tiers (below).

## Retention (bounded storage)
Counts and raw lines are stored separately and expire on separate schedules:

| Tier | Table | Bound | Default setting |
|---|---|---|---|
| Aggregates | `window_stats` | Every line is counted here before any sampling, so totals are exact. Kept for a long period. | `WATCHDOG_STATS_RETENTION_DAYS=30` |
| Raw sample | `log_events` | **Per window:** at most K lines per service per window. Error and warning lines may use any free slot; INFO/DEBUG lines may only use the first half (ceil(K/2)), so at least half the slots are always left for errors, even when they arrive in a later batch. Within a batch, errors are sampled first. Lines beyond the cap are counted (`dropped_lines`) but not stored. | `WATCHDOG_SAMPLE_PER_WINDOW=20` |
| | | **In time:** raw lines older than the retention period are deleted. | `WATCHDOG_RAW_RETENTION_HOURS=24` |
| Alert evidence | `alerts.sample_errors` | When an alert opens, up to 10 sample error lines are copied into the alert, so alert detail still works after raw lines expire. | fixed at 10 |

- A purge job in the background worker deletes expired rows in batches every 10 minutes.
- Worst case for raw lines is K × services × windows per retention period. With defaults and 60 s windows: 20 × 5 × 1440 = 144,000 rows, a few tens of MB in SQLite. In demo mode (5 s windows) it is 12× higher per hour, which is fine for a demo session.
- Measured on a 24-hour simulated run (seed 42, 438,701 lines, 60 s windows): 72,580 raw rows were kept, under the ceiling, and the sum of `window_stats.total` matched the line count exactly.
- p95 latency is computed from a fixed-bucket histogram stored per window (`latency_hist`), because a p95 cannot be merged across batches but a histogram can. p95 is reported as the upper bound of its bucket.
- Isolation Forest training and new-signature detection use `window_stats` and a signature table, never raw lines, so the purge does not affect detection.
- `error_signatures` (service, signature, first_seen, last_seen, count) stays small because signatures are normalized (numbers, IDs and hex stripped). It follows the aggregate retention period.
