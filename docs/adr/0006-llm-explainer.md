# ADR 0006: Optional LLM explainer with a deterministic template fallback

**Status:** Accepted (LLM mode is a stretch goal)

## Context
On-call engineers need a short, readable summary of each alert. LLMs write good summaries but can invent facts, cost money and need an API key.

## Decision
- **Default:** a deterministic template that builds the explanation only from alert data (service, severity, error ratio vs baseline, duration, detector that fired, top features, sample error signatures).
- **Optional LLM mode:** enabled only if `WATCHDOG_LLM_ENABLED=true` and a key is set. The prompt contains only alert facts, the model is told to say "unknown" instead of guessing, the output is post-checked (mentioned services must exist), and any error, timeout or failed check falls back to the template.
- The LLM never influences detection or alerting.

## Alternatives
- **No explanation:** the alert is just numbers, which is less useful.
- **LLM required:** adds a key, cost and a failure point to the core demo.

## Consequences
- The MVP needs no API keys and runs offline.
- Tests run with the LLM off or a fake provider. No network in tests.
