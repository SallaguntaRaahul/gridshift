import pandas as pd

from gridshift.cli import seconds_until_next_run
from gridshift.pipeline import current_issue


def test_next_run_later_today_and_tomorrow() -> None:
    assert seconds_until_next_run(pd.Timestamp("2026-12-03T17:00Z"), 18) == 75 * 60
    assert seconds_until_next_run(pd.Timestamp("2026-12-03T18:15Z"), 18) == 24 * 3600


def test_current_issue_is_latest_publication_slot() -> None:
    assert current_issue(pd.Timestamp("2026-12-03T13:00Z")) == pd.Timestamp("2026-12-02T18:00Z")
    assert current_issue(pd.Timestamp("2026-12-03T18:00Z")) == pd.Timestamp("2026-12-03T18:00Z")
