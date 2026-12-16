"""Deterministic synthetic log generator.

Same seed + same calls = byte-identical output. Lines come out in time order per tick.
"""

import json
import math
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random

from event_watchdog.generator.incidents import (
    Incident,
    IncidentType,
    build_schedule,
    effect_for,
    make_incident,
)
from event_watchdog.generator.profiles import DEPENDENTS, SERVICES, ServiceProfile

FORMATS = ("mixed", "json", "text")
DEFAULT_START = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)  # a Monday, fixed for reproducibility


def daily_factor(t: datetime) -> float:
    """Traffic multiplier: low around 04:00 UTC, peak around 16:00 UTC (0.6 to 1.4)."""
    hour = t.hour + t.minute / 60 + t.second / 3600
    return 1.0 + 0.4 * math.sin(2 * math.pi * (hour - 10) / 24)


def format_ts(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class LogGenerator:
    def __init__(
        self,
        seed: int = 42,
        *,
        rate_scale: float = 1.0,
        fmt: str = "mixed",
        services: dict[str, ServiceProfile] | None = None,
    ) -> None:
        if fmt not in FORMATS:
            raise ValueError(f"fmt must be one of {FORMATS}")
        self.seed = seed
        self.rng = Random(seed)
        self.rate_scale = rate_scale
        self.fmt = fmt
        self.services = services or SERVICES
        self._incidents: list[Incident] = []
        self._lock = threading.Lock()
        self._next_id = 0

    # Incidents -----------------------------------------------------------------------------

    @property
    def incidents(self) -> list[Incident]:
        with self._lock:
            return list(self._incidents)

    def add_incident(self, incident: Incident) -> None:
        with self._lock:
            self._incidents.append(incident)
            self._next_id = max(self._next_id, incident.variant + 1)

    def inject(
        self, type_: str, service: str, start: datetime, duration_s: int | None = None
    ) -> Incident:
        with self._lock:
            idx = self._next_id
            self._next_id += 1
        inc = make_incident(idx, type_, service, start, duration_s)
        self.add_incident(inc)
        return inc

    def schedule(self, start: datetime, hours: float, **kwargs: int) -> list[Incident]:
        for inc in build_schedule(self.rng, start, hours, sorted(self.services), **kwargs):
            self.add_incident(inc)
        return self.incidents

    # Generation ----------------------------------------------------------------------------

    def _poisson(self, lam: float) -> int:
        if lam <= 0:
            return 0
        if lam > 30:
            return max(0, round(self.rng.gauss(lam, math.sqrt(lam))))
        limit, k, p = math.exp(-lam), 0, 1.0
        while True:
            p *= self.rng.random()
            if p <= limit:
                return k
            k += 1

    def _render(self, t: datetime, level: str, service: str, msg: str, extras: dict) -> str:
        use_json = self.fmt == "json" or (self.fmt == "mixed" and self.rng.random() < 0.5)
        if use_json:
            obj = {"ts": format_ts(t), "level": level, "service": service, "message": msg}
            obj.update(extras)
            return json.dumps(obj, separators=(",", ":"))
        kv = "".join(f" {k}={v}" for k, v in extras.items())
        return f"{format_ts(t)} {level} {service} {msg}{kv}"

    def _tick(self, t0: datetime, tick: float, incidents: list[Incident]) -> list[str]:
        events: list[tuple[datetime, str]] = []
        t_end = t0 + timedelta(seconds=tick)
        for inc in incidents:  # deploy marker line at the moment of the deploy
            if inc.type == IncidentType.DEPLOY_REGRESSION and t0 <= inc.start < t_end:
                version = f"v2.{inc.variant % 50}.{self.rng.randint(0, 9)}"
                line = self._render(inc.start, "INFO", inc.service, f"Deployed {version}", {})
                events.append((inc.start, line))

        for name, prof in self.services.items():
            eff = effect_for(incidents, name, t0)
            lam = prof.rpm / 60 * tick * daily_factor(t0) * eff.rate_mult * self.rate_scale
            err_rate = max(prof.error_rate, eff.error_rate or 0.0)
            for _ in range(self._poisson(lam)):
                ts = t0 + timedelta(seconds=self.rng.random() * tick)
                roll = self.rng.random()
                if roll < err_rate:
                    level = "ERROR"
                    pool = eff.error_messages if eff.error_messages and self.rng.random() < 0.85 \
                        else list(prof.error_messages)  # fmt: skip
                    msg = self.rng.choice(pool)
                elif roll < err_rate + prof.warn_rate:
                    level = "WARN"
                    deps = DEPENDENTS.get(name) or ("db",)
                    msg = self.rng.choice(prof.warn_messages).format(dep=self.rng.choice(deps))
                else:
                    level = "INFO"
                    msg = self.rng.choice(prof.info_messages)
                extras: dict[str, object] = {}
                if self.rng.random() < 0.7:  # request id and latency on some lines only
                    latency = prof.latency_ms * eff.latency_mult * self.rng.lognormvariate(0, 0.5)
                    extras = {
                        "request_id": f"r-{self.rng.getrandbits(32):08x}",
                        "latency_ms": round(latency, 1),
                    }
                events.append((ts, self._render(ts, level, name, msg, extras)))
        events.sort(key=lambda e: e[0])
        return [line for _, line in events]

    def generate(self, start: datetime, end: datetime, tick_seconds: float = 1.0) -> Iterator[str]:
        """Yield lines for [start, end), in time order per tick."""
        t = start
        step = timedelta(seconds=tick_seconds)
        while t < end:
            this_tick = min(tick_seconds, (end - t).total_seconds())
            yield from self._tick(t, this_tick, self.incidents)
            t += step


def run_fast(
    out_dir: Path,
    *,
    seed: int = 42,
    hours: float = 24.0,
    start: datetime = DEFAULT_START,
    rate_scale: float = 1.0,
    fmt: str = "mixed",
    tick_seconds: float = 5.0,
) -> dict[str, object]:
    """Fast mode: simulate `hours` of logs with a labeled schedule, write logs + ground truth."""
    out_dir.mkdir(parents=True, exist_ok=True)
    gen = LogGenerator(seed, rate_scale=rate_scale, fmt=fmt)
    incidents = gen.schedule(start, hours)
    end = start + timedelta(hours=hours)

    log_path = out_dir / "logs.log"
    count = 0
    with log_path.open("w", encoding="utf-8", newline="\n") as fh:
        for line in gen.generate(start, end, tick_seconds):
            fh.write(line + "\n")
            count += 1

    truth = {
        "seed": seed,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "rate_scale": rate_scale,
        "incidents": [i.to_dict() for i in incidents],
    }
    truth_path = out_dir / "ground_truth.json"
    truth_path.write_text(json.dumps(truth, indent=2), encoding="utf-8")
    return {"logs": str(log_path), "ground_truth": str(truth_path), "lines": count,
            "incidents": len(incidents)}  # fmt: skip
