from datetime import UTC, datetime

import pytest

from event_watchdog.ingest.latency import add_to_hist, percentile_from_hist
from event_watchdog.ingest.parser import ParseError, parse_line, parse_lines
from event_watchdog.ingest.signature import error_signature

T = datetime(2026, 12, 16, 9, 0, 1, tzinfo=UTC)


def test_json_line_full() -> None:
    ev = parse_line(
        '{"ts":"2026-12-16T09:00:01Z","level":"error","service":"payments",'
        '"message":"Card processor timeout","request_id":"r-81f2","latency_ms":3012}'
    )
    assert (ev.ts, ev.level, ev.service, ev.message) == (
        T,
        "ERROR",
        "payments",
        "Card processor timeout",
    )
    assert ev.request_id == "r-81f2"
    assert ev.latency_ms == 3012
    assert ev.is_error


def test_json_alternate_keys_and_epoch_timestamp() -> None:
    ev = parse_line(
        '{"timestamp": 1797411601, "severity": "warning", "service": "auth", "msg": "x"}'
    )
    assert ev.level == "WARN"
    assert ev.ts == datetime.fromtimestamp(1797411601, UTC)


def test_text_line_with_key_values() -> None:
    ev = parse_line("2026-12-16T09:00:01Z ERROR payments Timeout request_id=r-1 latency_ms=12.5")
    assert ev.ts == T
    assert ev.service == "payments"
    assert ev.request_id == "r-1"
    assert ev.latency_ms == 12.5


@pytest.mark.parametrize(
    ("raw", "level"),
    [("FATAL", "CRITICAL"), ("warning", "WARN"), ("Err", "ERROR"), ("notice", "INFO")],
)
def test_level_aliases(raw: str, level: str) -> None:
    assert parse_line(f"2026-12-16T09:00:01Z {raw} auth hello").level == level


def test_naive_and_offset_timestamps_become_utc() -> None:
    assert parse_line("2026-12-16T09:00:01 INFO auth hi").ts == T
    assert parse_line("2026-12-16T10:00:01+01:00 INFO auth hi").ts == T


@pytest.mark.parametrize(
    "line",
    [
        "{not json",
        "[1, 2, 3]",
        '{"ts":"2026-12-16T09:00:01Z","level":"INFO","service":"auth"}',  # no message
        '{"ts":"yesterday","level":"INFO","service":"auth","message":"x"}',
        '{"ts":"2026-12-16T09:00:01Z","level":"LOUD","service":"auth","message":"x"}',
        '{"ts":"2026-12-16T09:00:01Z","level":"INFO","service":"bad name!","message":"x"}',
        '{"ts":true,"level":"INFO","service":"auth","message":"x"}',
        "just some words",
        "2026-12-16T09:00:01Z INFO",
    ],
)
def test_malformed_lines_raise_parse_error(line: str) -> None:
    with pytest.raises(ParseError):
        parse_line(line)


def test_parse_lines_counts_malformed_and_skips_blank() -> None:
    lines = ["", "   ", "2026-12-16T09:00:01Z INFO auth ok"] + ["garbage"] * 8
    result = parse_lines(lines)
    assert len(result.events) == 1
    assert result.malformed == 8
    assert len(result.malformed_examples) == 5  # capped
    assert result.malformed_examples[0].startswith("line 4:")


def test_overlong_fields_are_truncated_not_rejected() -> None:
    ev = parse_line("2026-12-16T09:00:01Z INFO auth " + "x" * 5000)
    assert len(ev.message) == 2000
    assert len(ev.raw) == 4000


def test_signature_normalizes_variable_parts() -> None:
    a = error_signature("Timeout after 3012ms calling 10.0.0.5:8080 request_id=r-81f2")
    b = error_signature("Timeout after 99ms calling 10.0.0.9:443 request_id=r-0000")
    assert a == b == "Timeout after <n>ms calling <ip>"
    assert (
        error_signature("user 'bob' id 6f1c2b7e-0c1d-4b8f-9a6e-1a2b3c4d5e6f")
        == "user <str> id <uuid>"
    )


def test_latency_histogram_p95_merges_across_batches() -> None:
    hist = add_to_hist([], [10.0] * 90)
    hist = add_to_hist(hist, [2500.0] * 10)
    assert percentile_from_hist(hist) == 3000.0
    assert percentile_from_hist(None) is None
