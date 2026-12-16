# Architecture

Event Watchdog is one FastAPI process with a background asyncio worker and a SQLite database. Logs flow in through the API, are parsed and aggregated into per-service time windows, scored by two detectors, turned into deduplicated alerts, and delivered as signed webhooks. The same API backs the dashboard.

## Data flow

```mermaid
flowchart LR
    GEN[Log generator<br/>fast / live / backfill] -->|NDJSON or text| INGEST
    UP[File upload] --> INGEST
    INGEST[Ingestion API<br/>POST /api/v1/logs] --> PARSE[Parsers<br/>JSON lines + plain text]
    PARSE --> EV[(log_events)]
    PARSE --> AGG[Aggregator<br/>per service per window]
    AGG --> WS[(window_stats)]
    WS --> DET[Detection worker<br/>rolling stats + Isolation Forest]
    DET --> AN[(anomalies)]
    AN --> ALERT[Alert engine<br/>N consecutive, dedupe, cooldown, severity]
    ALERT --> AL[(alerts)]
    ALERT --> EXP[Explainer<br/>template, optional LLM]
    ALERT --> HOOK[Webhook dispatcher<br/>HMAC, retries, idempotency]
    HOOK -->|POST| SINK[Simulated sink<br/>/api/v1/sim/webhook-sink]
    HOOK --> DL[(webhook_deliveries)]
    WS & AL & DL --> API[JSON API v1]
    API --> DASH[Dashboard<br/>Jinja2 + HTMX + Chart.js]
    EVAL[Evaluation harness] -.->|same pipeline, fixed seed| DET
    EVAL --> ER[(eval_runs)]
```

## Components

| Component | Package | Responsibility |
|---|---|---|
| Generator | `event_watchdog.generator` | Synthetic logs for 5 services (gateway, checkout, payments, auth, inventory) with a daily traffic pattern, labeled incidents and benign noise. Modes: `fast` (deterministic, seeded), `live` (real time to the API), `backfill` (preloads history). Writes a ground-truth file. |
| Ingestion and parsers | `event_watchdog.ingest` | Parse JSON-lines and `timestamp level service message` text. Malformed lines are counted and reported, never fatal. Batch limit of 5000 lines. |
| Aggregator | `event_watchdog.ingest` | Roll parsed events into `window_stats` per service per window: total, errors, warnings, p95 latency, new error signatures. Window size is a setting (60 s default, 5 s in demo). |
| Detection worker | `event_watchdog.detection` | Asyncio task. Scores each newly completed window with the statistical detector and the Isolation Forest, applies the persistence rule, writes `anomalies`. Also runs the retention purge every 10 minutes. See ADR 0003 and ADR 0002. |
| Alert engine | `event_watchdog.alerting` | Opens, dedupes, escalates and resolves alerts. See ADR 0004. |
| Webhook dispatcher and sink | `event_watchdog.alerting` | Signed delivery with retries and a delivery log, plus a built-in receiver with failure injection. See ADR 0005. |
| Explainer | `event_watchdog.explain` | Plain-English summary per alert from a deterministic template. Optional LLM mode. See ADR 0006. |
| API | `event_watchdog.api` | FastAPI routers under `/api/v1`, plus `/healthz` and `/readyz`. OpenAPI at `/docs`. See [api.md](api.md). |
| Dashboard | `event_watchdog.dashboard` | Server-rendered pages polling the API with HTMX: overview, service detail, alerts, controls, evaluation. |
| Evaluation | `event_watchdog.evaluation` | Runs the generator in fast mode with a fixed seed through the full pipeline and the fixed-threshold baseline, then scores both against ground truth. |

## Key design choices

- **Error ratio, not error count.** Detection runs on errors per request so traffic changes alone never alert.
- **Each service against its own normal.** Baselines are per service and exclude flagged windows, so a long incident never becomes the new normal.
- **The ML model decides, the LLM only explains.** Detection is statistics plus Isolation Forest. An LLM, if enabled, only phrases facts already in the alert.
- **Bounded storage.** Exact counts go to `window_stats` and are kept 30 days. Raw lines are a capped sample (20 per service per window, errors first) kept 24 hours. Alerts copy their own evidence. See ADR 0002.
- **Alerts don't flap.** Separate open and resolve levels, plus 5 healthy windows to resolve. See ADR 0004.
- **One process, local only.** No broker, no cloud. SQLite through SQLAlchemy keeps Postgres a config change.

## Decisions
- [ADR 0001: Log source](adr/0001-log-source.md)
- [ADR 0002: Database](adr/0002-database.md)
- [ADR 0003: Layered detection](adr/0003-layered-detection.md)
- [ADR 0004: Alert engine](adr/0004-alert-engine.md)
- [ADR 0005: Simulated webhook](adr/0005-simulated-webhook.md)
- [ADR 0006: Optional LLM explainer](adr/0006-llm-explainer.md)
