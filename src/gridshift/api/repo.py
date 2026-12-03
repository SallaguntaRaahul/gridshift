"""Read-side data access for the API, with a small in-process TTL cache (ADR-004)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pandas as pd
from sqlalchemy import Engine, text


class TTLCache[T]:
    """Thread-safe TTL cache. Forecasts are immutable runs, so per-replica caching is safe."""

    def __init__(self, ttl_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_s = ttl_s
        self._clock = clock
        self._data: dict[str, tuple[float, T]] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get_or_load(self, key: str, loader: Callable[[], T]) -> T:
        now = self._clock()
        with self._lock:
            hit = self._data.get(key)
            if hit and now - hit[0] < self.ttl_s:
                self.hits += 1
                return hit[1]
        value = loader()  # load outside the lock; a rare duplicate load is harmless
        with self._lock:
            self.misses += 1
            self._data[key] = (now, value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


@dataclass(frozen=True)
class ForecastRun:
    ba: str
    run_id: int
    issued_at: pd.Timestamp
    data_through: pd.Timestamp
    model_version: str
    points: pd.DataFrame  # valid_at, p10, p50, p90


class Repo:
    def __init__(self, engine: Engine, cache_ttl_s: float) -> None:
        self.engine = engine
        self.cache: TTLCache[ForecastRun | None] = TTLCache(cache_ttl_s)

    def current_forecast(self, ba: str) -> ForecastRun | None:
        return self.cache.get_or_load(ba, lambda: self._load_current(ba))

    def _load_current(self, ba: str) -> ForecastRun | None:
        with self.engine.connect() as conn:
            run = conn.execute(
                text(
                    "SELECT id, issued_at, data_through, model_version FROM forecast_run WHERE ba = :ba AND is_current"
                ),
                {"ba": ba},
            ).first()
            if run is None:
                return None
            pts = pd.read_sql(
                text("SELECT valid_at, p10, p50, p90 FROM forecast_point WHERE run_id = :r ORDER BY valid_at"),
                conn,
                params={"r": run[0]},
            )
        pts["valid_at"] = pd.to_datetime(pts["valid_at"], utc=True)
        issued, through = pd.Timestamp(run[1]), pd.Timestamp(run[2])
        assert isinstance(issued, pd.Timestamp) and isinstance(through, pd.Timestamp)
        return ForecastRun(ba, int(run[0]), issued, through, str(run[3]), pts)

    def recent_actuals(self, ba: str, hours: int = 72) -> pd.DataFrame:
        with self.engine.connect() as conn:
            df = pd.read_sql(
                text(
                    "SELECT ts_utc, intensity_kg_mwh FROM grid_hourly WHERE ba = :ba AND ts_utc > "
                    "(SELECT max(ts_utc) FROM grid_hourly WHERE ba = :ba AND intensity_kg_mwh IS NOT NULL) "
                    "- make_interval(hours => :h) AND intensity_kg_mwh IS NOT NULL ORDER BY ts_utc"
                ),
                conn,
                params={"ba": ba, "h": hours},
            )
        df["ts_utc"] = pd.to_datetime(df["ts_utc"], utc=True)
        return df

    def latest_backtests(self, ba: str) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT DISTINCT ON (kind, model) kind, model, period_start, period_end, metrics, created_at "
                    "FROM backtest_result WHERE ba = :ba ORDER BY kind, model, created_at DESC"
                ),
                {"ba": ba},
            ).mappings()
            return [dict(r) for r in rows]

    def ping(self) -> bool:
        with self.engine.connect() as conn:
            return conn.execute(text("SELECT 1")).scalar() == 1
