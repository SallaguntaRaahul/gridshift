"""Command-line entry point: ``gridshift <command>``."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable

import pandas as pd
from sqlalchemy import Engine

from gridshift.config import Settings, get_settings
from gridshift.db import core as db
from gridshift.logging import configure_logging, get_logger

log = get_logger(__name__)


def _for_each(regions: list[str], step: Callable[[str], object], what: str) -> int:
    """Run a step per region; one failing region must not block the others."""
    failures = 0
    for ba in regions:
        try:
            step(ba)
        except Exception:
            log.exception(f"{what}.failed", ba=ba)
            failures += 1
    return failures


def daily(engine: Engine, settings: Settings, regions: list[str]) -> int:
    """The worker's daily job: refresh data, retrain, publish forecasts."""
    from gridshift import pipeline

    today = pd.Timestamp.now(tz="UTC").normalize()
    recent = (today - pd.Timedelta(days=10)).date().isoformat()
    ahead = (today + pd.Timedelta(days=3)).date().isoformat()

    def refresh(ba: str) -> None:
        pipeline.ingest_eia(engine, settings, ba)
        pipeline.ingest_weather_history(engine, settings, ba, recent, ahead)
        pipeline.ingest_weather_live(engine, settings, ba)

    failures = _for_each(regions, refresh, "daily.refresh")
    failures += _for_each(regions, lambda ba: pipeline.train_and_forecast(engine, settings, ba), "daily.forecast")
    return failures


def seconds_until_next_run(now: pd.Timestamp, hour_utc: int, minute: int = 15) -> float:
    nxt = now.normalize() + pd.Timedelta(hours=hour_utc, minutes=minute)
    if nxt <= now:
        nxt += pd.Timedelta(days=1)
    return (nxt - now).total_seconds()


def worker(engine: Engine, settings: Settings, regions: list[str]) -> None:
    """Run once at start-up if any region lacks a forecast, then daily after EIA's refresh, with retries."""
    from gridshift.ml.availability import ISSUE_HOUR_UTC

    fresh = db.freshness(engine)
    if any(fresh.get(ba, {}).get("forecast_issued_at") is None for ba in regions):
        daily(engine, settings, regions)
    while True:
        wait = seconds_until_next_run(pd.Timestamp.now(tz="UTC"), ISSUE_HOUR_UTC)
        log.info("worker.sleeping", seconds=round(wait))
        time.sleep(wait)
        for attempt in range(6):
            if daily(engine, settings, regions) == 0:
                break
            log.warning("worker.retry", attempt=attempt + 1)
            time.sleep(30 * 60)


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)

    p = argparse.ArgumentParser(prog="gridshift", description="Carbon-intensity forecasting for US grids")
    p.add_argument(
        "--regions",
        type=lambda v: [r.strip().upper() for r in v.split(",") if r.strip()],
        default=None,
        help="comma-separated balancing authority codes, e.g. CISO,ERCO (default: all)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="apply database migrations")
    ing = sub.add_parser("ingest", help="ingest EIA-930 and weather data")
    ing.add_argument("--no-download", action="store_true", help="reuse workbooks already in data/raw")
    ing.add_argument("--weather-start", default=None, help="backfill archived weather forecasts from this date")
    ing.add_argument("--skip-weather", action="store_true")
    sub.add_parser("forecast", help="train on all published data and publish the current forecast")
    bt = sub.add_parser("backtest", help="rolling-origin forecast + scheduler backtest")
    bt.add_argument("--start", default="2025-12-01", help="first test issue date")
    bt.add_argument("--end", default=None)
    bt.add_argument("--report", default="reports", help="directory for JSON/Markdown results")
    sub.add_parser("daily", help="refresh data and publish forecasts once")
    sub.add_parser("worker", help="run the daily job forever (container entry point)")
    args = p.parse_args(argv)

    engine = db.make_engine(settings.database_url)
    db.migrate(engine)
    if args.cmd == "migrate":
        return 0

    from gridshift import pipeline

    regions: list[str] = args.regions or [r.upper() for r in settings.regions]

    if args.cmd == "ingest":

        def step(ba: str) -> None:
            pipeline.ingest_eia(engine, settings, ba, download=not args.no_download)
            if not args.skip_weather:
                if args.weather_start:
                    pipeline.ingest_weather_history(engine, settings, ba, args.weather_start)
                pipeline.ingest_weather_live(engine, settings, ba)

        return 1 if _for_each(regions, step, "ingest") else 0

    if args.cmd == "forecast":
        out = [pipeline.train_and_forecast(engine, settings, ba) for ba in regions]
        print(json.dumps(out, default=str, indent=2))
        return 0

    if args.cmd == "backtest":
        from gridshift.report import run_reports

        run_reports(engine, settings, regions, args.start, args.end, args.report)
        return 0

    if args.cmd == "daily":
        return 1 if daily(engine, settings, regions) else 0

    if args.cmd == "worker":
        worker(engine, settings, regions)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
