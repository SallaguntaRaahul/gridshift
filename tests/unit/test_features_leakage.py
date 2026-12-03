"""The most important tests in the repo: features must never see the future (ADR-005)."""

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from gridshift.ml import availability as av
from gridshift.ml.features import build_rows, feature_columns, make_bundle
from gridshift.ml.model import LgbmQuantile, ResidualBaseline, finalize
from gridshift.regions import get_region

REGION = get_region("PJM")
IDX = pd.date_range("2024-01-01T01:00Z", "2024-04-30T00:00Z", freq="h", tz="UTC")


def _synthetic(poison_after: pd.Timestamp | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(0)
    hours = IDX.hour.to_numpy()
    intensity = 300 + 80 * np.sin(2 * np.pi * hours / 24) + rng.normal(0, 10, len(IDX))
    if poison_after is not None:  # values that must never reach a feature
        intensity[IDX > poison_after] = 9_999.0  # noqa: SIM300
    grid = pd.DataFrame(
        {
            "ts_utc": IDX,
            "intensity_kg_mwh": intensity,
            "demand_mwh": 1000.0,
            "demand_fcst_mwh": 1000.0,
        }
    )
    wx = []
    for lead in (1, 2, 3):
        for p in REGION.points:
            wx.append(
                pd.DataFrame(
                    {
                        "ba": "PJM",
                        "point": p.name,
                        "valid_at": IDX,
                        "lead_days": lead,
                        "temp_c": 10.0,
                        "wind100_kmh": 20.0 + lead,  # encodes the lead so we can check which run was used
                        "shortwave_wm2": 0.0,
                    }
                )
            )
    return grid, pd.concat(wx, ignore_index=True)


def test_data_through_matches_observed_eia_publication() -> None:
    # Observed 2026-12-03: CISO data through 08:00Z, ERCO 06:00Z, PJM 05:00Z on 2026-12-02.
    issue = pd.Timestamp("2026-12-02T18:00Z")
    assert av.data_through(issue, "America/Los_Angeles") == pd.Timestamp("2026-12-02T08:00Z")
    assert av.data_through(issue, "America/Chicago") == pd.Timestamp("2026-12-02T06:00Z")
    assert av.data_through(issue, "America/New_York") == pd.Timestamp("2026-12-02T05:00Z")


def test_weather_lead_rule() -> None:
    assert [av.weather_lead_days(h) for h in (1, 18, 19, 42, 43, 48)] == [1, 1, 2, 2, 3, 3]


@given(st.integers(min_value=20, max_value=100))
@settings(max_examples=25, deadline=None)
def test_poisoned_future_never_reaches_features(day: int) -> None:
    issue = pd.Timestamp("2024-01-01T18:00Z") + pd.Timedelta(days=day)
    cutoff = av.data_through(issue, REGION.tz)
    grid, wx = _synthetic(poison_after=cutoff)
    rows = build_rows(make_bundle(grid, wx), REGION, pd.DatetimeIndex([issue]))
    feats = rows[[c for c in feature_columns(rows) if not c.startswith(("w_", "wd_"))]]
    numeric = feats.select_dtypes("number").to_numpy(dtype=float)
    assert np.nanmax(numeric) < 9_000, "a value observed after data_through leaked into a feature"
    assert (rows["y"] == 9_999.0).all()  # sanity: targets are in the poisoned future


def test_weather_uses_only_runs_public_at_issue() -> None:
    grid, wx = _synthetic()
    issue = pd.Timestamp("2024-03-01T18:00Z")
    rows = build_rows(make_bundle(grid, wx), REGION, pd.DatetimeIndex([issue]))
    col = f"w_{REGION.points[0].name}_wind100_kmh"
    used_lead = rows[col] - 20.0
    assert (used_lead == av.weather_lead_days(rows["h"])).all()


def test_demand_forecast_only_for_published_days() -> None:
    grid, wx = _synthetic()
    issue = pd.Timestamp("2024-03-01T18:00Z")
    rows = build_rows(make_bundle(grid, wx), REGION, pd.DatetimeIndex([issue]))
    local_day = (rows["t"] - pd.Timedelta(hours=1)).dt.tz_convert(REGION.tz).dt.date
    issue_day = issue.tz_convert(REGION.tz).date()
    assert rows.loc[local_day > issue_day, "demand_fcst_rel"].isna().all()
    assert rows.loc[local_day <= issue_day, "demand_fcst_rel"].notna().all()


def test_targets_publish_after_issue() -> None:
    grid, wx = _synthetic()
    issue = pd.Timestamp("2024-03-01T18:00Z")
    rows = build_rows(make_bundle(grid, wx), REGION, pd.DatetimeIndex([issue]))
    assert (rows["y_published_at"] > issue).all()


def test_models_fit_and_produce_ordered_quantiles() -> None:
    grid, wx = _synthetic()
    issues = av.issue_times("2024-01-15", "2024-04-20")
    rows = build_rows(make_bundle(grid, wx), REGION, issues)
    train, test = rows[rows["issue"] < "2024-04-01"], rows[rows["issue"] >= "2024-04-01"]
    for m in (
        LgbmQuantile(num_rounds=30),
        LgbmQuantile(num_rounds=30, half_life_days=30, conformal_days=14),
        ResidualBaseline("naive", "lag_same_hour"),
    ):
        q = m.fit(train).predict(test)
        assert q.shape == (len(test), 3)
        assert (np.diff(q, axis=1) >= 0).all()
        mae = np.nanmean(np.abs(q[:, 1] - test["y"].to_numpy()))
        assert mae < 40  # synthetic noise sd is 10


def test_save_load_roundtrip(tmp_path) -> None:
    grid, wx = _synthetic()
    rows = build_rows(make_bundle(grid, wx), REGION, av.issue_times("2024-01-15", "2024-03-01"))
    m = LgbmQuantile(num_rounds=20, conformal_days=10).fit(rows)
    m.save(tmp_path / "m", "v1")
    loaded, version = LgbmQuantile.load(tmp_path / "m")
    assert version == "v1"
    np.testing.assert_allclose(loaded.predict(rows.head(50)), m.predict(rows.head(50)))


def test_finalize_sorts_and_clips() -> None:
    q = finalize(np.array([[50.0, 10.0, -5.0], [2000.0, 1.0, 3.0]]))
    assert (np.diff(q, axis=1) >= 0).all()
    assert q.min() >= 0 and q.max() <= 1400


def test_issue_before_publication_hour_rejected() -> None:
    with pytest.raises(ValueError):
        av.data_through(pd.Timestamp("2024-03-01T05:00Z"), "America/New_York")
