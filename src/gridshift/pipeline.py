"""Orchestration of the batch steps the worker runs (ingest, train, forecast, backtest)."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
from sqlalchemy import Engine, text

from gridshift.clean import clean, quality_summary
from gridshift.config import Settings
from gridshift.db import core as db
from gridshift.ingest import eia, weather
from gridshift.logging import get_logger
from gridshift.ml import availability, backtest, features
from gridshift.ml.model import production_model
from gridshift.regions import get_region

log = get_logger(__name__)


def ingest_eia(engine: Engine, settings: Settings, ba: str, download: bool = True) -> dict[str, Any]:
    try:
        if download:
            eia.download_workbook(ba, settings.eia_workbook_url, settings.raw_dir, settings.http_timeout_s)
        path = settings.raw_dir / f"{ba}.xlsx"
        frame = clean(eia.parse_workbook(path, ba, settings.history_start))
        n = db.upsert_grid_hourly(engine, frame)
        summary = {"upserted": n, **quality_summary(frame)}
        db.log_ingest(engine, "eia", ba, "ok", summary)
        log.info("ingest.eia.done", ba=ba, **summary)
        return summary
    except Exception as exc:
        db.log_ingest(engine, "eia", ba, "error", {"error": repr(exc)})
        log.exception("ingest.eia.failed", ba=ba)
        raise


def ingest_weather_history(engine: Engine, settings: Settings, ba: str, start: str, end: str | None = None) -> int:
    region = get_region(ba)
    end = end or (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=1)).date().isoformat()
    total = 0
    for s, e in weather.month_chunks(start, end):
        df = weather.fetch_previous_runs(region, s, e, settings.open_meteo_url)
        total += db.upsert_weather(engine, df)
    db.log_ingest(engine, "weather_history", ba, "ok", {"rows": total, "start": start, "end": end})
    return total


def ingest_weather_live(engine: Engine, settings: Settings, ba: str) -> int:
    df = weather.fetch_live(get_region(ba), settings.open_meteo_live_url)
    n = db.upsert_weather(engine, df)
    db.log_ingest(engine, "weather_live", ba, "ok", {"rows": n})
    return n


# ---------------------------------------------------------------------------
# Modelling steps
# ---------------------------------------------------------------------------

TRAIN_START = "2024-02-01"  # first month with complete archived weather forecasts


def load_bundle(engine: Engine, ba: str, start: str = "2023-06-01") -> features.SeriesBundle:
    grid = db.read_grid_hourly(engine, ba, pd.Timestamp(start, tz="UTC"))
    wx = db.read_weather(engine, ba, pd.Timestamp(start, tz="UTC"))
    return features.make_bundle(grid, wx)


def build_training_rows(bundle: features.SeriesBundle, ba: str, end: pd.Timestamp, horizon_h: int) -> pd.DataFrame:
    region = get_region(ba)
    issues = availability.issue_times(TRAIN_START, end)
    rows = features.build_rows(bundle, region, issues, horizon_h)
    features.assert_no_leakage(rows, bundle, region.tz)
    return rows


def run_backtest(
    engine: Engine,
    settings: Settings,
    ba: str,
    test_start: str,
    test_end: str | None = None,
    freq: str = "MS",
) -> backtest.BacktestResult:
    end = pd.Timestamp(test_end, tz="UTC") if test_end else pd.Timestamp.now(tz="UTC")
    bundle = load_bundle(engine, ba)
    rows = build_training_rows(bundle, ba, end, settings.forecast_horizon_h)
    res = backtest.run(rows, pd.Timestamp(test_start, tz="UTC"), end, freq)
    settings.cache_dir.mkdir(parents=True, exist_ok=True)
    res.predictions.to_parquet(settings.cache_dir / f"backtest_{ba}.parquet", index=False)
    period = (str(pd.Timestamp(test_start).date()), str(end.date()))
    with db.transaction(engine) as conn:
        for model_name, m in res.metrics.items():
            conn.execute(
                text(
                    "INSERT INTO backtest_result(ba, kind, model, period_start, period_end, metrics) "
                    "VALUES (:ba, 'forecast', :m, :s, :e, CAST(:j AS JSONB))"
                ),
                {"ba": ba, "m": model_name, "s": period[0], "e": period[1], "j": json.dumps(m)},
            )
    log.info("backtest.done", ba=ba, seconds=round(res.seconds, 1), refits=res.refits)
    return res


def current_issue(now: pd.Timestamp | None = None) -> pd.Timestamp:
    now = now or pd.Timestamp.now(tz="UTC")
    issue = now.normalize() + pd.Timedelta(hours=availability.ISSUE_HOUR_UTC)
    return issue if issue <= now else issue - pd.Timedelta(days=1)


def train_and_forecast(engine: Engine, settings: Settings, ba: str, now: pd.Timestamp | None = None) -> dict[str, Any]:
    """Train on everything published by the current issue time, forecast, and publish atomically."""
    issue = current_issue(now)
    region = get_region(ba)
    bundle = load_bundle(engine, ba)
    rows = build_training_rows(bundle, ba, issue - pd.Timedelta(days=1), settings.forecast_horizon_h)
    train = rows[(rows["y_published_at"] <= issue) & rows["y"].notna()]
    model = production_model().fit(train)
    version = f"lgbm-q-{issue:%Y%m%d}"
    model.save(settings.model_dir / ba / version, version)

    live = features.build_rows(
        bundle, region, pd.DatetimeIndex([issue]), settings.forecast_horizon_h, live_weather=True
    )
    q = model.predict(live)
    dt = availability.data_through(issue, region.tz)
    last_obs = bundle.intensity.loc[:dt].last_valid_index()
    observed_through = pd.Timestamp(str(last_obs)) if last_obs is not None else dt
    run_id = publish_forecast(engine, ba, issue, observed_through, version, live["t"], q)
    log.info("forecast.published", ba=ba, run_id=run_id, version=version, train_rows=len(train))
    return {"ba": ba, "run_id": run_id, "version": version, "issued_at": issue, "train_rows": len(train)}


def publish_forecast(
    engine: Engine,
    ba: str,
    issued_at: pd.Timestamp,
    data_through: pd.Timestamp,
    version: str,
    valid_at: pd.Series,
    q: Any,
) -> int:
    """Insert a run and its points, then flip ``is_current`` — all in one transaction."""
    with db.transaction(engine) as conn:
        run_id = conn.execute(
            text(
                "INSERT INTO forecast_run(ba, issued_at, data_through, model_version) "
                "VALUES (:ba, :i, :d, :v) RETURNING id"
            ),
            {"ba": ba, "i": issued_at.to_pydatetime(), "d": pd.Timestamp(data_through).to_pydatetime(), "v": version},
        ).scalar_one()
        conn.execute(
            text("INSERT INTO forecast_point(run_id, valid_at, p10, p50, p90) VALUES (:r, :t, :a, :b, :c)"),
            [
                {"r": run_id, "t": pd.Timestamp(t).to_pydatetime(), "a": float(a), "b": float(b), "c": float(c)}
                for t, (a, b, c) in zip(valid_at, q, strict=True)
            ],
        )
        conn.execute(text("UPDATE forecast_run SET is_current = false WHERE ba = :ba AND is_current"), {"ba": ba})
        conn.execute(text("UPDATE forecast_run SET is_current = true WHERE id = :r"), {"r": run_id})
    return int(run_id)
