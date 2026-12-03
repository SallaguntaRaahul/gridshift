"""Carbon-aware start-time selection.

Convention: each forecast point is the hour *ending* at ``valid_at`` (EIA convention).
A job of ``d`` hours that starts at ``S`` consumes the hours ending S+1h ... S+d·1h.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

Risk = Literal["p50", "p90"]
QCOLS = ("p10", "p50", "p90")


class ScheduleError(ValueError):
    """The request cannot be satisfied with the available forecast."""


@dataclass(frozen=True)
class WindowStats:
    start: pd.Timestamp
    p10: float
    p50: float
    p90: float


@dataclass(frozen=True)
class Plan:
    best: WindowStats
    run_now: WindowStats
    savings_pct_expected: float
    savings_pct_low: float  # conservative: best window at its p90 vs run-now at its p10
    savings_pct_high: float
    candidates: int


def window_means(values: np.ndarray, d: int) -> np.ndarray:
    """Mean of every contiguous length-d window, O(n) via cumulative sums."""
    if d <= 0:
        raise ValueError("duration must be positive")
    if len(values) < d:
        return np.empty(0)
    c = np.concatenate([[0.0], np.cumsum(values, dtype="float64")])
    out: np.ndarray = (c[d:] - c[:-d]) / d
    return out


def best_start_index(values: np.ndarray, d: int) -> int:
    """Index of the window with the lowest mean. Ties go to the earliest start (run sooner)."""
    means = window_means(values, d)
    if means.size == 0:
        raise ScheduleError("window shorter than job duration")
    return int(np.argmin(means))  # argmin returns the first minimum


def plan(
    forecast: pd.DataFrame,
    duration_h: int,
    earliest_start: pd.Timestamp,
    deadline: pd.Timestamp,
    risk: Risk = "p50",
) -> Plan:
    """Choose the start minimizing mean forecast intensity of the job's hours.

    ``forecast`` has columns valid_at (UTC, hour-ending), p10, p50, p90 on an hourly grid.
    """
    if duration_h < 1:
        raise ScheduleError("duration_hours must be >= 1")
    start0 = earliest_start.ceil("h")
    if start0 + pd.Timedelta(hours=duration_h) > deadline:
        raise ScheduleError("deadline leaves less time than the job duration")
    end = deadline.floor("h")
    f = forecast.sort_values("valid_at")
    f = f[(f["valid_at"] > start0) & (f["valid_at"] <= end)].reset_index(drop=True)
    expected = pd.date_range(start0 + pd.Timedelta(hours=1), end, freq="h", tz="UTC")
    if len(f) != len(expected) or not (f["valid_at"].to_numpy() == expected.to_numpy()).all():
        covered = forecast["valid_at"]
        raise ScheduleError(
            f"forecast covers {covered.min().isoformat()} to {covered.max().isoformat()}; "
            "earliest_start and deadline must fall inside it"
        )

    vals = {q: f[q].to_numpy(dtype="float64") for q in QCOLS}
    i = best_start_index(vals[risk], duration_h)
    means = {q: window_means(vals[q], duration_h) for q in QCOLS}

    def stats(idx: int) -> WindowStats:
        return WindowStats(start0 + pd.Timedelta(hours=idx), *(float(means[q][idx]) for q in QCOLS))

    best, now = stats(i), stats(0)

    def pct(a: float, b: float) -> float:
        return float(100.0 * (1.0 - a / b)) if b > 0 else 0.0

    return Plan(
        best=best,
        run_now=now,
        savings_pct_expected=pct(best.p50, now.p50),
        savings_pct_low=pct(best.p90, now.p10),
        savings_pct_high=pct(best.p10, now.p90),
        candidates=len(means["p50"]),
    )


# ---------------------------------------------------------------------------
# Scheduler backtest: decisions from forecasts, scored on what actually happened.
# ---------------------------------------------------------------------------


def backtest(
    preds: pd.DataFrame,
    tz: str,
    durations: tuple[int, ...] = (1, 2, 4, 8),
    window_h: int = 24,
    fixed_local_hour: int = 2,
) -> pd.DataFrame:
    """One simulated job per (issue, duration, forecast model).

    Each job may start at any hour in [issue, issue + window_h - d]. Returns actual mean
    intensity for: the forecast-chosen start, run-now, a fixed 02:00-local policy and the
    oracle (perfect hindsight).
    """
    out = []
    for (model, issue), g in preds.groupby(["model", "issue"], sort=False):
        g = g.sort_values("h")
        g = g[g["h"] <= window_h]
        if len(g) < window_h or g["y"].isna().any():
            continue
        y = g["y"].to_numpy(dtype="float64")
        p50 = g["p50"].to_numpy(dtype="float64")
        starts = pd.Timestamp(str(issue)) + pd.to_timedelta(np.arange(window_h), unit="h")
        local_hour = starts.tz_convert(tz).hour
        for d in durations:
            actual = window_means(y, d)
            chosen = best_start_index(p50, d)
            fixed_candidates = np.flatnonzero(local_hour[: len(actual)] == fixed_local_hour)
            fixed = int(fixed_candidates[0]) if fixed_candidates.size else 0
            out.append(
                {
                    "model": model,
                    "issue": issue,
                    "duration_h": d,
                    "chosen": actual[chosen],
                    "run_now": actual[0],
                    "fixed_2am": actual[fixed],
                    "oracle": float(actual.min()),
                }
            )
    return pd.DataFrame(out)


def summarize_backtest(jobs: pd.DataFrame) -> pd.DataFrame:
    """Per (model, duration): % CO2 reduction vs run-now and vs fixed 02:00, and share of oracle savings captured."""
    rows = []
    for (model, d), g in jobs.groupby(["model", "duration_h"]):
        now, chosen, oracle, fixed = g["run_now"].sum(), g["chosen"].sum(), g["oracle"].sum(), g["fixed_2am"].sum()
        rows.append(
            {
                "model": model,
                "duration_h": int(str(d)),
                "jobs": len(g),
                "reduction_vs_now_pct": 100 * (1 - chosen / now),
                "reduction_vs_2am_pct": 100 * (1 - chosen / fixed),
                "fixed_2am_vs_now_pct": 100 * (1 - fixed / now),
                "oracle_vs_now_pct": 100 * (1 - oracle / now),
                "oracle_capture_pct": 100 * (now - chosen) / (now - oracle) if now > oracle else float("nan"),
                "worse_than_now_pct": 100 * float((g["chosen"] > g["run_now"]).mean()),
            }
        )
    return pd.DataFrame(rows)
