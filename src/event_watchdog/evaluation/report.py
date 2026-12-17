"""Write evaluation results as JSON, as a Markdown report and as an EvalRun row."""

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from event_watchdog.models import EvalRun

REPORT = "eval-report.md"
RESULTS = "eval-results.json"

ROWS = (
    ("Alerts sent", "alerts", "count"),
    ("Correct alerts", "correct_alerts", "count"),
    ("False alerts", "false_alerts", "count"),
    ("False alerts from harmless noise", "false_from_noise", "count"),
    ("Precision (share of alerts that are correct)", "precision", "share"),
    ("Incidents caught", "caught", "caught"),
    ("Recall (share of incidents caught)", "recall", "share"),
    ("Average delay to the first correct alert", "mean_delay_s", "seconds"),
    ("Longest delay", "max_delay_s", "seconds"),
)


def show(metrics: dict[str, Any], key: str, kind: str) -> str:
    value = metrics[key]
    if value is None:
        return "n/a"
    if kind == "share":
        return f"{value:.1%}"
    if kind == "seconds":
        return f"{value:,.0f} s"
    if kind == "caught":
        return f"{value} of {metrics['incidents']}"
    return f"{value:,}"


def columns(threshold: float) -> list[str]:
    fixed = f"Fixed {threshold:.0%} threshold"
    return ["Metric", "Event Watchdog", fixed, f"{fixed}, merged"]


def comparison(watchdog: dict[str, Any], baseline: dict[str, Any]) -> list[list[str]]:
    """Rows for `columns`. "Merged" keeps one alert per run of back-to-back bad windows."""
    sides = (watchdog, baseline, baseline["merged"])
    return [[label, *(show(m, key, kind) for m in sides)] for label, key, kind in ROWS]


def event_rows(main: dict[str, Any]) -> list[dict[str, Any]]:
    """Every injected incident with the delay of each detector (None = missed)."""
    return [
        {
            "id": e["id"],
            "type": str(e["type"]).replace("_", " "),
            "service": e["service"],
            "watchdog": main["watchdog"]["delays_s"][e["id"]],
            "baseline": main["baseline"]["delays_s"][e["id"]],
        }
        for e in main["events"]
        if e["kind"] == "incident"
    ]


def pooled(results: list[dict[str, Any]], who: str) -> dict[str, Any]:
    """Totals over several seeds. The delay is averaged over incidents, not over seeds."""
    total = _pool([r[who] for r in results])
    if who == "baseline":
        total["merged"] = _pool([r[who]["merged"] for r in results])
    return total


def _pool(runs: list[dict[str, Any]]) -> dict[str, Any]:
    total = {
        k: sum(m[k] for m in runs)
        for k in ("alerts", "correct_alerts", "false_alerts", "false_from_noise", "incidents",
                  "caught")
    }  # fmt: skip
    delays = [d for m in runs for d in m["delays_s"].values() if d is not None]
    methods: dict[str, list[int]] = {}
    for m in runs:
        for name, (correct, false) in m["methods"].items():
            seen = methods.setdefault(name, [0, 0])
            seen[0] += correct
            seen[1] += false
    return {
        **total,
        "methods": methods,
        "precision": total["correct_alerts"] / total["alerts"] if total["alerts"] else None,
        "recall": total["caught"] / total["incidents"] if total["incidents"] else None,
        "mean_delay_s": sum(delays) / len(delays) if delays else None,
        "max_delay_s": max(delays, default=None),
    }


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(r) + " |" for r in lines)


def _comparison_table(watchdog: dict[str, Any], baseline: dict[str, Any], threshold: float) -> str:
    return _table(columns(threshold), comparison(watchdog, baseline))


METHOD_NAMES = {
    "both": "Statistics and Isolation Forest",
    "ceiling": "Error ceiling alone",
    "iforest": "Isolation Forest alone",
    "stats": "Statistics alone",
}


def interpretation(watchdog: dict[str, Any], baseline: dict[str, Any], days: float) -> str:
    """Plain statements computed from the numbers, good and bad alike."""
    merged = baseline["merged"]
    lines = [
        f"**Incidents:** it caught {show(watchdog, 'caught', 'caught')}. The fixed threshold "
        f"caught {show(baseline, 'caught', 'caught')}.",
        f"**False alerts:** {watchdog['false_alerts']} of {watchdog['alerts']} alerts were false, "
        f"about {watchdog['false_alerts'] / days:.1f} per simulated day. "
        f"{watchdog['false_from_noise']} came from the injected noise events. The rest had no "
        "injected cause.",
        f"**Like for like:** merged into one alert per run of bad windows, the fixed threshold "
        f"sent {merged['alerts']:,} alerts at {show(merged, 'precision', 'share')} precision, "
        f"against {watchdog['alerts']:,} at {show(watchdog, 'precision', 'share')}.",
        "**Reading the unmerged column:** the fixed threshold counts every bad minute of an "
        "incident as another correct alert, which raises its precision. Nobody wants that many "
        "alerts for one incident.",
    ]
    if watchdog["mean_delay_s"] is not None and baseline["mean_delay_s"] is not None:
        gap = watchdog["mean_delay_s"] - baseline["mean_delay_s"]
        lines.append(
            f"**Speed:** on average it was {abs(gap):,.0f} s {'slower' if gap > 0 else 'faster'} "
            "than the fixed threshold. It waits for a second bad window before it alerts."
        )
    return "\n".join(f"- {line}" for line in lines)


