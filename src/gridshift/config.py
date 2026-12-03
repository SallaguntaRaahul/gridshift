"""Runtime configuration, read from environment variables (prefix ``GRIDSHIFT_``)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GRIDSHIFT_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://gridshift:gridshift@localhost:5432/gridshift"
    data_dir: Path = Path("data")
    # Earliest hour kept in the database. Older rows are only needed for long lags.
    history_start: str = "2023-01-01"
    regions: list[str] = Field(default_factory=lambda: ["CISO", "ERCO", "PJM", "MISO", "NYIS"])
    eia_workbook_url: str = "https://www.eia.gov/electricity/gridmonitor/knownissues/xls/{ba}.xlsx"
    open_meteo_url: str = "https://previous-runs-api.open-meteo.com/v1/forecast"
    open_meteo_live_url: str = "https://api.open-meteo.com/v1/forecast"
    http_timeout_s: float = 300.0
    forecast_horizon_h: int = 48
    # A forecast older than this is served with ``stale: true``.
    stale_after_h: int = 72
    cache_ttl_s: int = 300
    log_level: str = "INFO"
    log_json: bool = True

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def model_dir(self) -> Path:
        return self.data_dir / "models"


@lru_cache
def get_settings() -> Settings:
    return Settings()
