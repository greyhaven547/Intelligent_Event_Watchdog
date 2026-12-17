"""Latest result of `uv run watchdog eval`."""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from event_watchdog.api.deps import SessionDep
from event_watchdog.models import EvalRun

router = APIRouter(prefix="/api/v1/eval", tags=["evaluation"])


class EvalRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int
    seed: int
    created_at: datetime
    watchdog: dict[str, Any] = Field(validation_alias="watchdog_metrics")
    baseline: dict[str, Any] = Field(validation_alias="baseline_metrics")
    config: dict[str, Any]


@router.get("/latest", response_model=EvalRunOut)
def latest_run(session: SessionDep) -> EvalRun:
    run = session.scalar(select(EvalRun).order_by(EvalRun.id.desc()).limit(1))
    if run is None:
        raise HTTPException(404, "no evaluation has been run yet")
    return run
