"""In-memory state of the built-in webhook receiver, with failure injection (ADR 0005)."""

from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


class SinkMode(StrEnum):
    OFF = "off"
    FAIL_FIRST = "fail_first"
    ALWAYS_FAIL = "always_fail"


@dataclass(slots=True)
class SinkState:
    mode: SinkMode = SinkMode.OFF
    attempts: Counter[str] = field(default_factory=Counter)
    accepted: set[str] = field(default_factory=set)
    receipts: deque[dict[str, object]] = field(default_factory=lambda: deque(maxlen=50))

    def receive(self, key: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
        """Return the HTTP status and body the receiver answers with."""
        self.attempts[key] += 1
        first = self.attempts[key] == 1
        if self.mode == SinkMode.ALWAYS_FAIL or (self.mode == SinkMode.FAIL_FIRST and first):
            return 500, {"received": False, "simulated_failure": str(self.mode)}
        duplicate = key in self.accepted
        if not duplicate:
            self.accepted.add(key)
            now = datetime.now(UTC).isoformat()
            self.receipts.appendleft({"at": now, "idempotency_key": key, "payload": payload})
        return 200, {"received": True, "duplicate": duplicate}
