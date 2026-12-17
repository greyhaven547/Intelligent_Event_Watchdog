# API contract (v1)

Base path `/api/v1`. JSON in and out, UTF-8. Timestamps are ISO 8601 in UTC. Interactive docs at `/docs` (OpenAPI).
Errors use one shape: `{"error": {"code": "string", "message": "string"}}` with no stack traces.

## Ingestion

### `POST /api/v1/logs`
Batch ingest. `Content-Type: application/x-ndjson` (also `application/ndjson`, `application/jsonl`) or `text/plain` (`<timestamp> <LEVEL> <service> <message> [request_id=.. latency_ms=..]`), otherwise `415`. The format is auto-detected per line, so one batch may mix both. Max 5000 non-blank lines and 5 MB, otherwise `413`.

Levels accept common aliases (`WARNING`→`WARN`, `FATAL`→`CRITICAL`, ...). Timestamps without a timezone are treated as UTC; JSON may also give epoch seconds. Service names are `[A-Za-z0-9_.-]`, max 64 chars. Messages over 2000 chars are truncated, not rejected.

JSON line example:
```json
{"ts": "2026-12-16T09:00:01Z", "level": "ERROR", "service": "payments", "message": "Card processor timeout", "request_id": "r-81f2", "latency_ms": 3012}
```
Plain-text example:
```
2026-12-16T09:00:01Z ERROR payments Card processor timeout request_id=r-81f2 latency_ms=3012
```
Response `202`:
```json
{"accepted": 4980, "malformed": 20, "malformed_examples": ["line 17: missing level"], "services": ["checkout", "payments"],
 "windows": 12, "sampled": 240, "dropped": 4740}
```
`malformed_examples` holds at most 5 entries. `windows` is the number of (service, window) pairs touched; `sampled` and `dropped` show the bounded raw sample at work (ADR 0002).

### `POST /api/v1/logs/upload`
`multipart/form-data` with field `file` (`.log`, `.txt`, `.jsonl`, `.ndjson`, max 10 MB, otherwise `415` / `413`). Ingested in batches of 5000 lines; one combined response as above.

## Health and trends

### `GET /api/v1/services`
```json
[{"service": "payments", "status": "critical", "error_ratio": 0.21, "baseline_error_ratio": 0.012,
  "requests_last_window": 840, "open_alert_id": 7, "trend": [0.01, 0.012, 0.09, 0.21]}]
```
`status` is `healthy`, `degraded` (flagged but not yet persistent) or `critical` (open alert). `trend` is the error ratio for the last 30 completed windows. `baseline_error_ratio` is the latest one the detector used.

### `GET /api/v1/stats?service=payments&from=...&to=...`
`service` optional, `from`/`to` default to the last hour. Max 2000 rows.
```json
[{"service": "payments", "window_start": "2026-12-16T09:00:00Z", "window_seconds": 60, "total": 840,
  "errors": 176, "warnings": 12, "error_ratio": 0.2095, "p95_latency_ms": 2980, "new_signatures": 1, "flagged": true}]
```

### `GET /api/v1/anomalies?service=&limit=50`
```json
[{"id": 31, "service": "payments", "window_start": "2026-12-16T09:00:00Z", "window_end": "2026-12-16T09:03:00Z",
  "score": 0.87, "method": "both", "features": {"error_ratio": 0.21, "error_ratio_z": 9.4, "new_signatures": 1}}]
```
`method` is `stats`, `iforest` or `both`. Newest first; `limit` max 200. `features` holds the statistical details (`z`, `ewma_z`, `reasons`: spike/drift/novelty), the Isolation Forest score and its `top_features`, and `windows` (how many consecutive windows the anomaly spans).

## Alerts

### `GET /api/v1/alerts?status=open|resolved&limit=50`
```json
[{"id": 7, "service": "payments", "severity": "high", "status": "open", "reason": "Error ratio 21.0% vs baseline 1.2% for 3 windows",
  "opened_at": "2026-12-16T09:03:00Z", "resolved_at": null, "peak_error_ratio": 0.21, "baseline_error_ratio": 0.012,
  "delivery_status": "delivered"}]
```
`severity` is `warning`, `high` or `critical`; `delivery_status` is `pending`, `delivered` or `failed`. `baseline_error_ratio` is null if there was no baseline yet. Newest first.

### `GET /api/v1/alerts/{id}`
Everything above, plus:
```json
{"anomalies": [/* anomaly objects */],
 "sample_errors": ["2026-12-16T09:01:12Z ERROR payments Card processor timeout ..."],
 "explanation": "payments error ratio peaked at 21.0% (normal is 1.2%) over 3 minutes. ...",
 "deliveries": [{"attempt": 1, "url": "...", "status_code": 500, "latency_ms": 12, "response_snippet": "...", "error": null, "at": "..."},
                {"attempt": 2, "url": "...", "status_code": 200, "latency_ms": 9, "response_snippet": "...", "error": null, "at": "..."}]}
```
`status_code` is null and `error` is set when no response arrived. `anomalies` is empty if only the error ceiling opened the alert.
`404` if not found.

