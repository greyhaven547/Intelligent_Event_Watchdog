"""Deterministic plain-English alert explanation, built only from facts in the alert (ADR 0006)."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AlertFacts:
    service: str
    peak_error_ratio: float
    baseline_error_ratio: float | None
    windows: int
    window_seconds: int
    method: str  # stats | iforest | both | ceiling
    reasons: tuple[str, ...] = ()  # spike | drift | novelty
    top_signature: str | None = None


_METHOD = {
    "stats": "The statistical detector flagged it",
    "iforest": "The Isolation Forest model flagged it",
    "both": "The statistical detector and the Isolation Forest model both flagged it",
    "ceiling": "It crossed the hard error-ratio ceiling, which alerts without a detector",
}
_REASON = {
    "spike": "a sudden jump in the error ratio",
    "drift": "a sustained rise in the error ratio",
    "novelty": "errors of a type first seen in the last few minutes",
}


def _duration(seconds: int) -> str:
    return f"{seconds} seconds" if seconds < 120 else f"{seconds / 60:g} minutes"


def explain(f: AlertFacts) -> str:
    level = (
        "no baseline is known yet for this service"
        if f.baseline_error_ratio is None
        else f"normal is {f.baseline_error_ratio:.1%}"
    )
    parts = [
        f"{f.service} error ratio peaked at {f.peak_error_ratio:.1%} ({level}) "
        f"over {_duration(f.windows * f.window_seconds)}."
    ]
    reasons = [_REASON[r] for r in f.reasons if r in _REASON]
    cause = f", because of {' and '.join(reasons)}" if reasons else ""
    parts.append(f"{_METHOD.get(f.method, 'It was flagged')}{cause}.")
    if f.top_signature:
        parts.append(f'Most common error in the sampled lines: "{f.top_signature}".')
    return " ".join(parts)
