"""Availability-aware feature builder.

One row per (issue time τ, target hour t = τ + h, h = 1..H). Every feature uses only
data published at or before τ (see ``availability``). The target is the observed
intensity at t, and the model learns the residual against a 7-day same-hour profile.
"""

from __future__ import annotations

from dataclasses import dataclass

import holidays
import numpy as np
import pandas as pd

from gridshift.ml import availability as av
from gridshift.regions import Region

WEATHER_VARS = ("temp_c", "wind100_kmh", "shortwave_wm2")
H = pd.Timedelta(hours=1)
DAY = pd.Timedelta(days=1)


@dataclass(frozen=True)
class SeriesBundle:
    """Inputs for one BA, indexed on a gap-free hour-ending UTC grid."""

    intensity: pd.Series
    demand: pd.Series
    demand_fcst: pd.Series
    weather: pd.DataFrame  # MultiIndex (lead_days, valid_at) -> columns f"{point}_{var}"


def make_bundle(grid: pd.DataFrame, weather: pd.DataFrame) -> SeriesBundle:
    g = grid.set_index("ts_utc").sort_index()
    idx = pd.date_range(g.index.min(), g.index.max(), freq="h", tz="UTC")
    g = g.reindex(idx)
    if weather.empty:
        wide = pd.DataFrame(index=pd.MultiIndex.from_arrays([[], []], names=["lead_days", "valid_at"]))
    else:
        wide = weather.pivot_table(
            index=["lead_days", "valid_at"], columns="point", values=list(WEATHER_VARS), aggfunc="last"
        )
        wide.columns = [f"{point}_{var}" for var, point in wide.columns.to_list()]  # type: ignore[str-unpack]
        wide = wide.sort_index()
    return SeriesBundle(
        intensity=g["intensity_kg_mwh"].astype("float64"),
        demand=g["demand_mwh"].astype("float64"),
        demand_fcst=g["demand_fcst_mwh"].astype("float64"),
        weather=wide,
    )


def _at(series: pd.Series, times: pd.Series | pd.DatetimeIndex) -> np.ndarray:
    return series.reindex(pd.DatetimeIndex(times)).to_numpy(dtype="float64", copy=True)


def _weather_at(weather: pd.DataFrame, lead: pd.Series | int, times: pd.Series) -> pd.DataFrame:
    if weather.empty:
        return pd.DataFrame(index=range(len(times)))
    leads = lead if isinstance(lead, pd.Series) else pd.Series(lead, index=times.index)
    key = pd.MultiIndex.from_arrays([leads.to_numpy(), pd.DatetimeIndex(times)], names=["lead_days", "valid_at"])
    return weather.reindex(key).reset_index(drop=True)


def profile_series(intensity: pd.Series, days: int = 7) -> pd.Series:
    """For each hour x: nan-mean of intensity at x, x-24h, ..., x-(days-1)*24h."""
    stacked = np.vstack([intensity.shift(24 * k).to_numpy() for k in range(days)])
    with np.errstate(all="ignore"):
        return pd.Series(np.nanmean(stacked, axis=0), index=intensity.index)


def build_rows(
    bundle: SeriesBundle,
    region: Region,
    issues: pd.DatetimeIndex,
    horizon_h: int = 48,
    live_weather: bool = False,
) -> pd.DataFrame:
    """Feature rows for every (issue, horizon). Includes ``y`` (NaN where not yet observed)."""
    if len(issues) == 0:
        return pd.DataFrame()
    tz = region.tz
    s = bundle.intensity
    prof = profile_series(s)
    mean24 = s.rolling(24, min_periods=12).mean()
    mean168 = s.rolling(168, min_periods=84).mean()

    issue_col = np.repeat(issues.to_numpy(), horizon_h)
    h = np.tile(np.arange(1, horizon_h + 1), len(issues))
    df = pd.DataFrame({"issue": pd.DatetimeIndex(issue_col, tz="UTC"), "h": h})
    df["t"] = df["issue"] + pd.to_timedelta(df["h"], unit="h")
    dt_map = {i: av.data_through(i, tz) for i in issues}
    df["data_through"] = df["issue"].map(dt_map)

    gap_h = (df["t"] - df["data_through"]).dt.total_seconds() / 3600
    df["gap_h"] = gap_h
    k1 = np.ceil(gap_h / 24).astype(int)  # whole days back to reach an observed same-hour value
    ref = df["t"] - pd.to_timedelta(k1 * 24, unit="h")
    ref2 = ref - DAY
    refw = df["t"] - pd.to_timedelta(np.ceil(gap_h / 168).astype(int) * 168, unit="h")

    # --- intensity history (all at or before data_through) ---
    df["lag_same_hour"] = _at(s, ref)
    df["lag_same_hour_2"] = _at(s, ref2)
    df["lag_same_hour_week"] = _at(s, refw)
    df["profile_7d"] = _at(prof, ref)
    df["last_obs"] = _at(s, df["data_through"])
    df["mean_24h"] = _at(mean24, df["data_through"])
    df["mean_168h"] = _at(mean168, df["data_through"])
    df["profile_minus_mean"] = df["profile_7d"] - df["mean_168h"]

    # --- calendar (local time of the hour's start) ---
    local = (df["t"] - H).dt.tz_convert(tz)
    df["hour"] = local.dt.hour
    df["dow"] = local.dt.day_of_week
    df["month"] = local.dt.month
    years = range(int(local.dt.year.min()), int(local.dt.year.max()) + 1)
    hol = holidays.country_holidays("US", years=years)
    df["is_holiday"] = local.dt.date.map(lambda d: d in hol).astype("int8")

    # --- demand forecast: only for target days whose forecast is already published ---
    known = pd.Series(False, index=df.index)
    for issue, grp in df.groupby("issue", sort=False):
        known.loc[grp.index] = av.demand_forecast_known(pd.Timestamp(str(issue)), grp["t"], tz)
    dfc = _at(bundle.demand_fcst, df["t"])
    dfc[~known.to_numpy()] = np.nan
    df["demand_fcst_rel"] = dfc / _at(bundle.demand.rolling(168, min_periods=84).mean(), df["data_through"])

    # --- weather at target (run public at issue) and at the reference hour ---
    lead = pd.Series(0, index=df.index) if live_weather else av.weather_lead_days(df["h"])
    w_t = _weather_at(bundle.weather, lead, df["t"])
    w_ref = _weather_at(bundle.weather, 1, ref)
    for col in w_t.columns:
        df[f"w_{col}"] = w_t[col].to_numpy()
        if not col.endswith("temp_c"):
            df[f"wd_{col}"] = w_t[col].to_numpy() - w_ref[col].to_numpy()

    df["y"] = _at(s, df["t"])
    df["y_published_at"] = av.published_at(df["t"], tz)
    return df


NON_FEATURES = {"issue", "t", "data_through", "y", "y_published_at", "base"}


def feature_columns(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if c not in NON_FEATURES]


def assert_no_leakage(df: pd.DataFrame, bundle: SeriesBundle, tz: str) -> None:
    """Invariant: every observed value used as input was published by the issue time."""
    pub = av.published_at(df["data_through"], tz)
    if (pub > df["issue"]).any():
        raise AssertionError("data_through is later than what was published at issue time")
    if (df["data_through"] >= df["t"]).any():
        raise AssertionError("target hour is not in the future of data_through")
