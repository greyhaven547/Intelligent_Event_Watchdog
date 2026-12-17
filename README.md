# Event Watchdog

Event Watchdog reads application logs, learns what normal looks like for each service, and sends one signed webhook alert when a service starts failing.

**The problem:** a fixed rule such as "alert at 5% errors" fires on every bad minute. On-call engineers get a flood of alerts for one incident and learn to ignore them. Event Watchdog compares each service with its own recent history, waits for the problem to persist, and opens a single alert that explains what changed.

It runs entirely on your machine: Python, FastAPI and SQLite, with no cloud account or API key.

![Overview page: four services are healthy and payments is critical, with one open alert](docs/images/overview.png)

**Contents:** [Results](#results) · [Quickstart](#quickstart) · [Screenshots](#screenshots) · [Architecture](#architecture) · [Detection](#how-detection-works) · [Alerting](#how-alerting-works) · [API](#api) · [Trade-offs](#trade-offs-and-non-goals) · [How it was built](#how-this-was-built) · [Future work](#future-work)

| The brief asks for | Where to find it |
|---|---|
| Parse application logs | JSON and plain text, through the [API or file upload](#api) |
| Detect error spikes using AI logic | [Statistics plus an Isolation Forest](#how-detection-works) |
| Trigger a simulated webhook alert | [Signed, retried and logged](#how-alerting-works), sent to a built-in receiver |
| Visualize health trends | [Dashboard](#screenshots) with live charts per service |
| Python, API-first, free database | FastAPI and SQLite; the dashboard is an extra layer on the same app |

## Results

Four simulated days with 40 injected incidents, using random seeds that were not used while building the detector:

| | Event Watchdog | Fixed 5% threshold | Fixed 5%, merged |
|---|---|---|---|
| Incidents caught | 40 of 40 | 40 of 40 | 40 of 40 |
| Alerts sent | **95** | 1,076 | 466 |
| Precision (share of alerts that are correct) | 50.5% | 64.5% | 22.1% |
| False alerts from harmless noise | 0 | 12 | 12 |
| Average delay to the first correct alert | 172 s | 115 s | 119 s |

"Merged" keeps one alert per run of back-to-back bad minutes, which is the fairer comparison. The unmerged rule has higher precision because it counts every bad minute of an incident as another correct alert.

- **Better:** it caught every incident with about a fifth of the alerts the merged rule sent.
- **Worse:** it was 57 s slower on average, and about half of its alerts were still false.
- **Caution:** the logs are simulated, so these numbers do not predict results on real traffic.

Full method, per-incident results and limits: [docs/eval-report.md](docs/eval-report.md).

## Quickstart

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which also installs Python 3.13 if it is missing. The dashboard loads its styles and charts from a CDN, so the browser needs internet access.

```bash
git clone https://github.com/greyhaven547/Intelligent_Event_Watchdog.git
cd Intelligent_Event_Watchdog
uv sync
uv run watchdog demo
```

Expected output:

```
Dashboard:  http://127.0.0.1:8000
Controls:   http://127.0.0.1:8000/controls  (inject an incident)
Loading 30 minutes of simulated history, then live logs in 5 s windows.
Wait about a minute before injecting an incident: the detector scores the history first.
Stop with Ctrl+C.
```

Then try this:

1. Open the dashboard and wait about a minute. Five services should be listed.
2. On **Controls**, set the webhook receiver to fail the first attempt, then inject an error spike into `payments`.
3. Watch **Alerts**. In four test runs the alert opened 14 to 20 s after the incident started. A warning or two may already be listed: those are false alerts from the simulated history.
4. Open the alert to see the explanation, sample errors, and the webhook failing once and then succeeding.

The demo uses its own database, `data/demo.db`, and **recreates it at every start**. If port 8000 is taken, add `--port 8001`.

To reproduce the results (about 5.5 minutes on our laptop):

```bash
uv run watchdog eval
```

<details>
<summary>Expected output (the numbers should be the same on every run)</summary>

```
evaluating seed 42 plus check seeds [1, 2, 3, 4]; this takes a few minutes
seed 42                                          watchdog      fixed     merged
Alerts sent                                            19        272        130
Correct alerts                                         12        166         28
False alerts                                            7        106        102
False alerts from harmless noise                        0          1          1
Precision (share of alerts that are correct)        63.2%      61.0%      21.5%
Incidents caught                                 10 of 10   10 of 10   10 of 10
Recall (share of incidents caught)                 100.0%     100.0%     100.0%
Average delay to the first correct alert            182 s      110 s      110 s
Longest delay                                       433 s      341 s      341 s
wrote docs/eval-report.md
wrote docs/eval-results.json
saved as evaluation run 1
```

</details>

On Windows the paths show backslashes, and the run number goes up each time. The demo's Evaluation page shows the latest `docs/eval-results.json` from when the demo started.

Other commands:

| Command | What it does |
|---|---|
| `uv run watchdog dev` | Runs the service with normal settings (60 s windows) and no simulated logs, ready for your own |
| `uv run watchdog generate` | Writes 24 hours of labeled simulated logs to `data/generated/` |
| `uv run watchdog deck` | Exports the [slides](deck/watchdog-deck.md) to `deck/watchdog-deck.pdf` (needs Node.js 18 or newer and Chrome, Edge or Firefox) |
| `uv run pytest` | Runs the tests |
| `uv run ruff check .` | Runs the linter |

Settings are environment variables or a `.env` file; [.env.example](.env.example) lists them.

## Screenshots

All taken from `uv run watchdog demo` during an injected `payments` incident.

**The alert** explains what happened, shows the evidence, and logs each webhook attempt:

![Alert page: explanation, anomaly evidence, and a webhook that failed once and was then delivered](docs/images/alert.png)

**The service page** shows the error rate leaving its normal range:

![Service page: the payments error rate jumps from its normal range to almost 30% and is marked as an anomaly](docs/images/service.png)

<details>
<summary>The evaluation page</summary>

![Evaluation page: Event Watchdog compared with a fixed 5% threshold](docs/images/evaluation.png)

</details>

## Architecture

One FastAPI process with a background worker and a SQLite database. The dashboard and the API are served by the same app.

```mermaid
flowchart LR
    LOGS[Logs<br/>API, file upload or generator] --> PARSE[Parse<br/>JSON or plain text]
    PARSE --> WIN[Count per service<br/>and time window]
    WIN --> DET[Detect<br/>statistics + Isolation Forest]
    DET --> ALERT[Alert engine<br/>dedupe, severity, cooldown]
    ALERT --> HOOK[Signed webhook<br/>with retries]
    HOOK --> SINK[Built-in test receiver]
    WIN & ALERT & HOOK --> DB[(SQLite)]
    DB --> UI[JSON API and dashboard]
```

The detailed diagram and component list are in [docs/architecture.md](docs/architecture.md). Each main decision has a short record with the alternatives considered:

- [0001: Simulated logs with labeled incidents](docs/adr/0001-log-source.md)
- [0002: SQLite and bounded storage](docs/adr/0002-database.md)
- [0003: Layered detection](docs/adr/0003-layered-detection.md)
- [0004: Alert engine](docs/adr/0004-alert-engine.md)
- [0005: Simulated webhook](docs/adr/0005-simulated-webhook.md)
- [0006: Optional LLM explainer](docs/adr/0006-llm-explainer.md) (the LLM mode is not built)

## How detection works

1. **Count.** Logs are grouped per service into 60-second windows (5 seconds in the demo). Detection looks at the share of lines that are errors, so a busy hour alone does not cause an alert.
2. **Compare with normal.** A statistical check looks for three things: a sudden jump, a slow rise, and error types not seen before. "Normal" comes from that service's recent healthy windows, so a long incident does not become the new normal.
3. **Second opinion.** An Isolation Forest, a machine learning model that finds unusual data points, looks at errors, traffic and latency together. It only counts if errors are also up or new.
4. **Wait for proof.** Two bad windows in a row are needed, or three in the demo because 5-second windows are noisier.

## How alerting works

- **One alert per service.** Further bad windows update the open alert instead of sending another.
- **Severity** is warning, high or critical, based on the peak error rate, how long it lasts, and whether the user-facing gateway is affected.
- **Safety net.** A service at 50% errors or more can trigger an alert without the detector.
- **Resolving** takes five healthy windows in a row, so alerts do not flap. A 10-minute cooldown follows (1 minute in the demo), which only a more severe incident can break.
- **Webhooks** are signed (HMAC-SHA256) and tried up to three times. Every attempt is logged, and a key lets the receiver ignore duplicates.
- **Explanations** are built from a template using only the alert's own data. No LLM is involved.

## API

Interactive docs are at <http://127.0.0.1:8000/docs> while the app runs. The full contract is in [docs/api.md](docs/api.md).

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/logs`, `POST /api/v1/logs/upload` | Send logs as JSON lines or plain text |
| `GET /api/v1/services`, `GET /api/v1/stats` | Current health and trends |
| `GET /api/v1/anomalies` | What the detector flagged |
| `GET /api/v1/alerts`, `GET /api/v1/alerts/{id}` | Alerts, explanations and webhook deliveries |
| `POST /api/v1/sim/incidents` | Inject an incident (needs the simulated log stream) |
| `/api/v1/sim/webhook-sink` | Built-in webhook receiver and its failure modes |
| `GET /api/v1/eval/latest` | Latest evaluation |
| `GET /healthz`, `GET /readyz` | Process and worker status |

With the demo or `watchdog dev` running, upload your own log file with:

```bash
curl -F "file=@app.log" http://127.0.0.1:8000/api/v1/logs/upload
```

Plain-text lines look like `2026-12-16T09:00:01Z ERROR payments Card processor timeout`.

## Trade-offs and non-goals

- **Fewer false alerts or faster alerts.** Requiring three bad windows instead of two cut false alerts from 47 to 3 in the same four days and still caught all 40 incidents, but raised the average delay from 172 s to 253 s. The default is two. The figures for one to four windows are in [ADR 0003](docs/adr/0003-layered-detection.md).
- **The Isolation Forest adds little on its own.** It agreed with the statistics on most correct alerts, but all 15 alerts it raised alone were false.
- **Simulated logs** come with known incidents, so accuracy can be measured, but they are cleaner than real ones.
- **SQLite and one process** keep setup to one command, but limit how much traffic it can take.
- **Raw logs are sampled.** Counts are exact, but only up to 20 lines per service per window are kept, errors first, for 24 hours.
- **Alerts are per service.** One outage that affects two services gives two alerts.

Out of scope on purpose: authentication, multi-tenancy, message brokers, Kubernetes and cloud deployment. Do not expose it to the internet as it is.

## How this was built

A human architect directed an AI engineer (Claude Code) and did not edit the code by hand.

- **Working agreement.** [CLAUDE.md](CLAUDE.md) sets the rules: plan first, small changes, no invented numbers.
- **Decisions first.** The design records above were written before the code and updated as we measured.
- **Tests as the contract.** A failing test means fixing the code, not weakening the test. CI is set up to run the tests and linter on Linux and Windows.
- **Slides.** [The deck](deck/watchdog-deck.pdf) tells the story in 12 slides.
- **Audit log.** [prompts.md](prompts.md) records the architect's prompts and what came of each.

## Future work

- Cut false alerts: confirm three windows on new seeds, and review how much the Isolation Forest should count on its own.
- Test on real logs.
- Group related alerts, such as `checkout` errors caused by a `payments` outage.
- Add the optional LLM explainer, limited to rephrasing facts already in the alert.
- Let an operator accept a lasting change as the new normal.
- Add database migrations and test on Postgres.
