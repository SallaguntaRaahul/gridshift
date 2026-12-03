import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from gridshift.scheduler import (
    ScheduleError,
    backtest,
    best_start_index,
    plan,
    summarize_backtest,
    window_means,
)

T0 = pd.Timestamp("2026-01-05T18:00Z")


def _forecast(p50: list[float], spread: float = 10.0) -> pd.DataFrame:
    n = len(p50)
    v = np.asarray(p50, dtype=float)
    return pd.DataFrame(
        {
            "valid_at": pd.date_range(T0 + pd.Timedelta(hours=1), periods=n, freq="h", tz="UTC"),
            "p10": v - spread,
            "p50": v,
            "p90": v + spread,
        }
    )


@given(
    st.lists(st.floats(min_value=0, max_value=1500, allow_nan=False), min_size=1, max_size=80),
    st.integers(min_value=1, max_value=12),
)
@settings(max_examples=200, deadline=None)
def test_best_start_matches_brute_force(values: list[float], d: int) -> None:
    arr = np.asarray(values)
    if len(arr) < d:
        with pytest.raises(ScheduleError):
            best_start_index(arr, d)
        return
    brute = [arr[i : i + d].mean() for i in range(len(arr) - d + 1)]
    i = best_start_index(arr, d)
    assert brute[i] == pytest.approx(min(brute), rel=1e-9, abs=1e-6)
    assert np.allclose(window_means(arr, d), brute)


def test_ties_prefer_earliest_start() -> None:
    assert best_start_index(np.array([5.0, 1.0, 1.0, 1.0, 5.0]), 1) == 1


def test_plan_picks_clean_window_and_reports_savings() -> None:
    p50 = [400.0] * 6 + [100.0, 100.0, 100.0] + [400.0] * 15
    p = plan(_forecast(p50), 3, T0, T0 + pd.Timedelta(hours=24))
    assert p.best.start == T0 + pd.Timedelta(hours=6)
    assert p.run_now.start == T0
    assert p.savings_pct_expected == pytest.approx(75.0)
    assert p.savings_pct_low < p.savings_pct_expected < p.savings_pct_high
    assert p.candidates == 22


def test_plan_risk_averse_uses_p90() -> None:
    f = _forecast([300.0, 300.0, 200.0, 300.0])
    f.loc[2, "p90"] = 1000.0  # cheap median but very uncertain
    assert plan(f, 1, T0, T0 + pd.Timedelta(hours=4), risk="p50").best.start == T0 + pd.Timedelta(hours=2)
    assert plan(f, 1, T0, T0 + pd.Timedelta(hours=4), risk="p90").best.start == T0


def test_plan_respects_deadline_and_earliest_start() -> None:
    f = _forecast([100.0] * 3 + [500.0] * 5 + [10.0] * 4)
    p = plan(f, 2, T0 + pd.Timedelta(minutes=30), T0 + pd.Timedelta(hours=8))
    assert p.best.start >= T0 + pd.Timedelta(hours=1)  # earliest rounded up to the hour
    assert p.best.start + pd.Timedelta(hours=2) <= T0 + pd.Timedelta(hours=8)


@pytest.mark.parametrize(
    ("dur", "earliest", "deadline"),
    [
        (0, T0, T0 + pd.Timedelta(hours=5)),
        (5, T0, T0 + pd.Timedelta(hours=4)),  # deadline too close
        (2, T0, T0 + pd.Timedelta(hours=30)),  # beyond the 24h forecast
        (2, T0 - pd.Timedelta(hours=3), T0 + pd.Timedelta(hours=5)),  # starts before the forecast
    ],
)
def test_plan_rejects_unsatisfiable(dur: int, earliest: pd.Timestamp, deadline: pd.Timestamp) -> None:
    with pytest.raises(ScheduleError):
        plan(_forecast([100.0] * 24), dur, earliest, deadline)


def test_scheduler_backtest_scores_on_actuals() -> None:
    h = np.arange(1, 49)
    y = np.where((h >= 10) & (h <= 13), 50.0, 300.0)  # clean hours ending 10..13 after issue
    perfect = pd.DataFrame({"model": "perfect", "issue": T0, "h": h, "y": y, "p50": y})
    flat = perfect.assign(model="flat", p50=300.0)  # forecast with no information
    jobs = backtest(pd.concat([perfect, flat]), "America/Los_Angeles", durations=(2,))
    s = summarize_backtest(jobs).set_index("model")
    assert s.loc["perfect", "oracle_capture_pct"] == pytest.approx(100.0)
    assert s.loc["perfect", "reduction_vs_now_pct"] == pytest.approx(100 * (1 - 50 / 300))
    assert s.loc["flat", "reduction_vs_now_pct"] == pytest.approx(0.0)  # ties -> run now
