"""Display helpers: percentages, ages, sparkline geometry and trend chart points."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import groupby
from typing import Any

from event_watchdog.models import Anomaly, WindowStat

MAX_CHART_POINTS = 360

SPARK_WIDTH = 240
SPARK_HEIGHT = 40
SPARK_PAD = 3
SPARK_MIN_SCALE = 0.10  # never zoom in below 10%, so normal noise does not look like an incident


def pct(ratio: float | None) -> str:
    return "n/a" if ratio is None else f"{ratio:.1%}"


def ago(when: datetime, now: datetime | None = None) -> str:
    seconds = max(0, int(((now or datetime.now(UTC)) - when).total_seconds()))
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def duration(start: datetime, end: datetime | None) -> str:
    seconds = max(0, int(((end or datetime.now(UTC)) - start).total_seconds()))
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


def is_stale(window_end: datetime, window_seconds: int, now: datetime) -> bool:
    """No completed window for three windows (at least a minute): the data is not live."""
    return (now - window_end).total_seconds() > max(60, 3 * window_seconds)


@dataclass(frozen=True, slots=True)
class Sparkline:
    points: str  # SVG polyline points
    baseline_y: float
    last_x: float
    last_y: float
    hits: list[tuple[float, float, str]]  # x, width and tooltip of each hover area


def sparkline(trend: list[float], baseline: float) -> Sparkline:
    top = max(SPARK_MIN_SCALE, baseline, *trend)
    usable = SPARK_HEIGHT - 2 * SPARK_PAD
    step = (SPARK_WIDTH - 2 * SPARK_PAD) / max(1, len(trend) - 1)

    def y(value: float) -> float:
        return round(SPARK_PAD + usable * (1 - value / top), 1)

    coords = [(round(SPARK_PAD + i * step, 1), y(v)) for i, v in enumerate(trend)]
    hits = []
    for i, value in enumerate(trend):
        back = len(trend) - 1 - i
        when = "latest window" if back == 0 else f"{back} window{'s' if back > 1 else ''} earlier"
        hits.append((round(coords[i][0] - step / 2, 1), round(step, 1), f"{pct(value)}, {when}"))
    return Sparkline(
        points=" ".join(f"{px},{py}" for px, py in coords),
        baseline_y=y(baseline),
        last_x=coords[-1][0],
        last_y=coords[-1][1],
        hits=hits,
    )


METHODS = {
    "stats": "Statistics",
    "iforest": "Machine learning (Isolation Forest)",
    "both": "Statistics and machine learning (Isolation Forest)",
}

_FEATURES = {
    "errors": ("Errors per window", "{:,.0f}"),
    "log_total": ("Log lines per window", "{:,.0f}"),
    "p95_latency_ms": ("95th percentile latency", "{:,.0f} ms"),
    "novel_errors": ("Errors of a new type", "{:,.0f}"),
}


def feature_rows(features: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(label, value, normal) rows: the error rate first, then what the Isolation Forest named."""
    rows = []
    if "error_ratio" in features:
        rows.append(
            ("Error rate", pct(features["error_ratio"]), pct(features.get("baseline_error_ratio")))
        )
    for top in features.get("top_features", []):
        if top["feature"] in _FEATURES:
            label, fmt = _FEATURES[top["feature"]]
            rows.append((label, fmt.format(top["value"]), fmt.format(top["baseline"])))
    return rows


def bucket_seconds(range_seconds: int, window_seconds: int) -> int:
    """Width of one chart point: whole windows, and at most MAX_CHART_POINTS per chart."""
    windows = -(-range_seconds // (window_seconds * MAX_CHART_POINTS))  # round up
    return max(1, windows) * window_seconds


def chart_points(
    windows: Iterable[WindowStat], anomalies: list[Anomaly], bucket: int
) -> list[dict[str, object]]:
    """Merge windows (oldest first) into chart points. Counts are summed, so ratios stay exact."""

    def mean(values: list[float | None]) -> float | None:
        known = [v for v in values if v is not None]
        return round(sum(known) / len(known), 4) if known else None

    points: list[dict[str, object]] = []
    for key, group in groupby(windows, lambda w: int(w.window_start.timestamp()) // bucket):
        rows = list(group)
        total, errors = sum(w.total for w in rows), sum(w.errors for w in rows)
        points.append(
            {
                "t": key * bucket * 1000,  # milliseconds, as JavaScript expects
                "total": total,
                "errors": errors,
                "ratio": round(errors / total, 4) if total else None,
                "baseline": mean([w.baseline_error_ratio for w in rows]),
                "trigger": mean([w.trigger_error_ratio for w in rows]),
                "anomaly": any(
                    a.window_start <= w.window_start < a.window_end for a in anomalies for w in rows
                ),
            }
        )
    return points
