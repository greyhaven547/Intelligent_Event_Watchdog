from datetime import datetime

from pydantic import BaseModel, Field

from event_watchdog.generator.incidents import IncidentType, NoiseType


class IngestResponse(BaseModel):
    accepted: int
    malformed: int
    malformed_examples: list[str]
    services: list[str]
    windows: int = Field(description="distinct (service, window) pairs touched")
    sampled: int = Field(description="raw lines stored in the bounded sample")
    dropped: int = Field(description="lines counted but not stored (sample full)")


class ServiceHealth(BaseModel):
    service: str
    status: str = Field(description="healthy | degraded | critical")
    error_ratio: float
    baseline_error_ratio: float
    requests_last_window: int
    last_window_start: datetime
    open_alert_id: int | None
    trend: list[float] = Field(description="error ratio of the last 30 windows, oldest first")


class WindowStatOut(BaseModel):
    service: str
    window_start: datetime
    window_seconds: int
    total: int
    errors: int
    warnings: int
    error_ratio: float
    p95_latency_ms: float | None
    new_signatures: int
    flagged: bool
    sampled_lines: int
    dropped_lines: int


class IncidentRequest(BaseModel):
    service: str
    type: IncidentType | NoiseType
    duration_seconds: int | None = Field(None, ge=5, le=3600)


class IncidentOut(BaseModel):
    id: str
    kind: str
    type: str
    service: str
    start: datetime
    end: datetime
    affected: list[str]
