import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from random import Random

import pytest

from event_watchdog.generator.engine import DEFAULT_START, LogGenerator, run_fast
from event_watchdog.generator.incidents import (
    IncidentType,
    NoiseType,
    build_schedule,
    exception_message,
    make_incident,
)
from event_watchdog.ingest.parser import parse_lines
from event_watchdog.ingest.signature import error_signature

HOUR = timedelta(hours=1)


def _lines(seed: int, minutes: int = 10, **kw) -> list[str]:
    gen = LogGenerator(seed, **kw)
    return list(gen.generate(DEFAULT_START, DEFAULT_START + timedelta(minutes=minutes), 5.0))


def test_same_seed_same_output() -> None:
    assert _lines(42) == _lines(42)


def test_different_seed_different_output() -> None:
    assert _lines(42) != _lines(43)


def test_all_lines_parse_in_every_format() -> None:
    for fmt in ("mixed", "json", "text"):
        result = parse_lines(_lines(1, minutes=5, fmt=fmt))
        assert result.malformed == 0
        assert len(result.events) > 500
        assert {e.service for e in result.events} == {
            "gateway",
            "checkout",
            "payments",
            "auth",
            "inventory",
        }


def test_some_lines_have_request_id_and_latency() -> None:
    events = parse_lines(_lines(7, minutes=5)).events
    with_latency = sum(1 for e in events if e.latency_ms is not None)
    assert 0.5 * len(events) < with_latency < 0.9 * len(events)
    assert all(e.request_id for e in events if e.latency_ms is not None)


def _error_ratio(lines: list[str], service: str) -> float:
    evs = [e for e in parse_lines(lines).events if e.service == service]
    return sum(e.is_error for e in evs) / len(evs)


def test_error_spike_raises_error_ratio_on_that_service_only() -> None:
    gen = LogGenerator(3)
    gen.add_incident(make_incident(0, IncidentType.ERROR_SPIKE, "payments", DEFAULT_START))
    lines = list(gen.generate(DEFAULT_START, DEFAULT_START + timedelta(minutes=10), 5.0))
    assert _error_ratio(lines, "payments") > 0.15
    assert _error_ratio(lines, "auth") < 0.03


def test_dependency_timeout_spreads_to_dependents() -> None:
    gen = LogGenerator(3)
    inc = make_incident(0, IncidentType.DEPENDENCY_TIMEOUT, "payments", DEFAULT_START)
    assert inc.affected == ("payments", "checkout")
    gen.add_incident(inc)
    lines = list(gen.generate(DEFAULT_START, DEFAULT_START + timedelta(minutes=15), 5.0))
    assert _error_ratio(lines, "payments") > 0.2
    assert _error_ratio(lines, "checkout") > 0.07


def test_deploy_regression_emits_deploy_line_and_new_signature() -> None:
    gen = LogGenerator(3, fmt="text")
    inc = make_incident(
        4, IncidentType.DEPLOY_REGRESSION, "checkout", DEFAULT_START + timedelta(seconds=2)
    )
    gen.add_incident(inc)
    lines = list(gen.generate(DEFAULT_START, DEFAULT_START + timedelta(minutes=5), 5.0))
    assert any(" INFO checkout Deployed v2." in ln for ln in lines)
    new_sig = error_signature(exception_message(inc))
    assert any(
        error_signature(e.message) == new_sig for e in parse_lines(lines).events if e.is_error
    )


def test_exception_signatures_are_unique_per_incident() -> None:
    sigs = {
        error_signature(
            exception_message(
                make_incident(i, IncidentType.NEW_EXCEPTION_SIGNATURE, "auth", DEFAULT_START)
            )
        )
        for i in range(40)
    }
    assert len(sigs) == 40


def test_traffic_surge_keeps_error_ratio_but_triples_volume() -> None:
    gen = LogGenerator(5)
    gen.add_incident(make_incident(0, NoiseType.TRAFFIC_SURGE, "gateway", DEFAULT_START))
    surge = list(gen.generate(DEFAULT_START, DEFAULT_START + timedelta(minutes=10), 5.0))
    calm = _lines(5)
    count = lambda ls: sum(1 for e in parse_lines(ls).events if e.service == "gateway")  # noqa: E731
    assert count(surge) > 2.3 * count(calm)
    assert _error_ratio(surge, "gateway") < 0.03


def test_schedule_covers_every_type_twice_without_overlap() -> None:
    sched = build_schedule(
        Random(1), DEFAULT_START, 24, ["gateway", "checkout", "payments", "auth", "inventory"]
    )
    types = Counter(i.type for i in sched)
    for t in IncidentType:
        assert types[t] == 2
    assert types[NoiseType.ERROR_BLIP] == 6
    assert types[NoiseType.TRAFFIC_SURGE] == 2
    ordered = sorted(sched, key=lambda i: i.start)
    assert all(a.end <= b.start for a, b in pairwise(ordered))
    assert ordered[0].start >= DEFAULT_START + 2 * HOUR  # warm-up stays clean
    assert all(i.service == "payments" for i in sched if i.type == IncidentType.DEPENDENCY_TIMEOUT)


def test_schedule_rejects_too_short_period() -> None:
    with pytest.raises(ValueError):
        build_schedule(Random(1), DEFAULT_START, 3, ["auth"])


def test_run_fast_writes_logs_and_ground_truth(tmp_path: Path) -> None:
    info = run_fast(tmp_path, seed=9, hours=24, rate_scale=0.05)
    truth = json.loads((tmp_path / "ground_truth.json").read_text(encoding="utf-8"))
    assert truth["seed"] == 9
    assert len(truth["incidents"]) == info["incidents"] == 18
    assert {"id", "kind", "type", "service", "start", "end", "affected"} <= set(
        truth["incidents"][0]
    )
    lines = (tmp_path / "logs.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == info["lines"] > 0

    again = tmp_path / "again"
    run_fast(again, seed=9, hours=24, rate_scale=0.05)
    assert (again / "logs.log").read_bytes() == (tmp_path / "logs.log").read_bytes()


def test_daily_pattern_has_more_traffic_in_afternoon() -> None:
    gen = LogGenerator(11)
    night = DEFAULT_START.replace(hour=4)
    day = DEFAULT_START.replace(hour=16)
    n_night = len(list(gen.generate(night, night + timedelta(minutes=10), 5.0)))
    n_day = len(list(gen.generate(day, day + timedelta(minutes=10), 5.0)))
    assert n_day > 1.6 * n_night
    assert night.tzinfo is UTC and isinstance(night, datetime)
