"""Score fired alerts against labeled incidents. Pure functions, same rules for every detector.

An alert is correct if it fires on a service the incident affects, after the incident starts and
no later than MATCH_GRACE after it ends. An incident is caught if at least one alert is correct for
it. Every other alert is false.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import mean

from event_watchdog.generator.incidents import Incident

MATCH_GRACE = timedelta(seconds=120)  # the window holding the end closes late, plus one window


@dataclass(frozen=True, slots=True)
class Fired:
    """One alert: when it could first be sent (the end of the window that triggered it)."""

    service: str
    at: datetime
    method: str = ""  # which detector fired


def _matches(alert: Fired, event: Incident) -> bool:
    in_time = event.start < alert.at <= event.end + MATCH_GRACE
    return in_time and alert.service in event.affected


def score(alerts: list[Fired], events: list[Incident]) -> dict[str, object]:
    incidents = [e for e in events if e.kind == "incident"]
    noise = [e for e in events if e.kind == "noise"]

    delays: dict[str, float | None] = {}
    for inc in incidents:
        hits = [a.at for a in alerts if _matches(a, inc)]
        delays[inc.id] = (min(hits) - inc.start).total_seconds() if hits else None

    false = [a for a in alerts if not any(_matches(a, i) for i in incidents)]
    from_noise = [a for a in false if any(_matches(a, n) for n in noise)]
    caught = [d for d in delays.values() if d is not None]
    all_methods, false_methods = Counter(a.method for a in alerts), Counter(a.method for a in false)
    return {
        "methods": {  # method -> [correct, false]
            m: [all_methods[m] - false_methods[m], false_methods[m]] for m in sorted(all_methods)
        },
        "alerts": len(alerts),
        "correct_alerts": len(alerts) - len(false),
        "false_alerts": len(false),
        "false_from_noise": len(from_noise),
        "precision": round(1 - len(false) / len(alerts), 4) if alerts else None,
        "incidents": len(incidents),
        "caught": len(caught),
        "recall": round(len(caught) / len(incidents), 4) if incidents else None,
        "mean_delay_s": round(mean(caught), 1) if caught else None,
        "max_delay_s": round(max(caught), 1) if caught else None,
        "delays_s": delays,
    }


def merge(alerts: list[Fired], window_seconds: int) -> list[Fired]:
    """Keep only the first of each run of back-to-back alerts on a service."""
    last: dict[str, datetime] = {}
    kept = []
    for a in sorted(alerts, key=lambda a: a.at):
        previous = last.get(a.service)
        if previous is None or a.at - previous > timedelta(seconds=window_seconds):
            kept.append(a)
        last[a.service] = a.at
    return kept
