"""Cleaning, quality flags and carbon-intensity derivation for hourly grid data."""

from __future__ import annotations

from enum import IntFlag

import numpy as np
import pandas as pd

# Physical sanity bound. Pure-coal generation is ~1,000 kg/MWh, so anything above
# this is a reporting artefact (e.g. tiny positive generation in a storage-heavy hour).
MAX_PLAUSIBLE_KG_MWH = 1_400.0
# Hours with very little reported generation produce unstable ratios.
MIN_GEN_SHARE_OF_MEDIAN = 0.05


class Quality(IntFlag):
    OK = 0
    MISSING = 1  # CO2 or generation missing; intensity is NULL
    DUPLICATE = 2  # the same UTC hour appeared more than once; last row kept
    IMPUTED = 4  # EIA imputed net generation for this hour
    OUTLIER = 8  # intensity outside physical bounds or generation implausibly low; set NULL
    GAP_FILLED = 16  # hour absent upstream; row inserted with NULLs


def clean(df: pd.DataFrame) -> pd.DataFrame:
    """Deduplicate, reindex to a gap-free hourly UTC grid, flag quality and derive intensity.

    Input is the output of :func:`gridshift.ingest.eia.normalize` for a single BA.
    Output columns add ``intensity_kg_mwh`` and ``quality_flag`` and drop helper columns.
    """
    if df.empty:
        return df.assign(intensity_kg_mwh=pd.Series(dtype="float64"), quality_flag=pd.Series(dtype="int16"))
    if df["ba"].nunique() != 1:
        raise ValueError("clean() expects a single balancing authority")
    ba = df["ba"].iloc[0]

    df = df.sort_values("ts_utc", kind="stable")  # stable: a later upstream row wins on duplicates
    dup_mask = df.duplicated("ts_utc", keep="last")
    dup_hours = set(df.loc[dup_mask, "ts_utc"])
    df = df[~dup_mask]

    full_index = pd.date_range(df["ts_utc"].min(), df["ts_utc"].max(), freq="h", tz="UTC")
    df = df.set_index("ts_utc").reindex(full_index)
    df.index.name = "ts_utc"
    gap_mask = df["ba"].isna().to_numpy()
    df["ba"] = ba

    flag = np.zeros(len(df), dtype=np.int16)
    flag[gap_mask] |= Quality.GAP_FILLED
    flag[df.index.isin(list(dup_hours))] |= Quality.DUPLICATE
    flag[df["_imputed_ng"].notna().to_numpy()] |= Quality.IMPUTED

    co2 = df["co2_tonnes"]
    gen = df["positive_gen_mwh"]
    missing = (co2.isna() | gen.isna() | (gen <= 0)).to_numpy()
    flag[missing] |= Quality.MISSING

    with np.errstate(divide="ignore", invalid="ignore"):
        intensity = (co2 * 1000.0 / gen).to_numpy(dtype="float64", copy=True)
    median_gen = float(np.nanmedian(gen.to_numpy())) if gen.notna().any() else np.nan
    low_gen = (gen < MIN_GEN_SHARE_OF_MEDIAN * median_gen).to_numpy()
    outlier = ~missing & ((intensity < 0) | (intensity > MAX_PLAUSIBLE_KG_MWH) | low_gen)
    flag[outlier] |= Quality.OUTLIER
    intensity[missing | outlier] = np.nan

    df["intensity_kg_mwh"] = intensity
    df["quality_flag"] = flag
    return df.drop(columns=["_imputed_ng"]).reset_index()


def quality_summary(df: pd.DataFrame) -> dict[str, float | int]:
    """Counts per flag plus coverage, used in logs and /readyz."""
    flags = df["quality_flag"].to_numpy()
    out: dict[str, float | int] = {"rows": len(df)}
    for q in Quality:
        if q is Quality.OK:
            continue
        out[str(q.name).lower()] = int(((flags & q) != 0).sum())
    out["intensity_coverage"] = float(df["intensity_kg_mwh"].notna().mean()) if len(df) else 0.0
    return out