## Simulation (demo and testing)

### `POST /api/v1/sim/webhook-sink`
Built-in webhook receiver. Requires `X-Watchdog-Signature` and `X-Watchdog-Timestamp`. `200 {"received": true, "duplicate": false}` if valid, `401` if the signature is missing, wrong or older than 5 minutes, `400` if the body is not a JSON object with an `idempotency_key`, `500` when the failure mode says to fail.

### `GET /api/v1/sim/webhook-sink`
`{"mode": "off", "receipts": [{"at": "...", "idempotency_key": "alert-7", "payload": {...}}]}`. The last 50 accepted webhooks, newest first, kept in memory only.

### `PUT /api/v1/sim/webhook-sink/mode`
`{"mode": "off" | "fail_first" | "always_fail"}`. Sets the sink failure mode.

### `POST /api/v1/sim/incidents`
Injects an incident into the live generator.
```json
{"service": "payments", "type": "error_spike", "duration_seconds": 60}
```
`type` is one of `error_spike`, `gradual_degradation`, `deploy_regression`, `dependency_timeout`, `new_exception_signature`, or benign noise `error_blip`, `traffic_surge`. `duration_seconds` is 5 to 3600 (default per type). `409` if the live generator is not running (`WATCHDOG_LIVE_GENERATOR=true`), `422` for an unknown service or type.

Response `201`:
```json
{"id": "I003", "kind": "incident", "type": "dependency_timeout", "service": "payments",
 "start": "...", "end": "...", "affected": ["payments", "checkout"]}
```

## Evaluation

### `GET /api/v1/eval/latest`
```json
{"id": 3, "seed": 42, "created_at": "...", "watchdog": {"precision": 0, "recall": 0, "alerts": 0, "mean_delay_s": 0, "false_from_noise": 0},
 "baseline": {"precision": 0, "recall": 0, "alerts": 0, "mean_delay_s": 0, "false_from_noise": 0}}
```
(Zeros are placeholders for the shape. Real values come only from `uv run watchdog eval`.) Both sides also hold `correct_alerts`, `false_alerts`, `incidents`, `caught`, `max_delay_s`, `methods` (detector to [correct, false]) and `delays_s` per incident; `baseline.merged` has the same metrics with back-to-back alerts merged. `config` holds the settings, the injected events and the check-seed results. `404` if no run exists yet.

## Ops
- `GET /healthz`: process is up, `{"status": "ok"}`.
- `GET /readyz`: database reachable and detection worker running (`{"status": "ready", "database": "ok", "worker": "running", "windows_processed": 1234}`), otherwise `503`.

## Data model

| Table | Key columns |
|---|---|
| `log_events` | id, ts, service, level, message, signature, request_id, latency_ms (null), raw. **Bounded sample:** at most `WATCHDOG_SAMPLE_PER_WINDOW` (20) lines per service per window, errors first; deleted after `WATCHDOG_RAW_RETENTION_HOURS` (24). |
| `window_stats` | id, service, window_start, window_seconds, total, errors, warnings, p95_latency_ms (null), latency_hist (JSON bucket counts, mergeable), new_signatures, novel_errors (errors whose signature was first seen within 10 min), flagged, processed (picked up by the detection worker), baseline_error_ratio and trigger_error_ratio (what the detector compared the window with, null if not scored), sampled_lines, dropped_lines. Counts every line, so totals are exact even when raw lines are dropped. Unique on (service, window_start, window_seconds). Kept `WATCHDOG_STATS_RETENTION_DAYS` (30). |
| `error_signatures` | id, service, signature, first_seen, last_seen, count. Unique on (service, signature). Used for new-signature detection. |
| `anomalies` | id, service, window_start, window_end, score, method, features (JSON), alert_id (null) |
| `alerts` | id, service, severity, status, reason, explanation, opened_at, resolved_at, peak_error_ratio, baseline_error_ratio (null), breach_windows, delivery_status, healthy_streak, sample_errors (JSON, up to 10 lines copied at open time so they survive the raw-line purge) |
| `webhook_deliveries` | id, alert_id, url, attempt, status_code (null on timeout), latency_ms, response_snippet, error, at |
| `eval_runs` | id, seed, created_at, config (JSON), watchdog_metrics (JSON), baseline_metrics (JSON) |

Indexes: `window_stats(service, window_start)`, `log_events(ts)` (for the purge), `log_events(service, ts)`, `anomalies(service, window_start)`, `alerts(status, opened_at)`, `webhook_deliveries(alert_id)`.

Retention rules are in [ADR 0002](adr/0002-database.md#retention-bounded-storage).
