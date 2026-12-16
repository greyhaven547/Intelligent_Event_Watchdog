"""Typed settings loaded from environment variables (prefix WATCHDOG_) and an optional .env file."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_WEBHOOK_URL = "http://127.0.0.1:8000/api/v1/sim/webhook-sink"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WATCHDOG_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Runtime
    database_url: str = "sqlite:///./data/watchdog.db"
    log_level: str = "INFO"
    host: str = "127.0.0.1"
    port: int = 8000

    # Windows and detection (ADR 0003)
    demo_mode: bool = False
    window_seconds: int = Field(60, ge=1)
    demo_window_seconds: int = Field(5, ge=1)
    consecutive_windows: int = Field(2, ge=1)
    demo_consecutive_windows: int = Field(3, ge=1)

    # Detection thresholds (ADR 0003). Reasons are in docs/adr/0003-layered-detection.md.
    z_threshold: float = Field(4.0, gt=0)
    ewma_alpha: float = Field(0.3, gt=0, le=1)
    ewma_threshold: float = Field(3.0, gt=0)
    min_delta: float = Field(0.02, ge=0)
    min_requests: int = Field(5, ge=1)
    baseline_windows: int = Field(60, ge=5)
    min_history: int = Field(10, ge=3)
    novelty_horizon_seconds: int = Field(600, ge=0)
    min_novel_errors: int = Field(2, ge=1)
    iforest_train_windows: int = Field(240, ge=10)
    iforest_min_train: int = Field(30, ge=10)
    iforest_retrain_every: int = Field(60, ge=1)
    iforest_contamination: float = Field(0.01, gt=0, le=0.5)
    iforest_trees: int = Field(100, ge=10)
    fixed_threshold: float = Field(0.05, gt=0, le=1)  # evaluation baseline only

    # Background worker
    worker_enabled: bool = True
    worker_interval_seconds: float = Field(1.0, gt=0)
    window_grace_seconds: float = Field(2.0, ge=0)
    purge_interval_seconds: int = Field(600, ge=1)

    # Generator (ADR 0001)
    live_generator: bool = False  # stream simulated logs in-process (demo)
    backfill_hours: float = Field(2.0, ge=0)
    demo_backfill_hours: float = Field(0.5, ge=0)  # shorter, so a demo starts quickly
    generator_seed: int = 42
    generator_rate_scale: float = Field(1.0, gt=0)
    demo_generator_rate_scale: float = Field(10.0, gt=0)  # 5 s windows need more lines to score

    # Retention (ADR 0002)
    sample_per_window: int = Field(20, ge=0)
    raw_retention_hours: int = Field(24, ge=1)
    stats_retention_days: int = Field(30, ge=1)

    # Alerting (ADR 0004)
    alert_cooldown_seconds: int = Field(600, ge=0)
    demo_alert_cooldown_seconds: int = Field(60, ge=0)
    resolve_windows: int = Field(5, ge=1)
    error_ceiling: float = Field(0.5, gt=0, le=1)
    ceiling_min_seconds: int = Field(10, ge=1)  # breach must last this long (1 window at 60 s)
    ceiling_min_errors: int = Field(5, ge=1)
    severity_high_ratio: float = Field(0.10, gt=0, le=1)
    severity_critical_ratio: float = Field(0.25, gt=0, le=1)
    severity_long_windows: int = Field(15, ge=1)

    # Webhook (ADR 0005)
    webhook_url: str = DEFAULT_WEBHOOK_URL
    webhook_secret: str = "dev-secret-change-me"
    webhook_max_attempts: int = Field(3, ge=1)
    webhook_timeout_seconds: float = Field(5.0, gt=0)
    webhook_backoff_seconds: float = Field(1.0, ge=0)  # doubles after each failed attempt
    webhook_tolerance_seconds: int = Field(300, ge=1)  # sink rejects older signatures (replay)

    # Optional LLM explainer (ADR 0006)
    llm_enabled: bool = False

    # Effective values: demo mode swaps in the short-window settings.
    @property
    def effective_window_seconds(self) -> int:
        return self.demo_window_seconds if self.demo_mode else self.window_seconds

    @property
    def effective_consecutive_windows(self) -> int:
        return self.demo_consecutive_windows if self.demo_mode else self.consecutive_windows

    @property
    def effective_backfill_hours(self) -> float:
        return self.demo_backfill_hours if self.demo_mode else self.backfill_hours

    @property
    def effective_generator_rate_scale(self) -> float:
        return self.demo_generator_rate_scale if self.demo_mode else self.generator_rate_scale

    @property
    def effective_alert_cooldown_seconds(self) -> int:
        return self.demo_alert_cooldown_seconds if self.demo_mode else self.alert_cooldown_seconds


@lru_cache
def get_settings() -> Settings:
    return Settings()
