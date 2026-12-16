# CLAUDE.md — Working Agreement

Project: **Event Watchdog**, Project 3 (Intelligent Observability & Event Watchdog) of the 2026 Graduate Vibe Coding Challenge.
Roles: the human is the **architect**, Claude Code is the **engineer**. The human never edits code by hand; every change, including typos, goes through the agent.

## Goal
A Python, API-first service that parses application logs, detects error spikes and anomalies with statistics plus machine learning, fires a simulated signed webhook when thresholds are breached, and visualizes service health trends on a dashboard. MVP in 4 to 6 hours, hard maximum 16 hours.

## Stack
- Python 3.13, managed with **uv**. Every command runs as `uv run ...` (for example `uv run watchdog dev`, `uv run pytest`, `uv run ruff check .`). No Makefile.
- **FastAPI** + **Pydantic v2** + **pydantic-settings**
- **SQLAlchemy 2.0** on **SQLite**, written so Postgres is a connection-string swap (no SQLite-only SQL)
- **scikit-learn** (Isolation Forest), plus numpy
- Dashboard: **Jinja2 + HTMX + Chart.js + Tailwind via CDN**. No Node build step.
- Tests: **pytest**. Lint and format: **ruff**.
- Must work on Windows, macOS and Linux (use `pathlib`, no shell-specific scripts).
- Code lives in `src/event_watchdog/` (not `watchdog`, which would clash with the PyPI `watchdog` library). The CLI command is still `watchdog`.
- Before finishing a code change: `uv run ruff format .`, `uv run ruff check .`, `uv run pytest` must all pass.

## Rules for the agent
1. **Plan first.** For any non-trivial change, post a short plan and wait for the architect's "go".
2. **Small diffs.** One concern per change.
3. **Tests are the contract.** Never weaken or delete a test to make it pass. Fix the code, or explain why the test is wrong and get approval.
4. **New dependencies need a reason.** State why in one line.
5. **Stay in scope.** Only touch what the current prompt names.
6. **Docs follow behavior.** Update README and docs/ when behavior changes.
7. **No invented numbers.** Every figure in docs, README or the deck must come from a real run.
8. **No secrets in git.** Config comes from `.env` (gitignored); `.env.example` documents keys.
9. **Do not push** to any remote unless the architect asks.

## Turn protocol
- **Audit log:** at the start of every turn, append the architect's prompt verbatim to `prompts.md` (number, timestamp, prompt, one-line outcome filled in at the end of the turn). Short replies like "go" count.
- **Timer:** start time is stored as epoch seconds in `.timer_start` (gitignored). At the end of every response, read the real clock and report `Elapsed Time: H:MM`.

## Non-goals
Authentication, multi-tenancy, Kubernetes, Kafka or other message brokers, cloud deployment. Everything runs locally; no cloud accounts or resources.
