from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text

from gridshift.db import core as db


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    """A throwaway Postgres: GRIDSHIFT_TEST_DATABASE_URL if set (CI service), else testcontainers."""
    url = os.environ.get("GRIDSHIFT_TEST_DATABASE_URL")
    if url:
        yield url
        return
    # Ryuk (the reaper container) fails to mount the socket on some Docker Desktop setups;
    # the context manager below already removes the container.
    os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")
    from testcontainers.postgres import PostgresContainer

    try:
        with PostgresContainer("postgres:16-alpine", driver="psycopg") as pg:
            yield pg.get_connection_url()
    except Exception as exc:  # pragma: no cover - no docker available
        pytest.skip(f"docker unavailable: {exc}")


@pytest.fixture
def engine(pg_url: str) -> Iterator[Engine]:
    eng = db.make_engine(pg_url)
    db.migrate(eng)
    yield eng
    with eng.begin() as conn:
        conn.execute(
            text("TRUNCATE grid_hourly, weather_forecast, forecast_point, forecast_run, backtest_result, ingest_log")
        )
    eng.dispose()
