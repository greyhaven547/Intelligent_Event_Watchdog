from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from event_watchdog.alerting.sink import SinkMode


class _FromRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class AnomalyOut(_FromRow):
    id: int
    service: str
    window_start: datetime
    window_end: datetime
    score: float
    method: str
    features: dict[str, Any]
    alert_id: int | None


class DeliveryOut(_FromRow):
    attempt: int
    url: str
    status_code: int | None
    latency_ms: float | None
    response_snippet: str | None
    error: str | None
    at: datetime


class AlertOut(_FromRow):
    id: int
    service: str
    severity: str
    status: str
    reason: str
    opened_at: datetime
    resolved_at: datetime | None
    peak_error_ratio: float
    baseline_error_ratio: float | None
    delivery_status: str


class AlertDetail(AlertOut):
    explanation: str | None
    sample_errors: list[str]
    anomalies: list[AnomalyOut]
    deliveries: list[DeliveryOut]


class SinkModeBody(BaseModel):
    mode: SinkMode


class SinkStatus(SinkModeBody):
    receipts: list[dict[str, Any]]
