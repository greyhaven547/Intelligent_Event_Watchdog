"""SQLAlchemy models. Column sets follow docs/api.md; retention rules follow ADR 0002."""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from event_watchdog.core.db import Base, UTCDateTime, utcnow


class Level(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class DetectionMethod(StrEnum):
    STATS = "stats"
    IFOREST = "iforest"
    BOTH = "both"
    CEILING = "ceiling"


class Severity(StrEnum):
    WARNING = "warning"
    HIGH = "high"
    CRITICAL = "critical"


class AlertStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class DeliveryStatus(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class LogEvent(Base):
    """Bounded raw-line sample: at most N per service per window, purged after retention."""

    __tablename__ = "log_events"
    __table_args__ = (
        Index("ix_log_events_ts", "ts"),
        Index("ix_log_events_service_ts", "service", "ts"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime)
    service: Mapped[str] = mapped_column(String(64))
    level: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(Text)
    signature: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    raw: Mapped[str] = mapped_column(Text)


class WindowStat(Base):
    """Exact per-service counts for one time window. Every line is counted here."""

    __tablename__ = "window_stats"
    __table_args__ = (
        UniqueConstraint("service", "window_start", "window_seconds", name="uq_window"),
        Index("ix_window_stats_service_start", "service", "window_start"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service: Mapped[str] = mapped_column(String(64))
    window_start: Mapped[datetime] = mapped_column(UTCDateTime)
    window_seconds: Mapped[int] = mapped_column(Integer)
    total: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    warnings: Mapped[int] = mapped_column(Integer, default=0)
    p95_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_hist: Mapped[list[int] | None] = mapped_column(JSON, nullable=True)
    new_signatures: Mapped[int] = mapped_column(Integer, default=0)
    # Errors whose signature was first seen within the novelty horizon (lasts beyond 1 window).
    novel_errors: Mapped[int] = mapped_column(Integer, default=0)
    flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)
    # What the detector compared this window with. Null if the window was not scored.
    baseline_error_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    trigger_error_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    sampled_lines: Mapped[int] = mapped_column(Integer, default=0)
    dropped_lines: Mapped[int] = mapped_column(Integer, default=0)

    @property
    def error_ratio(self) -> float:
        return self.errors / self.total if self.total else 0.0

    @property
    def window_end(self) -> datetime:
        return self.window_start + timedelta(seconds=self.window_seconds)


class ErrorSignature(Base):
    """Normalized error templates per service, for new-signature detection."""

    __tablename__ = "error_signatures"
    __table_args__ = (UniqueConstraint("service", "signature", name="uq_signature"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service: Mapped[str] = mapped_column(String(64))
    signature: Mapped[str] = mapped_column(String(255))
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime)
    count: Mapped[int] = mapped_column(Integer, default=0)


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alerts_status_opened", "status", "opened_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default=AlertStatus.OPEN)
    reason: Mapped[str] = mapped_column(Text)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    peak_error_ratio: Mapped[float] = mapped_column(Float, default=0.0)
    baseline_error_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    breach_windows: Mapped[int] = mapped_column(Integer, default=0)
    healthy_streak: Mapped[int] = mapped_column(Integer, default=0)
    delivery_status: Mapped[str] = mapped_column(String(16), default=DeliveryStatus.PENDING)
    sample_errors: Mapped[list[str]] = mapped_column(JSON, default=list)

    anomalies: Mapped[list["Anomaly"]] = relationship(back_populates="alert")
    deliveries: Mapped[list["WebhookDelivery"]] = relationship(
        back_populates="alert", cascade="all, delete-orphan", order_by="WebhookDelivery.id"
    )


class Anomaly(Base):
    __tablename__ = "anomalies"
    __table_args__ = (Index("ix_anomalies_service_start", "service", "window_start"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service: Mapped[str] = mapped_column(String(64))
    window_start: Mapped[datetime] = mapped_column(UTCDateTime)
    window_end: Mapped[datetime] = mapped_column(UTCDateTime)
    score: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(16))
    features: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    alert_id: Mapped[int | None] = mapped_column(
        ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True
    )

    alert: Mapped[Alert | None] = relationship(back_populates="anomalies")


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (Index("ix_webhook_deliveries_alert", "alert_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(String(512))
    attempt: Mapped[int] = mapped_column(Integer)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    response_snippet: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    alert: Mapped[Alert] = relationship(back_populates="deliveries")


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seed: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    watchdog_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    baseline_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
