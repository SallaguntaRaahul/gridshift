from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import Engine, text

from gridshift.clean import clean
from gridshift.db import core as db
from gridshift.ingest.eia import normalize

FIXTURE = Path(__file__).parents[1] / "fixtures" / "ciso_2024-03-08_dst.csv"
pytestmark = pytest.mark.integration


def _frame() -> pd.DataFrame:
    raw = pd.read_csv(FIXTURE)
    raw["UTC time"] = pd.to_datetime(raw["UTC time"])
    return clean(normalize(raw, "CISO"))


def test_migrate_is_idempotent(engine: Engine) -> None:
    assert db.migrate(engine) == []
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM balancing_authority")).scalar() == 5


def test_upsert_is_idempotent_and_counts_revisions(engine: Engine) -> None:
    df = _frame()
    db.upsert_grid_hourly(engine, df)
    db.upsert_grid_hourly(engine, df)  # replay: no change, no revision
    back = db.read_grid_hourly(engine, "CISO")
    assert len(back) == len(df)
    assert back["revisions"].max() == 0

    revised = df.copy()
    revised.loc[5, "co2_tonnes"] = revised.loc[5, "co2_tonnes"] + 1.0
    db.upsert_grid_hourly(engine, revised)
    back = db.read_grid_hourly(engine, "CISO").set_index("ts_utc")
    assert back.loc[df.loc[5, "ts_utc"], "revisions"] == 1
    assert back["revisions"].sum() == 1


def test_read_range_and_freshness(engine: Engine) -> None:
    df = _frame()
    db.upsert_grid_hourly(engine, df)
    start, end = df["ts_utc"].iloc[10], df["ts_utc"].iloc[19]
    assert len(db.read_grid_hourly(engine, "CISO", start, end)) == 10
    fresh = db.freshness(engine)
    assert fresh["CISO"]["data_through"] == df.dropna(subset=["intensity_kg_mwh"])["ts_utc"].max()
    assert fresh["ERCO"]["data_through"] is None


def test_one_current_forecast_per_ba_is_enforced(engine: Engine) -> None:
    ins = text(
        "INSERT INTO forecast_run(ba, issued_at, data_through, model_version, is_current) "
        "VALUES ('CISO', now(), now(), 'm', true)"
    )
    with engine.begin() as conn:
        conn.execute(ins)
    with pytest.raises(Exception, match="forecast_run_one_current_per_ba"), engine.begin() as conn:
        conn.execute(ins)
