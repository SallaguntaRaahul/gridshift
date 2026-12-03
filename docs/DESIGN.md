# GridShift — Design Doc

**Status:** Approved 2026-12-03; updated during the build (see change log) · **Author:** Raahul Sallagunta · **Date:** 2026-12-03

> One-line: a free, open, uncertainty-aware **24-hour carbon-intensity forecast and job-scheduling API** for US grids, built on public EIA-930 data, with honest backtests showing how much CO₂ shifting flexible jobs actually saves.

---

## 0. Discovery (problem brief)

### Phase 0 history check
Recent repos (newest first): streamsphere-ai (VOD / Java microservices / k8s), querydoc-ai (PDF RAG), opendoc-intelligence (RAG), ai-voice-agent (voice), inquiro (RAG), medisense-ai (medical RAG), ragsentry (secure RAG / MCP), sentinel-ai (fraud ML). There is no `build-log` repo yet, so this run creates one.
**Excluded for this run:** RAG / document Q&A, voice, video streaming, fraud, k8s as the headline skill.
**Chosen domain:** energy/climate × developer tooling, which none of these covers.
**New skill:** **time-series forecasting with leakage-safe backtesting and quantile (uncertainty) prediction**, plus using that uncertainty in a decision (scheduling). It builds on my core stack (Python, FastAPI, Postgres, React, Docker).

### Persona
**Priya, platform/DevOps engineer** at a 200-person software company. She owns nightly ETL, ML retraining and CI batch jobs on cloud VMs in US regions, and the sustainability team asks her to "reduce compute emissions" for the annual report.

