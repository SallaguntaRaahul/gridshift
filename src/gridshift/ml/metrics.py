"""Forecast evaluation metrics."""

from __future__ import annotations

import numpy as np

from gridshift.ml.model import QUANTILES

HORIZON_BUCKETS = ((1, 12), (13, 24), (25, 48))


def pinball(y: np.ndarray, q: np.ndarray) -> float:
    losses = []
    for j, a in enumerate(QUANTILES):
        d = y - q[:, j]
        losses.append(np.mean(np.maximum(a * d, (a - 1) * d)))
    return float(np.mean(losses))


def score(y: np.ndarray, q: np.ndarray) -> dict[str, float]:
    ok = ~np.isnan(y)
    y, q = y[ok], q[ok]
    if len(y) == 0:
        return {"n": 0}
    err = q[:, 1] - y
    pos = y > 1.0
    return {
        "n": len(y),
        "mae": float(np.mean(np.abs(err))),
        "rmse": float(np.sqrt(np.mean(err**2))),
        "mape_pct": float(np.mean(np.abs(err[pos]) / y[pos]) * 100),
        "bias": float(np.mean(err)),
        "pinball": pinball(y, q),
        "coverage_p10_p90": float(np.mean((y >= q[:, 0]) & (y <= q[:, 2]))),
        "interval_width": float(np.mean(q[:, 2] - q[:, 0])),
    }


def score_by_horizon(y: np.ndarray, q: np.ndarray, h: np.ndarray) -> dict[str, dict[str, float]]:
    out = {"all": score(y, q)}
    for lo, hi in HORIZON_BUCKETS:
        m = (h >= lo) & (h <= hi)
        out[f"h{lo:02d}_{hi:02d}"] = score(y[m], q[m])
    return out