def _delay(value: float | None) -> str:
    return "missed" if value is None else f"{value:,.0f} s"


def render(results: dict[str, Any]) -> str:
    """The report. Every figure comes from `results`."""
    main, checks, cfg = results["main"], results["checks"], results["settings"]
    threshold = cfg["fixed_threshold"]
    noise = [e for e in main["events"] if e["kind"] == "noise"]
    incidents = [
        [r["id"], r["type"], r["service"], _delay(r["watchdog"]), _delay(r["baseline"])]
        for r in event_rows(main)
    ]
    parts = [
        "# Evaluation report",
        "Generated by `uv run watchdog eval`. Do not edit by hand: the next run overwrites it. "
        "The same seeds and settings always give the same numbers.",
        f"## Main run (seed {main['seed']})",
        f"{main['hours']:g} simulated hours, {main['lines']:,} log lines and "
        f"{main['windows']:,} windows of {cfg['window_seconds']} s across 5 services, with "
        f"{len(incidents)} incidents and {len(noise)} harmless noise events.",
        _comparison_table(main["watchdog"], main["baseline"], threshold),
        f"The fixed threshold sends an alert for every {cfg['window_seconds']} s window at or "
        f"above {threshold:.0%} errors. The merged column keeps only the first alert of each run "
        "of back-to-back bad windows on a service, which is a fairer comparison.",
        "### Each incident",
        _table(["ID", "Type", "Service", "Watchdog delay", "Fixed threshold delay"], incidents),
    ]
    if checks:
        watchdog, baseline = pooled(checks, "watchdog"), pooled(checks, "baseline")
        rows = []
        for r in checks:
            w, b = r["watchdog"], r["baseline"]
            rows.append(
                [str(r["seed"])]
                + [show(w, k, t) for k, t in (("alerts", "count"), ("precision", "share"),
                                              ("caught", "caught"), ("mean_delay_s", "seconds"),
                                              ("false_from_noise", "count"))]
                + [show(b, k, t) for k, t in (("alerts", "count"), ("precision", "share"),
                                              ("caught", "caught"))]
            )  # fmt: skip
        parts += [
            "## Check runs (seeds not used during development)",
            f"Seed {main['seed']} was also used while building the detector, so it can look "
            "better than it should. These seeds were not. Totals over "
            f"{len(checks)} more simulated days:",
            _comparison_table(watchdog, baseline, threshold),
            "### Each check seed",
            _table(
                ["Seed", "Alerts", "Precision", "Caught", "Average delay", "False from noise",
                 "Fixed: alerts", "Fixed: precision", "Fixed: caught"],
                rows,
            ),
        ]  # fmt: skip
    runs = checks or [main]
    total = pooled(runs, "watchdog")
    source = "the check runs, the fairer result" if checks else "the main run"
    parts += [
        "## What the numbers say",
        f"From {source}:",
        interpretation(total, pooled(runs, "baseline"), sum(r["hours"] for r in runs) / 24),
        "Which detector was behind each alert:",
        _table(
            ["Detector", "Correct alerts", "False alerts"],
            [[METHOD_NAMES.get(m, m), str(c), str(f)] for m, (c, f) in total["methods"].items()],
        ),
        "## How it is scored",
        "- An alert is correct if it fires on an affected service after an incident starts and no "
        "later than 2 minutes after it ends. Every other alert is false.\n"
        "- An incident is caught if it gets at least one correct alert. A dependency timeout "
        "affects two services, so it can produce two correct alerts.\n"
        "- Delay runs from the incident's start to the end of the window that triggered the "
        "alert. A live system adds 2 to 3 seconds before the webhook is sent.\n"
        "- Both detectors read exactly the same windows and follow the same rules.",
        "## Limits",
        "- The logs are simulated and cleaner than real ones. These numbers do not predict "
        "results on real traffic.\n"
        "- The people who wrote the incidents also wrote the detector, so the incident types suit "
        "it.\n"
        "- Incidents never overlap and are at least 10 minutes apart, which is easier than real "
        "life.\n"
        "- Traffic follows a daily pattern, but there is no weekly pattern or long-term growth.\n"
        f"- The fixed threshold was set to {threshold:.0%} by hand, not tuned. Another value "
        "would give different results and was not tested.\n"
        "- Webhook delivery is not part of this evaluation.",
        "## Settings",
        "Fixed before this evaluation and not tuned on its results. Reasons are in "
        "[ADR 0003](adr/0003-layered-detection.md) and [ADR 0004](adr/0004-alert-engine.md).",
        _table(["Setting", "Value"], [[f"`{k}`", str(v)] for k, v in cfg.items()]),
    ]
    return "\n\n".join(parts) + "\n"


def write_files(results: dict[str, Any], out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    report, data = out_dir / REPORT, out_dir / RESULTS
    report.write_text(render(results), encoding="utf-8", newline="\n")
    data.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8", newline="\n")
    return [report, data]


def save_run(
    factory: sessionmaker[Session], results: dict[str, Any], source: str | None = None
) -> int:
    """Store a run. `source` names the results file when it was loaded instead of just run."""
    main = results["main"]
    config = {
        "settings": results["settings"],
        **{k: main[k] for k in ("hours", "lines", "windows", "events")},
        "checks": results["checks"],
        "source": source,
    }
    with factory() as session:
        run = EvalRun(
            seed=main["seed"],
            config=config,
            watchdog_metrics=main["watchdog"],
            baseline_metrics=main["baseline"],
        )
        session.add(run)
        session.commit()
        return run.id
