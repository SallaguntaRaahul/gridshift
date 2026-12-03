import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from gridshift.api.app import create_app
from gridshift.api.repo import Repo, TTLCache
from gridshift.config import Settings
from gridshift.pipeline import publish_forecast

pytestmark = pytest.mark.integration


@pytest.fixture
def client(engine: Engine):
    issue = pd.Timestamp.now(tz="UTC").floor("h") - pd.Timedelta(hours=2)
    valid = pd.Series(pd.date_range(issue + pd.Timedelta(hours=1), periods=48, freq="h", tz="UTC"))
    p50 = np.full(48, 300.0)
    p50[20:24] = 120.0  # a clean 4-hour window 21..24 hours after issue
    q = np.column_stack([p50 - 20, p50, p50 + 20])
    publish_forecast(engine, "CISO", issue, issue - pd.Timedelta(hours=10), "test-v1", valid, q)
    app = create_app(Settings(log_json=False), repo=Repo(engine, cache_ttl_s=60))
    with TestClient(app) as c:
        c.valid = valid  # type: ignore[attr-defined]
        yield c


def test_regions(client: TestClient) -> None:
    r = client.get("/v1/regions")
    assert r.status_code == 200
    assert {x["code"] for x in r.json()} == {"CISO", "ERCO", "PJM", "MISO", "NYIS"}


def test_forecast_hides_past_hours_by_default(client: TestClient) -> None:
    body = client.get("/v1/forecast/ciso").json()
    assert body["ba"] == "CISO" and body["model_version"] == "test-v1" and body["stale"] is False
    assert len(body["points"]) < 48
    assert len(client.get("/v1/forecast/CISO?include_past=true").json()["points"]) == 48


def test_unknown_region_is_404_problem_json(client: TestClient) -> None:
    r = client.get("/v1/forecast/XXXX")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/problem+json")


def test_region_without_forecast_is_503(client: TestClient) -> None:
    assert client.get("/v1/forecast/ERCO").status_code == 503


def test_schedule_finds_clean_window(client: TestClient) -> None:
    valid = client.valid  # type: ignore[attr-defined]
    earliest = valid.iloc[5] - pd.Timedelta(hours=1)
    r = client.post(
        "/v1/schedule",
        json={
            "ba": "CISO",
            "duration_hours": 4,
            "earliest_start": earliest.isoformat(),
            "deadline": valid.iloc[40].isoformat(),
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert pd.Timestamp(body["best"]["start"]) == valid.iloc[20] - pd.Timedelta(hours=1)
    assert body["best"]["avg_p50"] == 120.0 and body["run_now"]["avg_p50"] == 300.0
    assert body["savings_pct"]["expected"] == 60.0
    assert body["savings_pct"]["low"] < 60.0 < body["savings_pct"]["high"]


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"duration_hours": 0}, "duration_hours"),
        ({"duration_hours": 3, "deadline": "2020-01-01T00:00:00"}, "timezone"),
        ({"duration_hours": 3, "deadline": "2099-01-01T00:00:00Z"}, "forecast covers"),
    ],
)
def test_schedule_validation(client: TestClient, payload: dict, fragment: str) -> None:
    body = {"ba": "CISO", "deadline": "2099-01-01T00:00:00Z", **payload}
    r = client.post("/v1/schedule", json=body)
    assert r.status_code == 422
    assert fragment in r.json()["detail"]


def test_health_ready_metrics(client: TestClient) -> None:
    assert client.get("/healthz").json()["status"] == "ok"
    ready = client.get("/readyz").json()
    assert ready["status"] == "degraded"  # only CISO has a forecast
    assert ready["regions"]["CISO"]["stale"] is False
    client.get("/v1/forecast/CISO")
    assert "gridshift_request_seconds_bucket" in client.get("/metrics").text


def test_ttl_cache_expires() -> None:
    now = [0.0]
    cache: TTLCache[int] = TTLCache(10, clock=lambda: now[0])
    calls = []
    load = lambda: calls.append(1) or len(calls)  # noqa: E731
    assert cache.get_or_load("k", load) == 1
    assert cache.get_or_load("k", load) == 1
    now[0] = 11
    assert cache.get_or_load("k", load) == 2
    assert cache.hits == 1 and cache.misses == 2
