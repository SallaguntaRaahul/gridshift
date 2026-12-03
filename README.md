# GridShift

[![CI](https://github.com/SallaguntaRaahul/gridshift/actions/workflows/ci.yml/badge.svg)](https://github.com/SallaguntaRaahul/gridshift/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**Free, open 48-hour carbon-intensity forecasts for US grids, with honest uncertainty, and an API that tells your batch jobs when to run.** Built on public EIA-930 data and backtested so that the model never sees anything it couldn't have known at forecast time.

![GridShift dashboard](docs/img/dashboard.png)

## The problem

The same kilowatt-hour emits very different amounts of CO₂ depending on the hour and the grid. Platform teams with flexible work (nightly ETL, ML retraining, CI batches) could shift it to cleaner hours, but:

- **Forecasts cost money.** WattTime's free plan covers one region, and its forecast is in paid tiers. Electricity Maps' free access is for academics and Home Assistant users.
- **The free data is raw and late.** EIA publishes hourly CO₂ for 64 US balancing authorities, but CO₂ for a given day lands the *next* afternoon, with DST gaps and revisions.
- **The usual workaround is wrong.** "Run it at 2 a.m." ignores solar: in California, midday is often the cleanest time.

## What it does

```bash
curl -s localhost:8000/v1/schedule -H 'content-type: application/json' \
  -d '{"ba":"ERCO","duration_hours":3,"deadline":"2026-12-04T12:00:00Z"}'
```
```jsonc
{
  "ba": "ERCO",
  "best":    {"start": "2026-12-03T19:00:00Z", "end": "2026-12-03T22:00:00Z", "avg_p10": 131.1, "avg_p50": 184.0, "avg_p90": 234.6},
  "run_now": {"start": "2026-12-03T14:00:00Z", "end": "2026-12-03T17:00:00Z", "avg_p10": 139.6, "avg_p50": 198.9, "avg_p90": 246.7},
  "savings_pct": {"expected": 7.5, "low": -68.0, "high": 46.9},   // low/high = worst/best case across P10–P90
  "candidates_considered": 20, "risk": "p50",
  "forecast_issued_at": "2026-12-02T18:00:00Z", "model_version": "lgbm-q-20261202", "stale": false
}
```
(This is a real response from 2026-12-03. Other endpoints: `GET /v1/forecast/{ba}`, `/v1/actuals/{ba}`, `/v1/backtest/{ba}`, `/v1/regions`, `/readyz`, `/metrics`; OpenAPI at `/docs`.)

The response gives the best start time and expected CO₂ savings compared with running now. The `low`/`high` range comes from calibrated P10/P90 forecasts. Average intensity is in kg CO₂/MWh.

## Architecture

```mermaid
flowchart LR
  EIA[EIA-930 workbook<br/>daily, keyless] --> W
  OM[Open-Meteo<br/>as-issued forecasts] --> W
  subgraph W[worker · daily 18:00 UTC]
    I[ingest + clean] --> F[availability-aware features] --> M[LightGBM quantiles<br/>+ conformal calibration]
  end
  W --> PG[(Postgres)]
  PG --> API[FastAPI<br/>TTL cache] --> UI[React dashboard]
  API --> CI[your cron / CI job]
```

## Key decisions ([design doc](docs/DESIGN.md), [ADRs](docs/adr))

- **No leakage, by construction.** CO₂ for local day D is published around 17:00 UTC on D+1, measured from the real file. Every feature is computed *as of* the forecast's issue time. Weather comes from archived *as-issued* runs with a 6-hour publication buffer. Training sets are filtered by when the target was *published*. A property test poisons all future values and asserts none reach a feature. ([ADR-005](docs/adr/005-availability-aware-backtesting.md))
- **Calibrated uncertainty.** Raw quantile models covered 56% of outcomes in an 80% interval, because grids drift (California's intensity fell 32% in a year). Recency weights plus split-conformal calibration bring that to about 80%. ([ADR-006](docs/adr/006-recency-weighting-and-conformal-calibration.md))
- **Changed the data source mid-build.** The planned bulk CSVs have no CO₂, so the source is now EIA's per-region workbook. My derived intensity matches EIA's published value to within 0.001 kg/MWh. ([ADR-001](docs/adr/001-eia930-as-source-of-truth.md))
- **Every component earns its place.** No LLM (numeric problem), no Kafka (one daily batch), no Redis (one 5 KB object per region, changing daily). It runs on Postgres alone. ([ADR-003](docs/adr/003-no-llm.md), [ADR-004](docs/adr/004-postgres-only-no-queue-no-redis.md))

## Measured results

All numbers come from `gridshift backtest` ([reports/RESULTS.md](reports/RESULTS.md)): 12 months of daily forecasts (2025-12-01 → 2026-11-29, about 355–361 per region) with monthly refits, scored against EIA's later-published actuals. Nothing here is tuned on the test period.

**Forecast accuracy (MAE in kg CO₂/MWh, all horizons 1–48 h)**

| Region | GridShift | Seasonal naive | 7-day profile | Improvement vs naive | P10–P90 coverage (target 80%) |
|---|---|---|---|---|---|
| ERCO (Texas) | **31.9** | 55.4 | 48.3 | **42.5%** | 79.3% |
| MISO (Midwest) | **27.0** | 50.9 | 42.6 | **47.0%** | 80.1% |
| PJM (Mid-Atlantic) | **15.5** | 22.5 | 23.5 | **30.8%** | 79.6% |
| NYIS (New York) | **13.9** | 21.4 | 20.8 | **35.2%** | 79.7% |
| CISO (California) | **26.3** | 30.1 | 30.3 | **12.7%** | 78.7% |

**Scheduling (a 4-hour job each day that may start any time in the next 24 h, scored on *actual* intensity)**

| Region | CO₂ cut vs running immediately | vs a fixed 02:00 start | Share of perfect-hindsight savings captured |
|---|---|---|---|
| ERCO | 5.9% | 35.5% | 66% |
| MISO | 3.6% | 14.2% | 62% |
| PJM | 2.6% | 6.9% | 68% |
| NYIS | 5.0% | 3.8% | 70% |
| CISO | 0.1% | 59.5% | 2% |

How to read this honestly:
- The forecasts beat both baselines everywhere, and the intervals are calibrated.
- The scheduling gain depends on when jobs arrive. Backtest jobs arrive at 18:00 UTC (midday in California), when CISO is already near its cleanest, so there is little left to win over "run now" (perfect hindsight would only get 6.4%). The 60% cut against a fixed 2 a.m. start is the real CISO finding: night is the *dirtiest* time there.
- For hours 1–12 after issue, seasonal-naive is about as good in CISO. The model earns its keep at 13–48 h.

**API performance** ([reports/loadtest.json](reports/loadtest.json); uvicorn with 2 workers, load generator on the same Apple M3 Pro laptop)

| Endpoint | 1 client: p50 / p95 | 32 clients: throughput, p95 |
|---|---|---|
| `POST /v1/schedule` | 2.4 / 4.2 ms | 373 req/s, 264 ms (queueing) |
| `GET /v1/forecast/{ba}` | 1.8 / 3.2 ms | 445 req/s, 211 ms (queueing) |

Pipeline: training and publishing the forecast takes about 11 s per region on CPU. The full 5-region, 12-month backtest (12 refits each, 3 quantile models + 2 baselines) takes 8.4 min of model time (~100 s per region). Tests: 48 tests (unit, integration on real Postgres, property-based, eval gate), 83% line coverage.

## Quickstart

```bash
git clone https://github.com/SallaguntaRaahul/gridshift && cd gridshift
docker compose up --build        # db, api :8000, worker, dashboard :8080
# first run: the worker downloads ~450 MB of EIA data, trains 5 regions, publishes forecasts
open http://localhost:8080        # dashboard; API docs at http://localhost:8000/docs
```

Development: `uv sync && uv run pytest` (Docker is needed for the Postgres integration tests). `uv run gridshift --help` lists `ingest`, `forecast`, `backtest`, `daily` and `worker`.

## At 10× / 100×

- **10× regions:** move daily deltas to EIA API v2 (keeping the workbooks for backfill), train one global model with region as a feature, and parallelize per region.
- **100× traffic:** pre-serialize forecast JSON at publish time and serve `GET /forecast` from a CDN until the next issue. `/schedule` stays an O(n) in-process scan.
- **Fleet scale:** if everyone shifts to the same clean hour they create a new peak. That calls for capacity-aware scheduling, jitter among near-ties, and marginal (not average) emissions.

## Limitations (read before quoting numbers)

- **Average, not marginal, emissions.** Shifting load changes the *marginal* plant, so average intensity is a proxy (it's what location-based Scope 2 reporting uses).
- **Lag.** EIA's CO₂ data lags, so every forecast is 18–66 h past the last observation.
- **Cold start.** A new region needs about 12 months of history before the model beats naive.
- **Not ready for public hosting.** There's no auth or rate limiting; it's meant to run locally or behind a gateway.

Data: U.S. Energy Information Administration, Form EIA-930; weather from [Open-Meteo](https://open-meteo.com) (CC BY 4.0). MIT licensed.
