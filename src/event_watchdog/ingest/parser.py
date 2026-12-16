"""Parsers for JSON-lines and plain-text logs.

Plain text: `<ISO timestamp> <LEVEL> <service> <message> [key=value ...]`
JSON line:  {"ts"|"timestamp"|"time", "level"|"severity", "service", "message"|"msg",
             "request_id"?, "latency_ms"?}

A bad line raises ParseError internally, which `parse_lines` turns into a malformed count;
one bad line never fails the batch.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

MAX_SERVICE_LEN = 64
MAX_MESSAGE_LEN = 2000
MAX_RAW_LEN = 4000
MAX_MALFORMED_EXAMPLES = 5

ERROR_LEVELS = frozenset({"ERROR", "CRITICAL"})
WARN_LEVELS = frozenset({"WARN"})

_LEVEL_ALIASES = {
    "TRACE": "DEBUG",
    "DEBUG": "DEBUG",
    "INFO": "INFO",
    "NOTICE": "INFO",
    "WARN": "WARN",
    "WARNING": "WARN",
    "ERR": "ERROR",
    "ERROR": "ERROR",
    "CRIT": "CRITICAL",
    "CRITICAL": "CRITICAL",
    "FATAL": "CRITICAL",
    "ALERT": "CRITICAL",
    "EMERG": "CRITICAL",
}

_TEXT_RE = re.compile(r"^(?P<ts>\S+)\s+(?P<level>[A-Za-z]+)\s+(?P<service>[\w.\-]+)\s+(?P<msg>.+)$")
_KV_RE = re.compile(r"\b(request_id|latency_ms)=(\S+)")
_SERVICE_RE = re.compile(r"^[\w.\-]+$")


class ParseError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ParsedLine:
    ts: datetime
    level: str
    service: str
    message: str
    raw: str
    request_id: str | None = None
    latency_ms: float | None = None

    @property
    def is_error(self) -> bool:
        return self.level in ERROR_LEVELS

    @property
    def is_warning(self) -> bool:
        return self.level in WARN_LEVELS


@dataclass(slots=True)
class ParseResult:
    events: list[ParsedLine] = field(default_factory=list)
    malformed: int = 0
    malformed_examples: list[str] = field(default_factory=list)

    def add_malformed(self, line_no: int, reason: str) -> None:
        self.malformed += 1
        if len(self.malformed_examples) < MAX_MALFORMED_EXAMPLES:
            self.malformed_examples.append(f"line {line_no}: {reason}")


def parse_timestamp(value: object) -> datetime:
    if isinstance(value, bool):
        raise ParseError("invalid timestamp")
    if isinstance(value, int | float):
        try:
            return datetime.fromtimestamp(float(value), UTC)
        except (OverflowError, OSError, ValueError) as exc:
            raise ParseError("timestamp out of range") from exc
    if not isinstance(value, str) or not value:
        raise ParseError("missing timestamp")
    try:
        ts = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise ParseError(f"invalid timestamp {value[:40]!r}") from exc
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def normalize_level(value: object) -> str:
    if not isinstance(value, str):
        raise ParseError("missing level")
    level = _LEVEL_ALIASES.get(value.strip().upper())
    if level is None:
        raise ParseError(f"unknown level {value[:20]!r}")
    return level


def _service(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ParseError("missing service")
    service = value.strip()
    if len(service) > MAX_SERVICE_LEN or not _SERVICE_RE.match(service):
        raise ParseError("invalid service name")
    return service


def _latency(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        latency = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return latency if 0 <= latency < 3_600_000 else None


def _request_id(value: object) -> str | None:
    if value is None:
        return None
    return str(value)[:64] or None


def parse_json_line(line: str) -> ParsedLine:
    try:
        obj = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ParseError("invalid JSON") from exc
    if not isinstance(obj, dict):
        raise ParseError("JSON line is not an object")
    message = obj.get("message", obj.get("msg"))
    if not isinstance(message, str) or not message.strip():
        raise ParseError("missing message")
    return ParsedLine(
        ts=parse_timestamp(obj.get("ts", obj.get("timestamp", obj.get("time")))),
        level=normalize_level(obj.get("level", obj.get("severity"))),
        service=_service(obj.get("service")),
        message=message.strip()[:MAX_MESSAGE_LEN],
        raw=line[:MAX_RAW_LEN],
        request_id=_request_id(obj.get("request_id")),
        latency_ms=_latency(obj.get("latency_ms")),
    )


def parse_text_line(line: str) -> ParsedLine:
    match = _TEXT_RE.match(line.strip())
    if not match:
        raise ParseError("does not match '<timestamp> <level> <service> <message>'")
    message = match["msg"].strip()
    kv = dict(_KV_RE.findall(message))
    return ParsedLine(
        ts=parse_timestamp(match["ts"]),
        level=normalize_level(match["level"]),
        service=_service(match["service"]),
        message=message[:MAX_MESSAGE_LEN],
        raw=line[:MAX_RAW_LEN],
        request_id=_request_id(kv.get("request_id")),
        latency_ms=_latency(kv.get("latency_ms")),
    )


def parse_line(line: str) -> ParsedLine:
    """Auto-detect the format of one line."""
    stripped = line.lstrip()
    return parse_json_line(stripped) if stripped.startswith("{") else parse_text_line(stripped)


def parse_lines(lines: Iterable[str]) -> ParseResult:
    """Parse many lines. Blank lines are skipped; bad lines are counted, never raised."""
    result = ParseResult()
    for line_no, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            result.events.append(parse_line(line.rstrip("\r\n")))
        except ParseError as exc:
            result.add_malformed(line_no, str(exc))
    return result
