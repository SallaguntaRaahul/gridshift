"""Command-line entry point: ``gridshift <command>``."""

from __future__ import annotations

import argparse
import sys

from gridshift.config import get_settings
from gridshift.db import core as db
from gridshift.logging import configure_logging, get_logger

log = get_logger(__name__)


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)

    p = argparse.ArgumentParser(prog="gridshift")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="apply database migrations")
    ing = sub.add_parser("ingest", help="ingest EIA-930 and weather data")
    ing.add_argument("--regions", nargs="*", default=None)
    ing.add_argument("--no-download", action="store_true", help="reuse workbooks already in data/raw")
    ing.add_argument("--weather-start", default=None, help="backfill archived weather forecasts from this date")
    ing.add_argument("--skip-weather", action="store_true")
    args = p.parse_args(argv)

    engine = db.make_engine(settings.database_url)
    if args.cmd == "migrate":
        db.migrate(engine)
        return 0

    from gridshift import pipeline

    regions = [r.upper() for r in (args.regions or settings.regions)]
    db.migrate(engine)
    if args.cmd == "ingest":
        failures = 0
        for ba in regions:
            try:
                pipeline.ingest_eia(engine, settings, ba, download=not args.no_download)
                if not args.skip_weather:
                    if args.weather_start:
                        pipeline.ingest_weather_history(engine, settings, ba, args.weather_start)
                    pipeline.ingest_weather_live(engine, settings, ba)
            except Exception:  # keep going: one bad region must not block the others
                failures += 1
        return 1 if failures else 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
