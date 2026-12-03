"""Weather forecasts from Open-Meteo (free, no key).

Leakage control: for training and backtests we use the *previous-runs* archive, where
``<var>_previous_day1`` is the value forecast ~24 h before ``valid_at`` and ``_previous_day2``
~48 h before. A model predicting hour ``t`` from issue time ``τ`` may only use a run issued
at or before ``τ``, i.e. ``lead_days >= ceil((t - τ) / 24h)``. Live serving uses the latest
run (``lead_days = 0``), which is at least as fresh as anything seen in training.

Archive coverage (checked 2026-12-03): all three variables are present from early 2024.
Missing values are kept as NULL and handled by the model.
"""

from __future__ import annotations

from collections.abc import Iterable

import httpx
import pandas as pd

from gridshift.logging import get_logger
from gridshift.regions import Region

log = get_logger(__name__)

VARIABLES = {"temperature_2m": "temp_c", "wind_speed_100m": "wind100_kmh", "shortwave_radiation": "shortwave_wm2"}


def _get(client: httpx.Client, url: str, params: dict[str, str]) -> list[dict[str, object]]:
    r = client.get(url, params=params)
    r.raise_for_status()
    body = r.json()
    return body if isinstance(body, list) else [body]


def _frame(region: Region, payloads: list[dict[str, object]], suffix: str, lead_days: int) -> pd.DataFrame:
    frames = []
    for point, payload in zip(region.points, payloads, strict=True):
        hourly = payload["hourly"]
        assert isinstance(hourly, dict)
        # Open-Meteo times are hour-start UTC; EIA ts is hour-end. Shift +1h so both mean "hour ending".
        df = pd.DataFrame({"valid_at": pd.to_datetime(hourly["time"], utc=True) + pd.Timedelta(hours=1)})
        for src, dst in VARIABLES.items():
            df[dst] = pd.to_numeric(pd.Series(hourly.get(f"{src}{suffix}")), errors="coerce")
        df["point"] = point.name
        df["lead_days"] = lead_days
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    out.insert(0, "ba", region.code)
    return out


def fetch_previous_runs(
    region: Region,
    start: str,
    end: str,
    url: str,
    leads: Iterable[int] = (1, 2, 3),
    timeout_s: float = 120.0,
) -> pd.DataFrame:
    """Archived as-issued forecasts for ``[start, end]`` (dates, inclusive), one row per point/lead/hour."""
    leads = list(leads)
    hourly = ",".join(f"{v}_previous_day{d}" for d in leads for v in VARIABLES)
    params = {
        "latitude": ",".join(str(p.lat) for p in region.points),
        "longitude": ",".join(str(p.lon) for p in region.points),
        "start_date": start,
        "end_date": end,
        "hourly": hourly,
        "timezone": "GMT",
    }
    with httpx.Client(timeout=timeout_s, headers={"User-Agent": "gridshift/0.1"}) as client:
        payloads = _get(client, url, params)
    out = pd.concat([_frame(region, payloads, f"_previous_day{d}", d) for d in leads], ignore_index=True)
    log.info("weather.previous_runs", ba=region.code, start=start, end=end, rows=len(out))
    return out


def fetch_live(region: Region, url: str, forecast_days: int = 3, timeout_s: float = 60.0) -> pd.DataFrame:
    """Latest forecast run (lead_days = 0) including the past day, for serving."""
    params = {
        "latitude": ",".join(str(p.lat) for p in region.points),
        "longitude": ",".join(str(p.lon) for p in region.points),
        "hourly": ",".join(VARIABLES),
        "forecast_days": str(forecast_days),
        "past_days": "2",
        "timezone": "GMT",
    }
    with httpx.Client(timeout=timeout_s, headers={"User-Agent": "gridshift/0.1"}) as client:
        payloads = _get(client, url, params)
    out = _frame(region, payloads, "", 0)
    log.info("weather.live", ba=region.code, rows=len(out))
    return out


def month_chunks(start: str, end: str, months: int = 6) -> list[tuple[str, str]]:
    """Split a date range into request-sized chunks."""
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    chunks = []
    while s <= e:
        nxt = min(s + pd.DateOffset(months=months) - pd.Timedelta(days=1), e)
        chunks.append((s.date().isoformat(), nxt.date().isoformat()))
        s = nxt + pd.Timedelta(days=1)
    return chunks
