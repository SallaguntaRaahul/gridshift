"""End-to-end on real data: fixture -> Postgres -> train -> publish -> API, and backtest -> report."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from gridshift import pipeline
from gridshift.api.app import create_app
from gridshift.api.repo import Repo
from gridshift.clean import Quality
from gridshift.config import Settings
from gridshift.db import core as db
from gridshift.report import run_reports

FIX = Path(__file__).parents[1] / "eval" / "fixtures"
pytestmark = pytest.mark.integration


@pytest.fixture
def loaded(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Engine:
    grid = pd.read_parquet(FIX / "ciso_grid.parquet")
    for c in db.GRID_COLUMNS:
        if c not in grid:
            grid[c] = np.nan
    grid["quality_flag"] = np.where(grid["intensity_kg_mwh"].isna(), int(Quality.MISSING), 0)
    db.upsert_grid_hourly(engine, grid)
    db.upsert_weather(engine, pd.read_parquet(FIX / "ciso_weather.parquet"))
    monkeypatch.setattr(pipeline, "TRAIN_START", "2025-01-01")
    return engine


def test_train_publish_and_serve(loaded: Engine, tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path, log_json=False)
    now = pd.Timestamp("2026-11-20T19:00Z")
    out = pipeline.train_and_forecast(loaded, settings, "CISO", now=now)
    assert out["version"] == "lgbm-q-20261120"
    assert (tmp_path / "models" / "CISO" / out["version"] / "meta.json").exists()

    # Second publish flips is_current atomically.
    out2 = pipeline.train_and_forecast(loaded, settings, "CISO", now=now + pd.Timedelta(days=1))
    with loaded.connect() as conn:
        current = conn.execute(text("SELECT id FROM forecast_run WHERE ba='CISO' AND is_current")).scalars().all()
    assert current == [out2["run_id"]]

    app = create_app(settings, repo=Repo(loaded, cache_ttl_s=0))
    with TestClient(app) as c:
        body = c.get("/v1/forecast/CISO?include_past=true").json()
        assert len(body["points"]) == 48
        assert body["stale"] is True  # issued in Nov 2026 relative to the wall clock: flagged, still served
        p = body["points"]
        assert all(x["p10"] <= x["p50"] <= x["p90"] for x in p)
        assert c.get("/v1/actuals/CISO?hours=24").json()["points"]


def test_backtest_report(loaded: Engine, tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path, log_json=False)
    summary = run_reports(loaded, settings, ["CISO"], "2026-11-01", "2026-11-25", str(tmp_path / "reports"))
    s = summary["CISO"]
    assert set(s["forecast"]) == {"lgbm_quantile", "seasonal_naive", "profile_7d"}
    assert {r["duration_h"] for r in s["scheduler"]} == {1, 2, 4, 8}
    md = (tmp_path / "reports" / "RESULTS.md").read_text()
    assert "| CISO |" in md and "Oracle" in md
    assert json.loads((tmp_path / "reports" / "backtest_CISO.json").read_text())["period"][0] == "2026-11-01"
    with loaded.connect() as conn:
        kinds = conn.execute(text("SELECT DISTINCT kind FROM backtest_result")).scalars().all()
    assert set(kinds) == {"forecast", "scheduler"}
