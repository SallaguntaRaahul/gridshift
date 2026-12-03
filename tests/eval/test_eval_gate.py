"""CI eval gate (DESIGN.md §4): a frozen, real 24-month CISO slice; the production model must
beat seasonal-naive and must not regress more than 10% against the committed baseline."""

import json
from pathlib import Path

import pandas as pd
import pytest

from gridshift.ml import availability as av
from gridshift.ml.backtest import run
from gridshift.ml.features import build_rows, make_bundle
from gridshift.ml.model import baselines, production_model
from gridshift.regions import get_region

HERE = Path(__file__).parent
BASELINE = HERE / "baseline_metrics.json"
pytestmark = pytest.mark.eval


def _evaluate() -> dict[str, dict[str, float]]:
    grid = pd.read_parquet(HERE / "fixtures" / "ciso_grid.parquet")
    wx = pd.read_parquet(HERE / "fixtures" / "ciso_weather.parquet")
    region = get_region("CISO")
    rows = build_rows(make_bundle(grid, wx), region, av.issue_times("2025-01-01", "2026-11-27"))
    res = run(
        rows,
        pd.Timestamp("2026-10-01", tz="UTC"),
        pd.Timestamp("2026-11-27", tz="UTC"),
        make_models=lambda: [production_model(), *baselines()],
    )
    return {m: {k: v for k, v in res.metrics[m]["all"].items() if k != "n"} for m in res.metrics}


def test_eval_gate() -> None:
    metrics = _evaluate()
    model, naive = metrics["lgbm_quantile"], metrics["seasonal_naive"]
    assert model["mae"] < naive["mae"], f"model MAE {model['mae']:.1f} does not beat naive {naive['mae']:.1f}"
    assert 0.6 <= model["coverage_p10_p90"] <= 0.95, f"interval coverage {model['coverage_p10_p90']:.2f}"
    if BASELINE.exists():
        base = json.loads(BASELINE.read_text())["lgbm_quantile"]
        assert model["mae"] <= base["mae"] * 1.10, f"MAE regressed: {model['mae']:.2f} vs baseline {base['mae']:.2f}"
    else:  # first run writes the baseline to commit
        BASELINE.write_text(json.dumps(metrics, indent=2))
