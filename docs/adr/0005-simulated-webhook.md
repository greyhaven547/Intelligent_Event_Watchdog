# ADR 0005: Simulated webhook with signing, retries and a delivery log

**Status:** Accepted

## Context
The brief requires a simulated webhook alert when thresholds are breached. It should behave like a real integration (Slack, PagerDuty) without needing an external account.

## Decision
- **Payload:** JSON with alert id, service, severity, reason, opening time, peak and baseline error ratio, and explanation, plus an `idempotency_key` (`alert-{id}`, also sent as an `Idempotency-Key` header) so receivers can drop duplicates.
- **Signing:** `X-Watchdog-Signature: sha256=<hex>`, an HMAC-SHA256 of `<timestamp>.<raw body>` with a shared secret from settings, plus `X-Watchdog-Timestamp` (epoch seconds). The timestamp is signed, so an old request cannot be re-sent with a new time. The sink rejects requests more than 5 minutes old.
- **Delivery:** async HTTP POST with a timeout. Retries with exponential backoff (default 3 attempts) on timeouts, connection errors and 5xx. 4xx is not retried.
- **Delivery log:** every attempt is a `WebhookDelivery` row (attempt number, status code, latency, response snippet, time).
- **Built-in sink:** `POST /api/v1/sim/webhook-sink` verifies the signature (401 if wrong) and records the receipt. A failure mode (`off`, `fail_first`, `always_fail`) can be set from the dashboard so the demo can show a retry.
- The target URL is a setting, so pointing it at a real receiver is a config change. If it is left at the default, `watchdog dev --port N` sends to the built-in sink on port N.

## Alternatives
- **Real Slack or Teams webhook:** needs an account and a secret, and can't simulate failures on demand.
- **Log line only ("would send webhook"):** too thin to demonstrate reliability.

## Consequences
- The full delivery path (signing, retry, idempotency) is demoable and tested with no network outside localhost.
- Delivery runs in the app process, but pending alerts are read from the database, so they are sent after a restart and earlier attempts still count. A crash between sending and recording can send an alert twice; the idempotency key covers that. Message queues are a non-goal.
