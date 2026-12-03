"""Request/response models (the OpenAPI contract)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator


class Region(BaseModel):
    code: str
    name: str
    timezone: str


class ForecastPoint(BaseModel):
    valid_at: datetime = Field(description="End of the hour (UTC), EIA convention")
    p10: float
    p50: float
    p90: float


class ForecastResponse(BaseModel):
    ba: str
    issued_at: datetime
    data_through: datetime = Field(description="Last observed hour the forecast used")
    model_version: str
    stale: bool
    unit: Literal["kg_co2_per_mwh"] = "kg_co2_per_mwh"
    points: list[ForecastPoint]


class ScheduleRequest(BaseModel):
    ba: str = Field(min_length=2, max_length=8, examples=["CISO"])
    duration_hours: int = Field(ge=1, le=24, examples=[3])
    earliest_start: AwareDatetime | None = Field(default=None, description="Defaults to now")
    deadline: AwareDatetime
    risk: Literal["p50", "p90"] = Field(
        default="p50", description="p50 minimizes expected intensity; p90 minimizes the pessimistic case"
    )

    @model_validator(mode="after")
    def _order(self) -> ScheduleRequest:
        if self.earliest_start is not None and self.deadline <= self.earliest_start:
            raise ValueError("deadline must be after earliest_start")
        return self


class WindowOut(BaseModel):
    start: datetime
    end: datetime
    avg_p10: float
    avg_p50: float
    avg_p90: float


class Savings(BaseModel):
    expected: float = Field(description="% lower intensity than running now, using medians")
    low: float = Field(description="Conservative bound: best window at p90 vs run-now at p10")
    high: float


class ScheduleResponse(BaseModel):
    ba: str
    best: WindowOut
    run_now: WindowOut
    savings_pct: Savings
    candidates_considered: int
    risk: str
    forecast_issued_at: datetime
    model_version: str
    stale: bool


class BacktestResponse(BaseModel):
    ba: str
    results: list[dict[str, Any]]
