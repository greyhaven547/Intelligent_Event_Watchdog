"""Formatting helpers for the templates: percentages, ages and sparkline geometry."""

from dataclasses import dataclass
from datetime import UTC, datetime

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
