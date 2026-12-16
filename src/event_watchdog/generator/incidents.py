"""Incident and benign-noise definitions, their effects, and the fast-mode schedule."""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from random import Random

from event_watchdog.generator.profiles import DEPENDENTS


class IncidentType(StrEnum):
    ERROR_SPIKE = "error_spike"
    GRADUAL_DEGRADATION = "gradual_degradation"
    DEPLOY_REGRESSION = "deploy_regression"
    DEPENDENCY_TIMEOUT = "dependency_timeout"
    NEW_EXCEPTION_SIGNATURE = "new_exception_signature"


class NoiseType(StrEnum):
    ERROR_BLIP = "error_blip"
    TRAFFIC_SURGE = "traffic_surge"


DEFAULT_DURATION_S: dict[str, int] = {
    IncidentType.ERROR_SPIKE: 600,
    IncidentType.GRADUAL_DEGRADATION: 1800,
    IncidentType.DEPLOY_REGRESSION: 1200,
    IncidentType.DEPENDENCY_TIMEOUT: 900,
    IncidentType.NEW_EXCEPTION_SIGNATURE: 900,
    NoiseType.ERROR_BLIP: 5,
    NoiseType.TRAFFIC_SURGE: 1200,
}

# Letters only: digits would be normalized away and make signatures collide.
_EXC_NAMES = (
    "KeyError: 'currency_code' in {svc}.handlers.serialize",
    "NullPointerException in {svc}.OrderMapper.toDto",
    "AttributeError: 'NoneType' object has no attribute 'region' in {svc}.geo",
    "IllegalStateException: pool exhausted in {svc}.ConnectionManager",
    "UnicodeDecodeError in {svc}.parsers.payload",
    "TypeError: unsupported operand in {svc}.pricing.discount",
    "IndexError: list index out of range in {svc}.batch.split",
    "ClassCastException in {svc}.cache.Loader",
)


@dataclass(frozen=True, slots=True)
class Incident:
    id: str
    kind: str  # "incident" (should alert) or "noise" (must not alert)
    type: str
    service: str
    start: datetime
    end: datetime
    affected: tuple[str, ...] = field(default=())
    variant: int = 0  # picks a distinct exception message per incident

    def to_dict(self) -> dict[str, object]:
        d = asdict(self)
        d["start"] = self.start.isoformat()
        d["end"] = self.end.isoformat()
        d["affected"] = list(self.affected)
        return d


@dataclass(slots=True)
class Effect:
    """Combined effect of all active incidents on one service at one moment."""

    error_rate: float | None = None  # overrides baseline if higher
    latency_mult: float = 1.0
    rate_mult: float = 1.0
    error_messages: list[str] = field(default_factory=list)


def make_incident(
    idx: int,
    type_: str,
    service: str,
    start: datetime,
    duration_s: int | None = None,
) -> Incident:
    duration = duration_s if duration_s is not None else DEFAULT_DURATION_S[type_]
    kind = "noise" if type_ in {n.value for n in NoiseType} else "incident"
    affected: tuple[str, ...] = (service,)
    if type_ == IncidentType.DEPENDENCY_TIMEOUT:
        affected = (service, *DEPENDENTS.get(service, ()))
    return Incident(
        id=f"{'N' if kind == 'noise' else 'I'}{idx:03d}",
        kind=kind,
        type=str(type_),
        service=service,
        start=start,
        end=start + timedelta(seconds=duration),
        affected=affected,
        variant=idx,
    )


def _letters(n: int) -> str:
    out = ""
    n += 1
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("a") + rem) + out
    return out


def exception_message(incident: Incident) -> str:
    """A message whose signature is unique to this incident (so it is genuinely 'new')."""
    base = _EXC_NAMES[incident.variant % len(_EXC_NAMES)].format(svc=incident.service)
    return f"{base} [module {_letters(incident.variant)}]"


def effect_for(incidents: list[Incident], service: str, t: datetime) -> Effect:
    eff = Effect()

    def raise_rate(rate: float) -> None:
        eff.error_rate = max(eff.error_rate or 0.0, rate)

    for inc in incidents:
        if not (inc.start <= t < inc.end) or service not in inc.affected:
            continue
        total = (inc.end - inc.start).total_seconds()
        progress = (t - inc.start).total_seconds() / total if total else 1.0
        match inc.type:
            case IncidentType.ERROR_SPIKE:
                raise_rate(0.25)
                eff.error_messages.append("HTTP 503 from downstream: service unavailable")
            case IncidentType.GRADUAL_DEGRADATION:
                raise_rate(0.01 + 0.15 * progress)
                eff.latency_mult *= 1 + 2 * progress
                eff.error_messages.append("Database query timed out")
            case IncidentType.DEPLOY_REGRESSION:
                raise_rate(0.12)
                eff.latency_mult *= 1.2
                eff.error_messages.append(exception_message(inc))
            case IncidentType.DEPENDENCY_TIMEOUT:
                if service == inc.service:
                    raise_rate(0.30)
                    eff.latency_mult *= 4
                    eff.error_messages.append("Timeout calling downstream after 3000ms")
                elif progress >= 0.1:  # dependents start failing shortly after the root
                    raise_rate(0.12)
                    eff.latency_mult *= 2
                    eff.error_messages.append(f"Upstream {inc.service} timed out")
            case IncidentType.NEW_EXCEPTION_SIGNATURE:
                raise_rate(0.05)
                eff.error_messages.append(exception_message(inc))
            case NoiseType.ERROR_BLIP:
                raise_rate(0.5)
            case NoiseType.TRAFFIC_SURGE:
                eff.rate_mult *= 3
    return eff


def build_schedule(
    rng: Random,
    start: datetime,
    hours: float,
    services: list[str],
    *,
    repeats: int = 2,
    blips: int = 6,
    surges: int = 2,
    warmup_hours: float = 2.0,
) -> list[Incident]:
    """Spread every incident type `repeats` times plus noise over the period, without overlap.

    The first `warmup_hours` stay clean so detectors have a baseline.
    """
    items: list[str] = [t for t in IncidentType for _ in range(repeats)]
    items += [NoiseType.ERROR_BLIP] * blips + [NoiseType.TRAFFIC_SURGE] * surges
    rng.shuffle(items)

    begin = start + timedelta(hours=warmup_hours)
    end = start + timedelta(hours=hours) - timedelta(minutes=30)
    span = (end - begin).total_seconds()
    if span <= 0 or not items:
        raise ValueError("period too short for the schedule")
    slot = span / len(items)
    longest = max(DEFAULT_DURATION_S.values())
    if slot < longest + 600:
        raise ValueError(f"period too short: {len(items)} items need slots of {longest + 600}s")

    schedule: list[Incident] = []
    for idx, type_ in enumerate(items):
        slot_start = begin + timedelta(seconds=idx * slot)
        jitter = rng.uniform(0, slot - DEFAULT_DURATION_S[type_] - 600)
        service = "payments" if type_ == IncidentType.DEPENDENCY_TIMEOUT else rng.choice(services)
        schedule.append(make_incident(idx, type_, service, slot_start + timedelta(seconds=jitter)))
    return schedule
