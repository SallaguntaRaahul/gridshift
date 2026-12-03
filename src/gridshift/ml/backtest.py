"""Rolling-origin backtest with an availability-aware training cut (ADR-005).

At each refit date R the model trains on every row whose target value was *published*
by R (not merely whose issue time precedes R), then forecasts every issue in [R, next R).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from gridshift.logging import get_logger
from gridshift.ml.metrics import score_by_horizon
from gridshift.ml.model import Forecaster, baselines, production_model

log = get_logger(__name__)


@dataclass
class BacktestResult:
    predictions: pd.DataFrame  # issue, h, t, y, model, p10, p50, p90
    metrics: dict[str, dict[str, dict[str, float]]]  # model -> horizon bucket -> metric
    refits: int
    seconds: float


def refit_dates(test_start: pd.Timestamp, test_end: pd.Timestamp, freq: str = "MS") -> list[pd.Timestamp]:
    dates = list(pd.date_range(test_start, test_end, freq=freq, tz="UTC"))
    if not dates or dates[0] > test_start:
        dates.insert(0, test_start)
    return dates


def run(
    rows: pd.DataFrame,
    test_start: pd.Timestamp,
    test_end: pd.Timestamp,
    freq: str = "MS",
    make_models: Callable[[], list[Forecaster]] | None = None,
) -> BacktestResult:
    make_models = make_models or (lambda: [production_model(), *baselines()])
    t0 = time.perf_counter()
    dates = refit_dates(test_start, test_end, freq)
    out: list[pd.DataFrame] = []
    for i, r in enumerate(dates):
        nxt = dates[i + 1] if i + 1 < len(dates) else test_end + pd.Timedelta(seconds=1)
        train = rows[(rows["y_published_at"] <= r) & rows["y"].notna()]
        test = rows[(rows["issue"] >= r) & (rows["issue"] < nxt)]
        if test.empty or len(train) < 1000:
            continue
        for m in make_models():
            m.fit(train)
            q = m.predict(test)
            out.append(
                pd.DataFrame(
                    {
                        "issue": test["issue"].to_numpy(),
                        "h": test["h"].to_numpy(),
                        "t": test["t"].to_numpy(),
                        "y": test["y"].to_numpy(),
                        "model": m.name,
                        "p10": q[:, 0],
                        "p50": q[:, 1],
                        "p90": q[:, 2],
                    }
                )
            )
        log.info("backtest.refit", refit=str(r.date()), train_rows=len(train), test_rows=len(test))
    preds = pd.concat(out, ignore_index=True) if out else pd.DataFrame()
    metrics: dict[str, dict[str, dict[str, float]]] = {}
    for name, g in preds.groupby("model"):
        metrics[str(name)] = score_by_horizon(
            g["y"].to_numpy(dtype="float64"), g[["p10", "p50", "p90"]].to_numpy(), g["h"].to_numpy()
        )
    return BacktestResult(preds, metrics, len(dates), time.perf_counter() - t0)


def skill_vs(metrics: dict[str, dict[str, dict[str, float]]], model: str, baseline: str) -> float:
    """MAE skill score: 1 - MAE_model / MAE_baseline (positive = model is better)."""
    return float(1 - metrics[model]["all"]["mae"] / metrics[baseline]["all"]["mae"])


def monthly_mae(preds: pd.DataFrame) -> pd.DataFrame:
    p = preds.dropna(subset=["y"]).copy()
    p["month"] = pd.to_datetime(p["issue"]).dt.strftime("%Y-%m")
    p["ae"] = np.abs(p["p50"] - p["y"])
    return p.pivot_table(index="month", columns="model", values="ae", aggfunc="mean")
