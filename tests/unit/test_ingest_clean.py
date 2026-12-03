import itertools
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from gridshift.clean import MAX_PLAUSIBLE_KG_MWH, Quality, clean, quality_summary
from gridshift.ingest.eia import LBS_PER_KWH_TO_KG_PER_MWH, WorkbookSchemaError, normalize
from gridshift.ingest.weather import _frame, month_chunks
from gridshift.regions import get_region

FIXTURE = Path(__file__).parents[1] / "fixtures" / "ciso_2024-03-08_dst.csv"


@pytest.fixture
def raw() -> pd.DataFrame:
    df = pd.read_csv(FIXTURE)
    df["UTC time"] = pd.to_datetime(df["UTC time"])
    return df


def test_normalize_real_slice(raw: pd.DataFrame) -> None:
    df = normalize(raw, "CISO")
    assert len(df) == 120
    assert str(df["ts_utc"].dt.tz) == "UTC"
    assert df["ba"].unique().tolist() == ["CISO"]


def test_normalize_rejects_schema_change(raw: pd.DataFrame) -> None:
    with pytest.raises(WorkbookSchemaError):
        normalize(raw.drop(columns=["CO2 Emissions Generated"]), "CISO")


def test_normalize_rejects_wrong_ba(raw: pd.DataFrame) -> None:
    with pytest.raises(WorkbookSchemaError):
        normalize(raw, "ERCO")


def test_intensity_matches_eia_published_value(raw: pd.DataFrame) -> None:
    df = clean(normalize(raw, "CISO"))
    ok = df.dropna(subset=["intensity_kg_mwh", "eia_intensity_lbs_kwh"])
    assert len(ok) > 100
    eia = ok["eia_intensity_lbs_kwh"] * LBS_PER_KWH_TO_KG_PER_MWH
    np.testing.assert_allclose(ok["intensity_kg_mwh"], eia, atol=0.01)


def test_dst_week_is_gap_free_hourly_utc(raw: pd.DataFrame) -> None:
    # 2024-03-10 is the US spring-forward day; UTC must stay a continuous hourly grid.
    df = clean(normalize(raw, "CISO"))
    diffs = df["ts_utc"].diff().dropna().unique()
    assert list(diffs) == [pd.Timedelta(hours=1)]


def test_duplicates_gaps_and_outliers_are_flagged(raw: pd.DataFrame) -> None:
    df = normalize(raw, "CISO")
    dup = df.iloc[[10]].copy()
    dup["co2_tonnes"] = dup["co2_tonnes"] * 2  # later row wins
    df = pd.concat([df.drop(index=[20]), dup], ignore_index=True)  # one gap, one duplicate
    df.loc[30, "co2_tonnes"] = df.loc[30, "positive_gen_mwh"] * (MAX_PLAUSIBLE_KG_MWH + 100) / 1000
    df.loc[40, "co2_tonnes"] = np.nan

    out = clean(df)
    by_ts = out.set_index("ts_utc")
    ts = df["ts_utc"]
    assert by_ts.loc[raw["UTC time"].iloc[20].tz_localize("UTC"), "quality_flag"] & Quality.GAP_FILLED
    dup_row = by_ts.loc[ts.iloc[10]]
    assert dup_row["quality_flag"] & Quality.DUPLICATE
    assert dup_row["co2_tonnes"] == pytest.approx(dup["co2_tonnes"].iloc[0])
    assert by_ts.loc[ts.iloc[30], "quality_flag"] & Quality.OUTLIER
    assert np.isnan(by_ts.loc[ts.iloc[30], "intensity_kg_mwh"])
    assert by_ts.loc[ts.iloc[40], "quality_flag"] & Quality.MISSING

    s = quality_summary(out)
    assert s["duplicate"] == 1 and s["gap_filled"] == 1 and s["outlier"] >= 1 and s["missing"] >= 2


def test_clean_rejects_multiple_bas(raw: pd.DataFrame) -> None:
    df = normalize(raw, "CISO")
    df.loc[0, "ba"] = "ERCO"
    with pytest.raises(ValueError):
        clean(df)


def test_month_chunks_cover_range_without_overlap() -> None:
    chunks = month_chunks("2024-01-01", "2025-02-15", months=6)
    assert chunks[0] == ("2024-01-01", "2024-06-30")
    assert chunks[-1][1] == "2025-02-15"
    for (_, a_end), (b_start, _) in itertools.pairwise(chunks):
        assert pd.Timestamp(b_start) - pd.Timestamp(a_end) == pd.Timedelta(days=1)


def test_weather_frame_shifts_to_hour_ending() -> None:
    region = get_region("ciso")
    payload = {"hourly": {"time": ["2024-03-01T00:00"], "temperature_2m_previous_day1": [10.0]}}
    df = _frame(region, [payload] * 3, "_previous_day1", 1)
    assert df["valid_at"].iloc[0] == pd.Timestamp("2024-03-01T01:00Z")
    assert df["temp_c"].iloc[0] == 10.0
    assert df["wind100_kmh"].isna().all()
    assert set(df["point"]) == {p.name for p in region.points}
