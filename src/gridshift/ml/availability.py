"""When does each piece of data become knowable? (ADR-005)

All rules are derived from the source we actually ingest, the EIA BA workbook, and were
checked against a real download (2026-12-03): the file served at ~17:12 UTC on day D
contained CO2 through the end of local day D-1, and the demand forecast through the
end of local day D. We issue forecasts daily at ``ISSUE_HOUR_UTC`` and treat data as
published at that hour, which is conservative by ~1 h.
"""

from __future__ import annotations

import math

import pandas as pd

ISSUE_HOUR_UTC = 18
# Weather model runs are published a few hours after initialization.
WEATHER_PUBLICATION_BUFFER_H = 6


def issue_times(start: str | pd.Timestamp, end: str | pd.Timestamp) -> pd.DatetimeIndex:
    """Daily issue times at ISSUE_HOUR_UTC within [start, end]."""
    s = pd.Timestamp(start).tz_localize("UTC") if pd.Timestamp(start).tz is None else pd.Timestamp(start)
    e = pd.Timestamp(end).tz_localize("UTC") if pd.Timestamp(end).tz is None else pd.Timestamp(end)
    days = pd.date_range(s.normalize(), e.normalize(), freq="D", tz="UTC")
    times = days + pd.Timedelta(hours=ISSUE_HOUR_UTC)
    return times[(times >= s) & (times <= e)]


def data_through(issue: pd.Timestamp, tz: str) -> pd.Timestamp:
    """Last hour-ending timestamp (UTC) whose observed CO2 is published by ``issue``.

    Local day D-1 is complete at local midnight starting day D, where D = issue's UTC date.
    """
    if issue.hour < ISSUE_HOUR_UTC:
        raise ValueError("issue times before the daily publication hour are not supported")
    local_midnight = pd.Timestamp(issue.date()).tz_localize(tz)
    return local_midnight.tz_convert("UTC")


def published_at(ts_utc: pd.Series, tz: str) -> pd.Series:
    """Publication time of observed CO2/generation for each hour-ending timestamp."""
    local_date = (ts_utc - pd.Timedelta(hours=1)).dt.tz_convert(tz).dt.normalize().dt.tz_localize(None)
    return (local_date + pd.Timedelta(days=1, hours=ISSUE_HOUR_UTC)).dt.tz_localize("UTC")


def demand_forecast_known(issue: pd.Timestamp, target: pd.Series, tz: str) -> pd.Series:
    """The day-ahead demand forecast for local day L is in the workbook from L at ISSUE_HOUR_UTC."""
    issue_local_date = issue.tz_convert(tz).normalize()
    target_local_date = (target - pd.Timedelta(hours=1)).dt.tz_convert(tz).dt.normalize()
    return target_local_date <= issue_local_date


def weather_lead_days(horizon_h: int | pd.Series) -> int | pd.Series:
    """Which archived run (1, 2 or 3 days before valid time) was public at issue for a horizon."""
    if isinstance(horizon_h, pd.Series):
        return ((horizon_h + WEATHER_PUBLICATION_BUFFER_H) / 24).apply(math.ceil).astype("int16")
    return math.ceil((horizon_h + WEATHER_PUBLICATION_BUFFER_H) / 24)
