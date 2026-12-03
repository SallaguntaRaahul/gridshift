"""Orchestration of the batch steps the worker runs (ingest, train, forecast, backtest)."""

from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import Engine

from gridshift.clean import clean, quality_summary
from gridshift.config import Settings
from gridshift.db import core as db
from gridshift.ingest import eia, weather
from gridshift.logging import get_logger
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

