# ADR 0004: Alert engine (persistence, dedupe, cooldown, severity)

**Status:** Accepted

## Context
Alerts must be trustworthy. One incident should page once, not every window. Alert fatigue makes on-call engineers ignore real problems.

## Decision
- **Open:** an alert opens from an anomaly (already persistent per ADR 0003) or from a hard error-ratio ceiling breach (safety net, default 50%).
- **Dedupe:** while an alert for a service is open, new anomalies for that service attach to it instead of opening a new one.
- **Cooldown:** after an alert resolves, the same service cannot re-alert at the same or lower severity until a cooldown passes (`WATCHDOG_ALERT_COOLDOWN_SECONDS`, default 600; scaled to 60 in demo mode).
- **Severity override:** a new incident inside the cooldown **does** alert if its severity is higher than the alert that just resolved (for example `warning` resolved, then `critical`). Severity is never suppressed downward into silence.
- **Resolve with hysteresis (no flapping):** an alert resolves only after **M consecutive healthy windows** (`WATCHDOG_RESOLVE_WINDOWS`, default 5). A window counts as healthy only if it is not flagged **and** its error ratio is below a lower exit level (baseline + half the distance to the trigger level). The trigger and exit levels differ, so an error ratio hovering at the threshold cannot open and close alerts repeatedly. A flagged window during the healthy streak resets the count and keeps the same alert open.
- **Severity:** `critical`, `high` or `warning`, computed from peak error ratio, duration, and whether `gateway` (user-facing) is affected. Severity can escalate while an alert is open; escalation does not re-send the webhook in the MVP.
- Each alert stores its anomaly links, sample error lines and an explanation (ADR 0006).

### Details
- **Severity rule:** start at `warning`; `high` from a 10% peak error ratio, `critical` from 25%. Raise one step if the service is `gateway` or the breach lasted 15 windows or more.
- **Ceiling rule:** needs at least 5 requests and 5 errors in the window, sustained for 10 s. That is one 60 s window, or two consecutive 5 s demo windows, so a short blip cannot alert. An alert opened only by the ceiling has no anomaly row.
- **Exit level without a baseline** (warm-up or low traffic): half the ceiling.
- **Window times, not wall-clock times:** `opened_at`, `resolved_at` and the cooldown use window times, so replaying the same logs gives the same alerts.

## Alternatives
- **Alert on every anomaly:** simple, but floods the receiver.
- **Cross-service correlation (for example group checkout errors under a payments outage):** valuable, but deferred to v2. The MVP alerts per service.

## Consequences
- One incident gives one alert, two separated incidents give two. Both are tested.
- Tested: a ratio oscillating around the threshold yields one alert, not many; a more severe incident inside the cooldown re-alerts; an equal or lower severity one does not.
- A real second incident of equal or lower severity inside the cooldown is suppressed. This is a known trade-off and is visible in evaluation.
- Resolution is delayed by M windows after recovery (about 5 minutes at 60 s windows). That is intended: a slow "resolved" is cheaper than a flapping one.
- A small lasting rise that is never flagged (under 2 points) joins the rolling baseline and becomes the new normal, so an open alert can resolve at that level.
- A service that stops logging produces no windows, so its open alert stays open.
- Windows with fewer than 5 requests are not scored and break a run of flagged windows. With 5 s demo windows, a low-traffic service can miss an incident, so demo mode generates 10x the log volume (`WATCHDOG_DEMO_GENERATOR_RATE_SCALE`).