### Pain (sourced, not invented)
- The same kWh emits very different CO₂ depending on the hour and grid mix. EIA publishes **hourly CO₂ estimates and generation by energy source for 64 US balancing authorities** ([EIA-930 about](https://www.eia.gov/electricity/930-content/about.html)).
- Getting a **forecast** of that signal for free is hard. WattTime's free "Basic" plan covers one region (CAISO_NORTH), and its forecast appears only in paid tiers ([WattTime data plans](https://watttime.org/docs-dev/data-plans/)). Electricity Maps' free access is described as "for academics & Home Assistant" ([Electricity Maps API](https://www.electricitymaps.com/platform/api)).
- EIA's data is free but raw. It arrives **with a lag**: CO₂ by fuel for *yesterday* lands around 4 p.m. ET. Hours can be missing or duplicated around DST, and values get revised. Turning it into a usable forward-looking signal takes real engineering.

### Current workaround and why it fails
1. Run jobs at a fixed "night" hour. This assumes night is clean, which is false in solar-heavy grids such as CISO, where midday is often cleanest.
2. Look at yesterday's EIA chart by hand. That doesn't scale, has no forecast, and can't be automated.
3. Pay for a commercial API. That's a budget line most small teams won't approve for a nice-to-have.

### Proposed solution (2 lines)
GridShift ingests EIA-930 and public weather forecasts, trains per-region quantile forecasters for the next 24–48 h of grid carbon intensity, and serves them over a REST API.
A `/schedule` endpoint answers "given a job of length *d* and deadline *T*, when should I start?", returns expected CO₂ savings with an uncertainty band, and every claim is backed by a reproducible backtest.

### Success metrics
| Type | Metric | Target (to be measured, not assumed) |
|---|---|---|
| Technical | Forecast MAE vs. seasonal-naive baseline (rolling-origin backtest, per BA) | Beat baseline in ≥4 of 5 BAs |
| Technical | P10–P90 interval empirical coverage | 75–85 % (well calibrated ≈ 80 %) |
| Technical | `/schedule` p95 latency (local, warm) | < 50 ms |
| Business | Backtested CO₂ reduction of shifted jobs vs. run-now, on actuals | Report the honest number per BA, and the gap to oracle |
| Business | Time to first useful answer for a new user | ≤ 5 commands from clone |

### Scope
**In scope (v1):** 5 balancing authorities (CISO, ERCO, PJM, MISO, NYIS), history from 2023-01-01, daily ingestion, LightGBM quantile models, rolling backtest, REST API, scheduler + scheduler backtest, small React dashboard, docker-compose, CI.
**Out of scope:** marginal (MOER) emissions, all 64 BAs, non-US grids, auth/billing, a hosted production deployment, a k8s/cloud scheduler integration (a CLI example only), and sub-hourly data.

---

## 1. Requirements

### Functional
1. **FR1** Ingest hourly EIA-930 data per BA: net generation, CO₂ estimate, demand and day-ahead demand forecast, from EIA's per-BA workbook (keyless, refreshed daily). *Revised in M1, see ADR-001: the bulk CSVs lack CO₂.*
2. **FR2** Ingest hourly weather forecasts (temperature, wind speed at 100 m, shortwave radiation) for a representative point set per BA, using forecasts *as issued at the time* for training (no leakage).
3. **FR3** Derive hourly **average carbon intensity** (kg CO₂/MWh = CO₂ ÷ net generation) per BA. Flag and handle missing, duplicate and DST hours.
4. **FR4** Train a per-BA forecaster that outputs P10/P50/P90 intensity for each hour of the next 48 h, from data actually available at forecast issue time.
5. **FR5** Run a rolling-origin backtest and persist metrics (MAE, MAPE, pinball loss, interval coverage) against two baselines: seasonal-naive (same hour, last available day) and a 7-day hourly profile.
6. **FR6** `GET /v1/forecast/{ba}` returns the latest forecast with issue time, model version and quantiles.
7. **FR7** `POST /v1/schedule` takes `{ba, duration_hours, earliest_start, deadline, risk: "p50"|"p90"}` and returns the best start time, the expected emissions for run-now vs. best, and the savings range.
8. **FR8** `GET /v1/backtest/{ba}` returns stored forecast and scheduler backtest results.
9. **FR9** Dashboard: pick a region, see the forecast band against recent actuals, try the scheduler, and see the backtest table.
10. **FR10** `GET /healthz` and `GET /readyz` expose data freshness: the last ingested hour per BA and the forecast age.

### Non-functional
| NFR | Target | Reasoning |
|---|---|---|
| Latency | `/schedule` p95 < 50 ms, `/forecast` p95 < 20 ms | Forecasts are precomputed, so a request is a read plus an O(n) window scan |
| Throughput | ≥ 200 RPS on one container (to be measured) | Read-only, cacheable |
| Availability | Serve the last good forecast if ingestion fails and return `stale: true` | The forecast degrades gracefully instead of returning 5xx |
| Consistency | Forecast versions are immutable; a read always returns one complete forecast run | Write the new run, then flip the pointer in one transaction |
| Freshness | Forecast regenerated daily after EIA's ~4 p.m. ET CO₂ release | Bound by the upstream lag |
| Cost | $0 to run locally; free public data only | Frugality |
| Security | No secrets in the repo; EIA key via env; input validation on all endpoints; rate limiting not in v1 (documented) | — |
| Privacy | No user PII collected | — |

### Back-of-envelope
- **Storage:** 5 BAs × 8,760 h/yr × ~4 yrs ≈ 175k rows of grid data, plus weather (≈ 5 BAs × 3 points × 48 h horizon × 365 issues × 4 yrs ≈ 1M rows, ~100 MB). This is trivially small for Postgres. At all 64 BAs it's still under 2 GB.
- **Forecast writes:** 5 BAs × 48 h × 3 quantiles = 720 rows/day.
- **Reads:** a public API for small teams might see 1k users × a few calls/day, under 1 QPS average. Even 1,000× that (≈1k QPS) is served by caching one forecast per BA in memory.
- **Training:** LightGBM on ~35k rows/BA takes seconds on a laptop. A full rolling backtest (≈ 52 weekly refits × 5 BAs) is estimated at minutes, to be measured.

---

## 2. Architecture

```mermaid
flowchart LR
  subgraph Sources[Public data]
    EIA[EIA-930<br/>bulk CSV + API v2]
    OM[Open-Meteo<br/>historical + live forecasts]
  end
  subgraph Worker[worker container · daily cron]
    ING[ingest] --> CLEAN[clean + derive intensity]
    CLEAN --> FEAT[feature builder<br/>availability-aware]
    FEAT --> TRAIN[train / predict<br/>LightGBM quantile]
    TRAIN --> BT[backtest runner]
  end
  EIA --> ING
  OM --> ING
  CLEAN --> PG[(PostgreSQL)]
  TRAIN --> PG
  BT --> PG
  TRAIN -->|model artifacts| VOL[(models volume)]
  PG --> API[FastAPI service<br/>in-process TTL cache]
  API --> WEB[React + TS dashboard]
  API --> CLI[CLI / CI job example]
```

All request paths are synchronous reads. Ingestion, training and backtesting are asynchronous batch work that the worker runs on a daily schedule. There's no message queue: one producer runs once a day, so a queue would add operational cost with no benefit (see ADR-004).

### Flow 1: daily forecast refresh
```mermaid
sequenceDiagram
  participant Cron as Worker scheduler
  participant EIA as EIA API v2
  participant OM as Open-Meteo
  participant DB as Postgres
  participant M as Model
  Cron->>EIA: fetch last 7 days (idempotent upsert window)
  EIA-->>Cron: hourly rows per BA
  Cron->>DB: UPSERT grid_hourly (ba, ts_utc) + revision count
  Cron->>OM: fetch 48h forecast for BA points
  Cron->>DB: INSERT weather_forecast (issued_at, valid_at, ...)
  Cron->>DB: SELECT features as-of issue_time
  Cron->>M: predict P10/P50/P90 for next 48h
  Cron->>DB: INSERT forecast_run + forecast_point (one txn), mark run current
  Note over Cron,DB: On any failure the previous run stays current; /readyz reports staleness
```

### Flow 2: schedule a job
```mermaid
sequenceDiagram
  participant C as Client
  participant API as FastAPI
  participant Cache as TTL cache
  participant DB as Postgres
  C->>API: POST /v1/schedule {ba, duration_hours, earliest_start, deadline, risk}
  API->>API: validate (pydantic): duration ≥1, window fits, within forecast horizon
  API->>Cache: get current forecast(ba)
  alt miss
    API->>DB: SELECT current forecast_run + points
    API->>Cache: put (TTL 5 min)
  end
  API->>API: sliding-window sum over chosen quantile, O(n)
  API-->>C: 200 {best_start, run_now_kg_per_mwh, best_kg_per_mwh, savings_pct [p10,p90], forecast_issued_at, model_version, stale}
```

### Data model
```sql
CREATE TABLE balancing_authority (
  code TEXT PRIMARY KEY,            -- 'CISO'
  name TEXT NOT NULL,
  tz   TEXT NOT NULL,
  weather_points JSONB NOT NULL     -- [{lat, lon, weight}]
);

CREATE TABLE grid_hourly (
  ba            TEXT REFERENCES balancing_authority(code),
  ts_utc        TIMESTAMPTZ NOT NULL,
  net_gen_mwh   DOUBLE PRECISION,
  co2_tonnes    DOUBLE PRECISION,
  demand_mwh    DOUBLE PRECISION,
  demand_fcst_mwh DOUBLE PRECISION,
  intensity_kg_mwh DOUBLE PRECISION,   -- derived; NULL if gen<=0 or missing
  quality_flag  SMALLINT NOT NULL DEFAULT 0, -- bitmask: missing, dup, imputed, outlier
  revisions     SMALLINT NOT NULL DEFAULT 0,
  ingested_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (ba, ts_utc)            -- natural key -> idempotent upserts; serves range scans per BA
);

CREATE TABLE weather_forecast (
  ba TEXT, issued_at TIMESTAMPTZ, valid_at TIMESTAMPTZ,
  temp_c REAL, wind100_ms REAL, shortwave_wm2 REAL,
  PRIMARY KEY (ba, issued_at, valid_at)   -- supports "latest issue before T" lookups
);

CREATE TABLE forecast_run (
  id BIGSERIAL PRIMARY KEY,
  ba TEXT NOT NULL, issued_at TIMESTAMPTZ NOT NULL,
  model_version TEXT NOT NULL, is_current BOOLEAN NOT NULL DEFAULT false,
  data_through TIMESTAMPTZ NOT NULL      -- last observed hour used
);
CREATE UNIQUE INDEX one_current_per_ba ON forecast_run(ba) WHERE is_current; -- enforces single current run

CREATE TABLE forecast_point (
  run_id BIGINT REFERENCES forecast_run(id) ON DELETE CASCADE,
  valid_at TIMESTAMPTZ NOT NULL,
  p10 REAL, p50 REAL, p90 REAL,
  PRIMARY KEY (run_id, valid_at)
);

CREATE TABLE backtest_result (
  id BIGSERIAL PRIMARY KEY, ba TEXT, model TEXT, kind TEXT,  -- 'forecast' | 'scheduler'
  period_start DATE, period_end DATE, metrics JSONB, created_at TIMESTAMPTZ DEFAULT now()
);
```
Why these indexes: every query is "one BA, a time range", so a composite `(ba, ts)` primary key gives index range scans, and at this size no partitioning or Timescale is needed (ADR-004). The partial unique index makes "exactly one current forecast per BA" a database invariant instead of application logic.

### API contracts
`GET /v1/forecast/CISO`
```json
{ "ba": "CISO", "issued_at": "2026-12-03T22:00:00Z", "data_through": "2026-12-02T07:00:00Z",
  "model_version": "lgbm-q-2026-12-01", "stale": false, "unit": "kg_co2_per_mwh",
  "points": [{"valid_at": "2026-12-04T00:00:00Z", "p10": 182.1, "p50": 205.4, "p90": 231.0}] }
```
`POST /v1/schedule`
```json
// request
{ "ba": "ERCO", "duration_hours": 3, "earliest_start": "2026-12-04T00:00:00Z",
  "deadline": "2026-12-05T00:00:00Z", "risk": "p50" }
// 200 response
{ "best_start": "2026-12-04T13:00:00Z", "run_now_avg": 412.0, "best_avg": 301.5,
  "savings_pct": {"p50": 26.8, "p10": 18.0, "p90": 33.1},
  "forecast_issued_at": "2026-12-03T22:00:00Z", "model_version": "lgbm-q-2026-12-01", "stale": false }
// 422 if the window is shorter than duration or outside the forecast horizon; 404 for an unknown BA
```
The example numbers are illustrative shapes, not results. Errors follow RFC 9457 `application/problem+json`.

---

## 3. Tech stack decisions

| Layer | Choice | Alternatives considered | Why this one | Trade-off accepted | When I'd switch |
|---|---|---|---|---|---|
| Language / API framework | Python 3.12 + FastAPI | Go, Flask, Django | The ML ecosystem and API share one language; pydantic validation; async; my core strength | Slower than Go per core | If the API becomes CPU-bound at high QPS |
| API style | REST + OpenAPI | gRPC, GraphQL | Consumers are scripts, CI jobs and curl, and REST is universally callable | No streaming or typed clients by default | gRPC for internal high-QPS schedulers |
| Database | PostgreSQL 16 | TimescaleDB, DuckDB, InfluxDB | Under 2 GB even at 64 BAs; transactions for "current run" flips; one store for everything | No automatic time partitioning or compression | Timescale at multi-year, all-BA, sub-hourly scale |
| Cache | In-process TTL cache | Redis | One forecast per BA (~5 KB) changes once a day; Redis would add a network hop and a container for nothing | Each replica caches separately (fine for immutable data) | Redis when replicas need shared rate limiting |
| Queue / streaming | None (daily batch in worker) | Kafka, Celery + Redis, Airflow | One daily producer, no fan-out; Kafka would be résumé padding here | No backpressure or retry semantics beyond a cron retry | Celery/Airflow if pipelines grow to many DAGs |
| ML | LightGBM quantile regression | SARIMAX, Prophet, statsforecast ETS, N-BEATS/TFT | Handles exogenous features (weather, demand forecast) and nonlinearity; fast; native quantile objective | Quantiles can cross (fix by sorting); less "deep learning" flash | TFT/N-HiTS if many BAs share one global model and it beats LGBM in the backtest |
| Frontend | React + TypeScript + Vite, Recharts | Streamlit, Next.js | Typed, matches my stack; a single static bundle served by nginx | More code than Streamlit | — |
| Infra / deploy | Docker Compose (api, worker, db, web) | k8s, Render, ECS | One-command local start; $0 | No hosted demo in v1 | Render/Fly for a public demo |
| CI/CD | GitHub Actions: ruff, mypy, pytest + coverage, backtest smoke on a fixture, web build | — | Standard, free for public repos | — | — |
| Observability | structlog JSON logs, `/readyz` freshness, Prometheus `/metrics` (request latency histogram, forecast age gauge) | OpenTelemetry tracing | Freshness is the #1 operational risk; metrics cover it | No distributed tracing (only 2 services) | OTel when more services exist |
| Auth | None in v1 (read-only public data) | API keys, OAuth | No user data; avoids scope creep | Abuse is possible if hosted | API keys + rate limit before any public hosting |
| Testing | pytest, hypothesis (scheduler properties), testcontainers-postgres for integration | unittest | Property tests suit the window-search algorithm | Testcontainers needs Docker in CI (available) | — |

---

## 4. AI/ML decisions

- **Why ML instead of rules?** A rule like "run at 2 a.m." ignores solar and wind variability. A last-day lookup (the seasonal-naive baseline) is a reasonable rule-based approach, and it's included as a baseline the model **must beat**. The ML has to earn its place against it in the backtest.
- **Why not an LLM?** The task is numeric regression over structured time series. An LLM would add cost, latency and non-determinism for no accuracy gain. Skipping it is a deliberate *Are Right A Lot / Frugality* call (ADR-003).
- **Model:** one LightGBM model per BA per quantile (α = 0.1, 0.5, 0.9), with horizons 1–48 h encoded as a feature (direct multi-horizon). It predicts the *residual* against a 7-day same-hour profile. *M2 update:* recency weights (180-day half-life) plus split-conformal calibration on the last 42 days, because raw quantiles covered only 56% (ADR-006). Alternatives are in the stack table. Cost is $0 on CPU.
- **Features, all availability-aware:** intensity lags at ≥ the data lag (the last observed hour, same hour 1/2/7 days before issue), rolling 7-day hourly profile, hour-of-day, day-of-week, holiday, EIA day-ahead demand forecast, weather forecast *as issued* (wind100, shortwave, temperature), and horizon.
- **Leakage control (the core of this project):** each training row is built with `as_of = issue_time` and only includes data whose *publication time* ≤ issue_time. The publication lag is modeled explicitly from EIA's stated release schedule (CO₂ for day D around 4 p.m. ET on D+1). The backtest uses expanding-window, weekly refits and never shuffles.
- **Evaluation:** MAE, MAPE, pinball loss, P10–P90 coverage per BA and horizon bucket (1–12, 13–24, 25–48 h), compared with the two baselines. The scheduler backtest simulates one job per day (durations of 2/4/8 h, a 24 h deadline) and measures the actual CO₂ of the chosen window against run-now and against an oracle with perfect foresight.
- **Evals in CI:** a frozen fixture for one BA runs the full pipeline in CI. The build fails if MAE regresses more than 10 % against a committed baseline JSON, if the model fails to beat seasonal-naive, or if coverage leaves 60–95 %. *M2 update:* the planned 60-day fixture was too short, because the model needs more than 6 months of history to beat naive (cold start, ADR-006). The fixture is now 24 months of real CISO data (1.1 MB of Parquet).
- **Guardrails:** forecasts are clipped to physical bounds (0 to 1,200 kg/MWh); quantiles are sorted to prevent crossing; when data is stale beyond 72 h the API returns `stale: true` and falls back to the 7-day profile, labelled as such; input validation rejects windows beyond the forecast horizon.
- **Cost/latency budget:** training < 1 min per BA and inference < 1 s per BA, both on CPU. Request path: no model call (precomputed), < 50 ms p95.

---

## 5. ADRs
- [ADR-001](adr/001-eia930-as-source-of-truth.md) EIA-930 as the source of truth, with average rather than marginal intensity
- [ADR-002](adr/002-lightgbm-quantile-forecaster.md) LightGBM quantile regression as the forecaster
- [ADR-003](adr/003-no-llm.md) No LLM in v1
- [ADR-004](adr/004-postgres-only-no-queue-no-redis.md) Postgres only: no Kafka, Redis or Timescale
- [ADR-005](adr/005-availability-aware-backtesting.md) Availability-aware, rolling-origin backtesting
- [ADR-006](adr/006-recency-weighting-and-conformal-calibration.md) Recency weighting + split-conformal calibration (added in M2)

---

## 6. Risks, failure modes, open questions
| Risk | Impact | Mitigation |
|---|---|---|
| EIA CO₂ lags ~1 day, so the "nowcast" is really a 24–48 h forecast | Lower accuracy than commercial APIs | Be explicit about it; weather and demand-forecast features carry the signal; publish the honest error |
| DST and duplicate/missing hours; BA local-time reporting | Silent misalignment | Normalize to UTC at ingest; quality-flag bitmask; tests with real DST days |
| Revisions to past values | Training on non-final data | Upsert a 7-day rolling window; count revisions |
| Open-Meteo historical forecasts may not reach back to 2023 for all variables | Leakage if reanalysis is used instead | Verify in M2; if unavailable, train only on the period with as-issued forecasts and document it |
| "OTH" fuel reporting distorts CO₂ for some BAs | Biased intensity | Choose BAs with low OTH share; document it |
| Average vs. marginal emissions debate | An interviewer may challenge whether shifting load really cuts emissions | ADR-001 explains it; marginal is a v2 item |
| Model doesn't beat the baseline in some BA | Weak headline | Report it honestly; that's a finding, not a failure |

**Open questions:** exact EIA API v2 route and facet names (verify against live metadata in M1); weather point selection per BA (start with 3 population/generation centroids).

---

## 7. Milestones (each ends in a working, committed state)
1. **M1 Data foundation:** repo scaffold, compose with Postgres, schema migrations (Alembic), EIA bulk + API ingest, UTC/DST cleaning, intensity derivation, `/healthz` and `/readyz`. Tests on real fixture slices.
2. **M2 Forecasting + backtest:** Open-Meteo ingest, availability-aware feature builder, baselines, LightGBM quantile models, rolling backtest, metrics persisted, CI eval gate.
3. **M3 Serving + scheduler:** `/forecast`, `/schedule`, `/backtest`, scheduler property tests, scheduler backtest (savings against run-now and oracle), load test (p50/p95, RPS).
4. **M4 Dashboard + ops:** React dashboard, Prometheus metrics, full docker-compose one-command start, GitHub Actions CI.
5. **M5 Docs + publish:** README with measured results, INTERVIEW_PREP.md, final DESIGN/ADR sync, public repo, build-log entry.

## Assumptions log
- ~~The EIA API key is free and the owner registers for it.~~ No longer needed: the per-BA workbook has everything (ADR-001, revised in M1).
- Average intensity is accepted for v1 (ADR-001).
- No hosted deployment in v1.

## Outcome vs success metrics (measured 2026-12-03, see `reports/`)
| Metric | Target | Measured | Met? |
|---|---|---|---|
| MAE vs seasonal-naive | Beat in ≥4 of 5 BAs | Beat in **5 of 5** (−12.7% to −47.0%) | ✅ |
| P10–P90 coverage | 75–85% | 78.7–80.1% | ✅ (after ADR-006; raw was 53–70%) |
| `/schedule` p95, warm, local | < 50 ms | 4.2 ms single-client; 264 ms at 32 concurrent clients (queueing) | ✅ at nominal load |
| Throughput, one host | ≥ 200 RPS | 373 (schedule) / 445 (forecast) req/s, 2 workers | ✅ |
| Backtested CO₂ cut vs run-now | Report honestly | 0.1–5.9% for 4 h jobs (62–70% of oracle outside CISO); 59.5% vs fixed 02:00 in CISO | Reported |
| Time to first answer | ≤ 5 commands | `git clone`, `cd`, `docker compose up --build`, open the browser | ✅ (first worker run downloads ~450 MB) |

## Change log (design changes forced by reality)
- **M1, data source:** the six-month CSVs have no CO₂, so we switched to the per-BA workbook, which needs no API key (ADR-001 revised).
- **M1, publication lag measured:** the workbook served around 17:12 UTC on day D holds CO₂ through local D-1 and the demand forecast through local D. The availability rules in `ml/availability.py` encode exactly this.
- **M1, weather archive:** Open-Meteo previous-runs data is complete from about 2024-02. Training therefore starts 2024-02-01, and 2023 is used only for lag features. Runs 1, 2 and 3 days old are stored, and a 6 h publication buffer picks which run is legal for each horizon.
- **M2, calibration:** the first backtest under-covered (56 % vs 80 %) and was biased under drift, so we added recency weighting and split-conformal calibration (ADR-006).
- **M2, eval fixture:** grown from 60 days to 24 months after the gate showed a cold-start weakness.
- **M2, feature:** weather *deltas* against the reference day were added, so the model sees "tomorrow vs the day being copied".
- **M3, the "run-now" baseline is arrival-time dependent:** the scheduler backtest showed CISO gains near 0% against run-now (jobs arrive at 10:00 PST, already clean) but 59.5% against a fixed 02:00 start. Both comparisons are now reported.
- **M4, build:** uv is installed via pip in the image, because BuildKit metadata lookups to ghcr.io timed out locally. The web build uses Node 22.
- **M1, migrations:** we use plain-SQL migrations with a `schema_migrations` table instead of Alembic, because one schema file doesn't justify an ORM migration tool.
