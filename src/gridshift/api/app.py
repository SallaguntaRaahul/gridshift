"""FastAPI application: forecasts, scheduling, backtests, health and metrics."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pandas as pd
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from gridshift import __version__
from gridshift.api.repo import ForecastRun, Repo
from gridshift.api.schemas import (
    BacktestResponse,
    ForecastPoint,
    ForecastResponse,
    Region,
    Savings,
    ScheduleRequest,
    ScheduleResponse,
    WindowOut,
)
from gridshift.config import Settings, get_settings
from gridshift.db.core import freshness, make_engine
from gridshift.logging import configure_logging, get_logger
from gridshift.regions import REGIONS, UnknownRegionError, get_region
from gridshift.scheduler import ScheduleError, WindowStats, plan

log = get_logger(__name__)

REQUEST_LATENCY = Histogram(
    "gridshift_request_seconds",
    "Request latency",
    ["route", "method", "status"],
    buckets=(0.002, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5),
)
SCHEDULE_REQUESTS = Counter("gridshift_schedule_requests_total", "Schedule requests", ["ba", "outcome"])
FORECAST_AGE = Gauge("gridshift_forecast_age_hours", "Age of the current forecast", ["ba"])


def _problem(status: int, title: str, detail: str) -> JSONResponse:
    """RFC 9457 problem details."""
    return JSONResponse(
        {"type": "about:blank", "title": title, "status": status, "detail": detail},
        status_code=status,
        media_type="application/problem+json",
    )


def create_app(settings: Settings | None = None, repo: Repo | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        configure_logging(settings.log_level, settings.log_json)
        app.state.repo = repo or Repo(make_engine(settings.database_url), settings.cache_ttl_s)
        yield

    app = FastAPI(
        title="GridShift API",
        version=__version__,
        description="Uncertainty-aware 48h carbon-intensity forecasts and carbon-aware scheduling for US grids "
        "(EIA-930 data). Intensity is *average* kg CO2/MWh of generation.",
        lifespan=lifespan,
    )
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"], allow_headers=["*"])

    @app.middleware("http")
    async def timing(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        REQUEST_LATENCY.labels(path, request.method, str(response.status_code)).observe(time.perf_counter() - start)
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors())
        return _problem(422, "Invalid request", errors)

    @app.exception_handler(HTTPException)
    async def _http(_: Request, exc: HTTPException) -> JSONResponse:
        return _problem(exc.status_code, "Request failed", str(exc.detail))

    def _repo(request: Request) -> Repo:
        return request.app.state.repo  # type: ignore[no-any-return]

    def _region_or_404(ba: str) -> str:
        try:
            return get_region(ba).code
        except UnknownRegionError:
            raise HTTPException(404, f"unknown balancing authority {ba!r}; see GET /v1/regions") from None

    def _forecast_or_503(repo: Repo, ba: str) -> tuple[ForecastRun, bool]:
        run = repo.current_forecast(ba)
        if run is None:
            raise HTTPException(503, f"no forecast available yet for {ba}; the worker has not published one")
        age_h = (pd.Timestamp.now(tz="UTC") - run.issued_at) / pd.Timedelta(hours=1)
        FORECAST_AGE.labels(ba).set(age_h)
        return run, bool(age_h > settings.stale_after_h)

    @app.get("/v1/regions", response_model=list[Region])
    def regions() -> list[Region]:
        return [Region(code=r.code, name=r.name, timezone=r.tz) for r in REGIONS.values()]

    @app.get("/v1/forecast/{ba}", response_model=ForecastResponse)
    def forecast(ba: str, request: Request, include_past: bool = False) -> ForecastResponse:
        code = _region_or_404(ba)
        run, stale = _forecast_or_503(_repo(request), code)
        pts = run.points
        if not include_past:
            pts = pts[pts["valid_at"] > pd.Timestamp.now(tz="UTC").floor("h")]
        return ForecastResponse(
            ba=code,
            issued_at=run.issued_at,
            data_through=run.data_through,
            model_version=run.model_version,
            stale=stale,
            points=[
                ForecastPoint(valid_at=t, p10=a, p50=b, p90=c)
                for t, a, b, c in zip(pts["valid_at"], pts["p10"], pts["p50"], pts["p90"], strict=True)
            ],
        )

    @app.get("/v1/actuals/{ba}")
    def actuals(ba: str, request: Request, hours: int = 72) -> dict[str, Any]:
        code = _region_or_404(ba)
        if not 1 <= hours <= 24 * 14:
            raise HTTPException(422, "hours must be between 1 and 336")
        df = _repo(request).recent_actuals(code, hours)
        return {
            "ba": code,
            "unit": "kg_co2_per_mwh",
            "points": [
                {"valid_at": t.isoformat(), "intensity": float(v)}
                for t, v in zip(df["ts_utc"], df["intensity_kg_mwh"], strict=True)
            ],
        }

    @app.post("/v1/schedule", response_model=ScheduleResponse)
    def schedule(req: ScheduleRequest, request: Request) -> ScheduleResponse:
        code = _region_or_404(req.ba)
        run, stale = _forecast_or_503(_repo(request), code)
        earliest = pd.Timestamp(req.earliest_start or pd.Timestamp.now(tz="UTC")).tz_convert("UTC")
        try:
            p = plan(run.points, req.duration_hours, earliest, pd.Timestamp(req.deadline).tz_convert("UTC"), req.risk)
        except ScheduleError as exc:
            SCHEDULE_REQUESTS.labels(code, "rejected").inc()
            raise HTTPException(422, str(exc)) from None
        SCHEDULE_REQUESTS.labels(code, "ok").inc()

        def w(s: WindowStats) -> WindowOut:
            return WindowOut(
                start=s.start,
                end=s.start + pd.Timedelta(hours=req.duration_hours),
                avg_p10=round(s.p10, 1),
                avg_p50=round(s.p50, 1),
                avg_p90=round(s.p90, 1),
            )

        return ScheduleResponse(
            ba=code,
            best=w(p.best),
            run_now=w(p.run_now),
            savings_pct=Savings(
                expected=round(p.savings_pct_expected, 1),
                low=round(p.savings_pct_low, 1),
                high=round(p.savings_pct_high, 1),
            ),
            candidates_considered=p.candidates,
            risk=req.risk,
            forecast_issued_at=run.issued_at,
            model_version=run.model_version,
            stale=stale,
        )

    @app.get("/v1/backtest/{ba}", response_model=BacktestResponse)
    def backtest(ba: str, request: Request) -> BacktestResponse:
        code = _region_or_404(ba)
        return BacktestResponse(ba=code, results=_repo(request).latest_backtests(code))

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/docs")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/readyz")
    def readyz(request: Request) -> JSONResponse:
        repo = _repo(request)
        try:
            repo.ping()
            fresh = freshness(repo.engine)
        except Exception as exc:
            return JSONResponse({"status": "unavailable", "error": type(exc).__name__}, status_code=503)
        now = pd.Timestamp.now(tz="UTC")
        regions: dict[str, Any] = {}
        for ba, f in fresh.items():
            issued = f["forecast_issued_at"]
            age = None if issued is None else round((now - pd.Timestamp(issued)) / pd.Timedelta(hours=1), 1)
            regions[ba] = {
                "data_through": f["data_through"],
                "forecast_age_h": age,
                "stale": age is None or age > settings.stale_after_h,
            }
        # Ready if any region can be served. Stale regions still serve, flagged, rather than failing.
        any_forecast = any(r["forecast_age_h"] is not None for r in regions.values())
        all_fresh = all(not r["stale"] for r in regions.values())
        status = "ready" if all_fresh else ("degraded" if any_forecast else "unavailable")
        return JSONResponse(
            jsonable_encoder({"status": status, "regions": regions}), status_code=200 if any_forecast else 503
        )

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
