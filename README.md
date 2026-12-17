# Event Watchdog

Intelligent Observability & Event Watchdog: parses application logs, detects error spikes with statistics and machine learning, fires signed webhook alerts, and visualizes service health trends.

> Work in progress. The full README arrives at the end of the build.

## Quickstart (current state)

```bash
uv sync
uv run watchdog dev        # http://127.0.0.1:8000/docs
uv run watchdog generate   # 24h of labeled synthetic logs -> data/generated/
uv run watchdog eval       # scores 5 simulated days -> docs/eval-report.md
uv run pytest
uv run ruff check .
```

Design: [docs/architecture.md](docs/architecture.md), [docs/api.md](docs/api.md), [docs/adr/](docs/adr/).
Audit log of every prompt: [prompts.md](prompts.md).
