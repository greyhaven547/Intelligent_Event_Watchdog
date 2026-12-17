---
marp: true
title: Event Watchdog
description: Intelligent Observability and Event Watchdog, 2026 Graduate Vibe Coding Challenge
lang: en
paginate: true
style: |
  section {
    font-family: "Segoe UI", Helvetica, Arial, sans-serif;
    font-size: 25px;
    line-height: 1.45;
    color: #15181d;
    background: #ffffff;
    padding: 56px 72px;
    place-content: start stretch;
  }
  h1 { font-size: 40px; line-height: 1.2; color: #15181d; margin: 0 0 28px; }
  h2 { font-size: 25px; color: #15181d; margin: 0 0 8px; }
  strong { color: inherit; }
  td strong { color: #1d4ed8; }
  p, ul, ol { margin: 0 0 18px; }
  li { margin: 0 0 10px; }
  table { font-size: 24px; width: 100%; display: table; margin: 0 0 20px; }
  th, td { border: 0 solid #d5d9e0 !important; border-bottom-width: 1px !important; padding: 8px 14px 8px 0 !important; background: #ffffff; }
  th { color: #4b5563; font-weight: 600; text-align: left; }
  section::after { color: #4b5563; font-size: 16px; }
  section.title { place-content: center start; }
  section.title h1 { font-size: 64px; margin-bottom: 16px; }
  section.title p { font-size: 28px; max-width: 900px; }
  .muted { color: #4b5563; font-size: 20px; }
  .cols { display: grid; grid-template-columns: 1fr 1fr; gap: 56px; }
  .shot { display: grid; grid-template-columns: 370px 1fr; gap: 40px; align-items: start; }
  .shot img { width: 100%; border-radius: 6px; }
  .shot ol, .shot ul { padding-left: 26px; }
  .steps { display: grid; grid-template-columns: 1fr 540px; gap: 40px; align-items: start; }
  .steps ol { padding-left: 26px; }
  .steps img { width: 100%; }
---

<!-- _class: title -->
<!-- _paginate: false -->

# Event Watchdog

It reads application logs, notices when a service starts failing, and sends one alert that explains what changed.

<p class="muted">Project 3: Intelligent Observability and Event Watchdog<br>2026 Graduate Vibe Coding Challenge</p>

---

# A fixed alert rule turns 40 incidents into 1,076 alerts

The common rule "alert when 5% of requests fail" fires again on every bad minute.

![w:1136 Bar chart: 40 real incidents, 466 alerts from the fixed rule when merged, 1,076 alerts unmerged](images/alert-volume.svg)

- One incident produces a stream of alerts, so engineers learn to ignore them.
- One threshold has to fit every service, whatever is normal for each.
- The alert says a line was crossed. It does not say what changed.

<p class="muted">Measured on 4 simulated days. "Merged" keeps one alert per run of back-to-back bad minutes.</p>

<!-- The fixed rule did catch all 40 incidents. The problem is volume, not blindness. -->

---

# Compare each service with its own normal, then wait for proof

<div class="cols">
<div>

**Its own normal.** Each service is judged against its own recent healthy history, not one shared limit.

</div>
<div>

**Proof that it lasts.** Short blips are common, so one bad minute is not enough. An ongoing incident never sends a second alert.

</div>
</div>

![w:1136 Error rate of payments over 15 minutes: small blips stay inside the grey normal range, then the injected incident rises far above it and is marked as an anomaly](images/error-rate.png)

<p class="muted">From the demo: small blips stay inside the grey normal range. The injected incident does not.</p>

---

# Watchdog goes from raw logs to one explained alert

<div class="shot">
<div>

- **Reads** JSON or plain-text logs through an API or file upload
- **Detects** spikes, slow rises and new error types
- **Alerts** once, through a signed webhook
- **Shows** the health of every service on a live dashboard

Runs on one laptop, with no cloud account or API key.

</div>

![Overview page during an injected payments incident](images/overview.png)

</div>

---

# One Python process does all the work

![w:1136 Logs are parsed, counted, checked, turned into alerts and sent as webhooks; SQLite stores the results for the API and dashboard](images/architecture.svg)

<p class="muted">FastAPI, SQLAlchemy, scikit-learn and SQLite. The webhook goes to a built-in test receiver, so nothing leaves the machine.</p>

---

# Two bad minutes open an alert, five good ones close it

<div class="cols">
<div>

## Detection

1. Count errors per service, per minute.
2. Compare the share of errors with that service's normal.
3. Get a second opinion from a machine learning model.
4. Flag the problem only if it lasts two minutes.

</div>
<div>

## Alerting

1. Open one alert and set its severity.
2. Add further bad minutes to the same alert.
3. Send a signed webhook, trying up to three times.
4. Close after five healthy minutes, then pause before alerting again.

</div>
</div>

<p class="muted">The demo uses 5-second windows instead of minutes, and needs three bad ones.</p>

<!-- An error rate of 50% or more is a safety net: it can open an alert without the detector. More traffic alone never opens one. -->

---

# Demo: break payments and watch the alert arrive

<div class="steps">
<div>

1. Run `uv run watchdog demo` and wait a minute.
2. On Controls, make the webhook fail its first attempt.
3. Inject an error spike into `payments`.
4. Open the alert. In five runs it arrived after 8 to 20 seconds.

</div>

![Webhook delivery log: attempt 1 failed with HTTP 500, attempt 2 was delivered](images/alert-webhook.png)

</div>

![w:1136 Alert for payments: critical, peak error rate 29.8% against a normal of 0.8%, with a plain-English explanation](images/alert-summary.png)

---

# It caught all 40 incidents with a fifth of the alerts

| | Watchdog | Fixed 5% rule, merged | Fixed 5% rule |
|---|---|---|---|
| Incidents caught | **40 of 40** | 40 of 40 | 40 of 40 |
| Alerts sent | **95** | 466 | 1,076 |
| Share of alerts that were correct | **50.5%** | 22.1% | 64.5% |
| False alerts from harmless noise | **0** | 12 | 12 |
| Average time to the first correct alert | **172 s** | 119 s | 115 s |

It is slower, and about half of its alerts are still false.

<p class="muted">4 simulated days, random seeds not used during development. "Merged" keeps one alert per run of bad minutes; the unmerged rule counts every bad minute of an incident as another correct alert. Simulated logs do not predict results on real traffic.</p>

<!-- A fifth: 95 against 466 for the merged rule. Source: docs/eval-report.md, check runs, seeds 1 to 4. Reproduce with: uv run watchdog eval -->

---

# AI finds the problem, but never writes the facts

<div class="cols">
<div>

## Where AI is used

- **In the product:** an Isolation Forest, a model that learns what normal looks like and spots outliers.
- **In the build:** Claude Code wrote the code, tests, docs and this deck.

</div>
<div>

## Where it is not

- **Explanations** come from a template that uses only the alert's own data.
- **No language model** decides whether to alert.
- **The model does not decide freely:** it only counts when errors are also up or new.

</div>
</div>

The model agreed on 43 of 48 correct alerts, but all 15 alerts it raised alone were false. The statistics do most of the work.

<!-- Same check runs: seeds 1 to 4. An optional LLM explainer is designed in ADR 0006 but not built. -->

---

# I set the direction, Claude Code did the engineering

<div class="cols">
<div>

## The working agreement

- Plan first, then small changes
- Six design records, written before the code
- Tests are never weakened to pass
- Every figure comes from a real run
- Prompts are logged with their outcomes

</div>
<div>

## Where I corrected the agent

- **Storage:** its design still let the database grow without limit. I had it cap the raw logs and keep the counts separately.
- **Method:** one huge command failed and nothing was built. I ordered small edits, file by file, with tests after each group.
- **Priority:** old data looked healthy after the laptop slept. I had that fixed before any new pages.

</div>
</div>

<p class="muted">The full record is in prompts.md.</p>

<!-- Entries 4, 9 and 13 in prompts.md. The agent found and reported the sleep problem; the architect decided the order. -->

---

# The build has taken about 9.5 of the 16 hours allowed

![w:1136 Timeline of the build in working hours, from design to final audit, with three grey waiting periods](images/timeline.svg)

<p class="muted">Over the 4 to 6 hour goal, within the limit. Grey: almost no activity in the session, but still counted. The overnight break and a 2-hour break on day one are not counted. Each bar includes my review and replies.</p>

---

# Next: cut the false alerts, then try real logs

| Bad minutes needed | False alerts | Incidents caught | Average delay |
|---|---|---|---|
| **2 (today)** | 47 of 95 | 40 of 40 | 172 s |
| 3 | 3 of 51 | 40 of 40 | 253 s |

We chose the faster setting. Before changing it, the result needs checking on new data.

**Kept simple on purpose:** SQLite, one process and no login. That makes setup one command, but limits traffic and rules out public hosting as it is.

**Also next**

- Test on real logs, which are messier than simulated ones
- Group related alerts, such as checkout errors caused by a payments outage
- Reconsider how much the machine learning model counts on its own
