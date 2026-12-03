"""Database engine, plain-SQL migrations and the data-access functions the app uses.

Plain SQL instead of an ORM: the schema is small, the hot paths are bulk upserts and
range reads, and explicit SQL keeps the indexes and ON CONFLICT semantics visible.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from importlib import resources
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import Connection, Engine, create_engine, text

from gridshift.logging import get_logger
from gridshift.regions import REGIONS

log = get_logger(__name__)

GRID_COLUMNS: tuple[str, ...] = (
    "demand_mwh",
    "demand_fcst_mwh",
    "net_gen_mwh",
    "positive_gen_mwh",
    "co2_tonnes",
    "eia_intensity_lbs_kwh",
    "gen_coal_mwh",
    "gen_gas_mwh",
    "gen_nuclear_mwh",
    "gen_oil_mwh",
    "gen_hydro_mwh",
    "gen_solar_mwh",
    "gen_wind_mwh",
    "gen_other_mwh",
    "intensity_kg_mwh",
    "quality_flag",
)


def make_engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)


@contextmanager
def transaction(engine: Engine) -> Iterator[Connection]:
    with engine.begin() as conn:
        yield conn


def migrate(engine: Engine) -> list[str]:
    """Apply any migration files not yet recorded in ``schema_migrations``. Idempotent."""
    applied: list[str] = []
    files = sorted(
        (p for p in resources.files("gridshift.db.migrations").iterdir() if p.name.endswith(".sql")),
        key=lambda p: p.name,
    )
    with transaction(engine) as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(727274)"))  # serialize concurrent migrators
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
        )
        done = {r[0] for r in conn.execute(text("SELECT name FROM schema_migrations"))}
        for f in files:
            if f.name in done:
                continue
            conn.exec_driver_sql(f.read_text())
            conn.execute(text("INSERT INTO schema_migrations(name) VALUES (:n)"), {"n": f.name})
            applied.append(f.name)
        _seed_regions(conn)
    if applied:
        log.info("db.migrated", applied=applied)
    return applied


def _seed_regions(conn: Connection) -> None:
    for r in REGIONS.values():
        conn.execute(
            text(
                "INSERT INTO balancing_authority(code, name, tz, weather_points) "
                "VALUES (:c, :n, :tz, CAST(:wp AS JSONB)) "
                "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name, tz = EXCLUDED.tz, "
                "weather_points = EXCLUDED.weather_points"
            ),
            {
                "c": r.code,
                "n": r.name,
                "tz": r.tz,
                "wp": json.dumps([{"name": p.name, "lat": p.lat, "lon": p.lon} for p in r.points]),
            },
        )


def _records(df: pd.DataFrame, cols: Sequence[str]) -> list[dict[str, Any]]:
    sub = df[list(cols)].astype(object).where(df[list(cols)].notna(), None)
    recs: list[dict[str, Any]] = [{str(k): v for k, v in r.items()} for r in sub.to_dict(orient="records")]
    for rec in recs:
        for k, v in rec.items():
            if isinstance(v, np.generic):
                rec[k] = v.item()
            elif isinstance(v, pd.Timestamp):
                rec[k] = v.to_pydatetime()
    return recs


def upsert_grid_hourly(engine: Engine, df: pd.DataFrame, chunk: int = 5_000) -> int:
    """Idempotent upsert. ``revisions`` counts upstream changes to an already-ingested CO2 value."""
    if df.empty:
        return 0
    cols = ("ba", "ts_utc", *GRID_COLUMNS)
    set_clause = ", ".join(f"{c} = EXCLUDED.{c}" for c in GRID_COLUMNS)
    sql = text(
        f"INSERT INTO grid_hourly ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)}) "
        f"ON CONFLICT (ba, ts_utc) DO UPDATE SET {set_clause}, "
        "revisions = grid_hourly.revisions + CASE WHEN grid_hourly.co2_tonnes IS NOT NULL "
        "AND EXCLUDED.co2_tonnes IS DISTINCT FROM grid_hourly.co2_tonnes THEN 1 ELSE 0 END, "
        "ingested_at = now() "
        "WHERE (grid_hourly.co2_tonnes, grid_hourly.positive_gen_mwh, grid_hourly.demand_fcst_mwh, "
        "grid_hourly.quality_flag) IS DISTINCT FROM "
        "(EXCLUDED.co2_tonnes, EXCLUDED.positive_gen_mwh, EXCLUDED.demand_fcst_mwh, EXCLUDED.quality_flag)"
    )
    recs = _records(df, cols)
    with transaction(engine) as conn:
        for i in range(0, len(recs), chunk):
            conn.execute(sql, recs[i : i + chunk])
    return len(recs)


def read_grid_hourly(
    engine: Engine, ba: str, start: pd.Timestamp | None = None, end: pd.Timestamp | None = None
) -> pd.DataFrame:
    q = "SELECT * FROM grid_hourly WHERE ba = :ba"
    params: dict[str, Any] = {"ba": ba}
    if start is not None:
        q += " AND ts_utc >= :start"
        params["start"] = start.to_pydatetime()
    if end is not None:
        q += " AND ts_utc <= :end"
        params["end"] = end.to_pydatetime()
    q += " ORDER BY ts_utc"
    with engine.connect() as conn:
        df = pd.read_sql(text(q), conn, params=params)
    if not df.empty:
        df["ts_utc"] = pd.to_datetime(df["ts_utc"], utc=True)
    return df


def upsert_weather(engine: Engine, df: pd.DataFrame, chunk: int = 5_000) -> int:
    if df.empty:
        return 0
    cols = ("ba", "point", "valid_at", "lead_days", "temp_c", "wind100_kmh", "shortwave_wm2")
    sql = text(
        f"INSERT INTO weather_forecast ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)}) "
        "ON CONFLICT (ba, point, lead_days, valid_at) DO UPDATE SET temp_c = EXCLUDED.temp_c, "
        "wind100_kmh = EXCLUDED.wind100_kmh, shortwave_wm2 = EXCLUDED.shortwave_wm2, fetched_at = now()"
    )
    recs = _records(df, cols)
    with transaction(engine) as conn:
        for i in range(0, len(recs), chunk):
            conn.execute(sql, recs[i : i + chunk])
    return len(recs)


def read_weather(
    engine: Engine, ba: str, start: pd.Timestamp | None = None, lead_days: Sequence[int] | None = None
) -> pd.DataFrame:
    q = "SELECT ba, point, valid_at, lead_days, temp_c, wind100_kmh, shortwave_wm2 FROM weather_forecast WHERE ba = :ba"
    params: dict[str, Any] = {"ba": ba}
    if start is not None:
        q += " AND valid_at >= :start"
        params["start"] = start.to_pydatetime()
    if lead_days is not None:
        q += " AND lead_days = ANY(:leads)"
        params["leads"] = list(lead_days)
    with engine.connect() as conn:
        df = pd.read_sql(text(q), conn, params=params)
    if not df.empty:
        df["valid_at"] = pd.to_datetime(df["valid_at"], utc=True)
    return df


def log_ingest(engine: Engine, source: str, ba: str | None, status: str, detail: dict[str, Any]) -> None:
    with transaction(engine) as conn:
        conn.execute(
            text("INSERT INTO ingest_log(source, ba, status, detail) VALUES (:s, :b, :st, CAST(:d AS JSONB))"),
            {"s": source, "b": ba, "st": status, "d": json.dumps(detail, default=str)},
        )


def freshness(engine: Engine) -> dict[str, dict[str, Any]]:
    """Per-BA: last hour with observed intensity and the current forecast's issue time."""
    sql = text(
        """
        SELECT b.code,
               (SELECT max(ts_utc) FROM grid_hourly g
                 WHERE g.ba = b.code AND g.intensity_kg_mwh IS NOT NULL) AS data_through,
               (SELECT issued_at FROM forecast_run f WHERE f.ba = b.code AND f.is_current) AS forecast_issued_at
        FROM balancing_authority b ORDER BY b.code
        """
    )
    with engine.connect() as conn:
        rows = conn.execute(sql).all()
    return {r[0]: {"data_through": r[1], "forecast_issued_at": r[2]} for r in rows}
