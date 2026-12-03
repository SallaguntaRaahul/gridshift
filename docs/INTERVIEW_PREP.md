# GridShift — Interview Prep (private study guide)

> Every number in this guide comes from `reports/RESULTS.md` or `reports/loadtest.json`, which are produced by commands in this repo. If you re-run them, update this file. Never quote a number you can't reproduce.

## 1. Elevator pitches

**30 seconds.** "Carbon intensity on the US grid swings a lot hour to hour, but free forecasts barely exist. I built GridShift, an open forecasting and scheduling service on public EIA data. It predicts the next 48 hours of carbon intensity for five US grids with calibrated uncertainty, and tells a batch job when to start. Over a 12-month leakage-free backtest it beat naive baselines by 13 to 47 percent, and its 80% intervals actually cover about 80%."

**2 minutes.** Add these points:
- **The data problem.** EIA publishes CO₂ a day late, so I measured the real publication lag from the file's timestamps and built every feature *as of* the forecast time. Weather comes from archived forecasts as they were issued, not from what actually happened.
- **The model.** LightGBM quantile regression on residuals against a 7-day profile.
- **The surprise.** Raw intervals only covered 56%, because California's grid got 32% cleaner in a year. I fixed it with recency weighting and conformal calibration.
- **The system.** A FastAPI service with an O(n) scheduler, Postgres, a React dashboard, Docker, and CI with an eval gate that fails the build if accuracy regresses.

**5 minutes.** Add these:
- the architecture walkthrough (section 3)
- the scheduler backtest result, and why CISO barely beats "run now" but beats "2 a.m." by 60%
- one decision I'd defend: no Kafka, Redis or LLM
- one weakness I'd own: average vs marginal emissions

## 2. STAR story

- **Situation:** Platform teams want to cut compute emissions by shifting flexible jobs to cleaner hours. Commercial forecasts are paid or restricted (WattTime's free tier covers one region; Electricity Maps' free tier is for academics). EIA's free data is a day late and raw.
- **Task:** Build a free, trustworthy 48-hour forecast and a scheduling API for five large US grids, and prove it works without fooling myself.
- **Action:**
  - Probed the real sources first, and switched the data source when the CSVs turned out to lack CO₂.
  - Measured the publication lag and encoded it as availability rules.
  - Built leakage-free features from archived as-issued weather forecasts.
  - Trained LightGBM quantile models on residuals.
  - Found the intervals under-covered (56% vs 80%) because of grid drift, compared three fixes in a backtest, and shipped recency weighting plus split-conformal calibration.
  - Wrapped it in FastAPI, Postgres, a daily worker, a React dashboard, Docker and CI with an eval gate.
- **Result:**
  - 12-month backtest across 5 regions: MAE 12.7% (CISO) to 47.0% (MISO) lower than seasonal-naive; P10–P90 coverage 78.7–80.1%.
  - The scheduler captured 62–70% of perfect-hindsight savings for 4-hour jobs in ERCO, MISO, PJM and NYIS. In California it cut intensity 59.5% against a fixed 2 a.m. start.
  - API p95 of 4.2 ms single-client; 370–445 req/s at 32 concurrent clients on a laptop.
  - 48 tests, 83% coverage.


---

## 3. Architecture walkthrough script (whiteboard, about 4 minutes)

Draw these left to right while you talk:

1. **Two boxes on the left: "EIA-930 workbook" and "Open-Meteo".** "Both are free public sources. EIA gives me, per grid region, hourly generation and EIA's own CO₂ estimate. Open-Meteo gives weather forecasts, and importantly its *archive of past forecasts as they were issued*, which matters for honest backtesting."
2. **The worker box.** "Once a day at 18:00 UTC, which is after EIA refreshes the workbook around 17:00, a worker does five steps:
   - ingest: download the workbook only if it changed, using If-Modified-Since
   - clean: put everything on a gap-free hourly UTC grid with a quality bitmask
   - derive intensity: CO₂ divided by generation. I validated it against EIA's published number to within 0.001 kg/MWh.
   - build features
   - train and publish the forecast"
3. **The Postgres cylinder.** "One database. `grid_hourly` uses the natural key (ba, ts), so re-ingesting is an idempotent upsert, and I count revisions when EIA changes history. Forecasts are immutable *runs*: a partial unique index guarantees exactly one current run per region, and publishing is a single transaction that inserts the run and flips the pointer."
4. **The API box.** "FastAPI serves precomputed forecasts, so there's no model in the request path. A per-process TTL cache holds one ~5 KB forecast per region. `/schedule` is an O(n) sliding-window minimum over the forecast."
5. **The dashboard box, plus an arrow to 'your CI job / cron'.**
6. **Under the worker, write "availability rules".** "This is the core of the project. CO₂ for local day D is only published on D+1. So at 18:00 UTC my newest observation is local midnight, which means the forecast is really 18 to 66 hours past the last data point. Every feature is computed *as of* the issue time, and the backtest only trains on targets that had been published by the refit date. There's a property test that poisons all future values with 9,999 and asserts no feature ever sees them."
7. **Close with:** "Then I backtested a year, monthly refits, against two naive baselines, and simulated a daily job scheduled from the forecast but scored on what actually happened."

## 4. Every decision explained

| Decision | Choice | Alternatives | Why | Trade-off | When I'd change |
|---|---|---|---|---|---|
| Data source | EIA-930 per-BA workbook | Six-month CSVs, EIA API v2, WattTime, Electricity Maps | Only keyless daily source *with CO₂* (CSVs have no CO₂, which I found by downloading one) | 75–115 MB download per BA per day | At 64 BAs: API v2 + reconstruct CO₂ from fuel mix × EIA factors |
| Signal | Average intensity | Marginal (MOER) | Free, public, matches EIA | Shifting load changes *marginal* plants, not average | WattTime MOER where licensed; compare both |
| Model | LightGBM quantile (3 models) + recency weights + split-conformal calibration | SARIMAX, Prophet, TFT/N-HiTS, a single point model + Gaussian errors | Handles exogenous weather and nonlinear interactions; fast on CPU; quantile objective gives intervals directly | Intervals needed calibration; one model per quantile | A global model across 64 BAs; a deep model only if it wins the same backtest |
| Target | Residual vs 7-day same-hour profile | Raw intensity | Trees can't extrapolate levels; residuals are stationary-ish | Depends on profile quality | — |
| Calibration | Split CQR on the last 42 days: median shift + symmetric widening | Raw quantiles; full-refit + CQR | Raw coverage was 53–56% against an 80% target; CQR fixed it to ~79% | Final model doesn't train on the newest 6 weeks | Adaptive conformal (ACI) for faster drift response |
| DB | Postgres only | TimescaleDB, DuckDB | <2 GB; transactions for the current-run flip | No compression or partitioning | Billions of rows / sub-hourly |
| Cache | In-process TTL | Redis | Immutable 5 KB objects, changed once a day | Per-replica cache, cold start per pod | Shared rate limiting, or many replicas |
| Queue | None | Kafka, Celery | One producer, one daily batch | No backpressure semantics | Many pipelines, or a streaming source |
| API | REST + OpenAPI, RFC 9457 errors | gRPC, GraphQL | Callers are scripts and CI | — | Internal high-QPS scheduler → gRPC |
| Migrations | Plain SQL + `schema_migrations` + advisory lock | Alembic | One schema file | No autogenerate | Once there are multiple contributors and frequent changes |
| Scheduling | Exact O(n) sliding-window min; ties to earliest | ILP / heuristics | The problem is 1-D, so the exact answer is cheap | Single job, no capacity constraints | Fleet scheduling with capacity: ILP / greedy with constraints |

## 5. Component deep dives (code tour)

- `src/gridshift/ingest/eia.py`
  - `download_workbook`: conditional GET with If-Modified-Since, streamed to a `.part` file then an atomic rename, so a failed download never corrupts the last good file.
  - `normalize`: a column map, plus a schema check that **fails loudly** if EIA renames a column.
- `src/gridshift/clean.py` `clean`:
  - stable sort, then dedupe keeping the last row (a real bug I caught with a test: the default quicksort isn't stable, so the "later row wins" rule was violated)
  - reindex to a gap-free hourly grid
  - `Quality` IntFlag bitmask
  - intensity = CO₂ ÷ positive generation, setting outliers and near-zero-generation hours to NULL
- `src/gridshift/ml/availability.py`: the publication rules as code. `data_through(issue, tz)` is local midnight, and the unit test pins the observed real values (CISO 08:00Z, ERCO 06:00Z, PJM 05:00Z).
- `src/gridshift/ml/features.py` `build_rows`: vectorized; one row per (issue, horizon).
  - lags are referenced back by whole days, `k1 = ceil(gap_h/24)`, so they always land at or before `data_through`
  - the weather run is chosen by `weather_lead_days(h) = ceil((h+6)/24)`
  - weather *deltas* against the reference day capture "tomorrow is windier than the day I'm copying"
- `src/gridshift/ml/model.py` `LgbmQuantile.fit`:
  - weights halve every 180 days of age
  - CQR split: the proper set is targets published before the cut (an embargo, so no overlap), and the calibration set is the last 42 days of issues
  - `shift` = median residual on calibration; `widen` = the 80%·(1+1/n) quantile of the conformity scores
- `src/gridshift/ml/backtest.py` `run`: monthly refits. The training set is filtered by `y_published_at <= refit_date`, not by issue date. That's the subtle part.
- `src/gridshift/scheduler.py`:
  - `window_means` (cumsum trick)
  - `plan` validates that the forecast covers the whole requested window, otherwise 422
  - `backtest` + `summarize_backtest` score decisions on actual intensity against run-now, a fixed 02:00 local start, and an oracle
- `src/gridshift/pipeline.py` `publish_forecast`: insert run → insert points → unset old current → set new current, all in one transaction. The partial unique index makes a race impossible.
- `src/gridshift/api/app.py`: problem+json errors, a latency histogram labelled with the *route template* (bounded cardinality), and `/readyz` with per-region freshness.
- `tests/unit/test_features_leakage.py`: the poisoned-future property test.

## 6. AI/ML deep dive

- **Framing:** a 48-hour-ahead quantile regression of hourly average grid carbon intensity, from data 18–66 hours old plus weather forecasts. There's no LLM (ADR-003), because the problem is numeric and structured.
- **Features (about 30 per region):**
  - intensity lags: same hour 1, 2 and 7 days back from the last observation, plus a 7-day profile and 24 h / 168 h means
  - calendar features and US holidays
  - the EIA day-ahead demand forecast, but only for local days it was published for
  - weather at 3 points per region (temperature, 100 m wind, shortwave irradiance), with wind and irradiance deltas against the reference day
- **Why residual against the profile:** trees can't output values outside the range they saw in training, and CISO's level fell 32% year over year. Residuals keep the model in range.
- **Failure case I hit:**
  - What happened: the first CISO backtest had P10–P90 coverage of 55.7% (target 80%) and a +10 kg/MWh bias.
  - Diagnosis: CISO's mean intensity fell from 169 (2025) to 115 (2026) because of batteries and solar, so the model trained on older years over-predicted.
  - Recency weighting alone didn't fix it: bias stayed +10.4 and coverage 52.8%.
  - Fix: split-conformal calibration on the last 6 weeks. It shifts the median by the recent bias and widens intervals to hit 80%. Result: coverage 78.6%, bias +3.6, MAE 26.3 vs 30.1 naive.
  - Rejected variant: refitting on the full data after calibrating was *worse* (MAE 27.0), because the offsets no longer match the model they're applied to.
- **Cost math:** training takes seconds to tens of seconds per region on a laptop CPU (`reports/RESULTS.md` has the timings). Serving is a DB read plus an O(48) scan. The marginal cost per request is effectively zero, and there are no paid APIs.

## 7. Scaling story

| Scale | What breaks first | Fix |
|---|---|---|
| 10× regions (≈50 BAs) | Daily download (~5 GB/day of workbooks); worker runtime grows linearly | Switch to EIA API v2 for daily deltas, keeping the workbook for backfill; parallelize per region (a process pool); train a single **global** model with region as a feature |
| 10× API traffic | Nothing much: precomputed, cached reads | Add replicas behind a load balancer; the cache is per replica and data is immutable, so no coordination is needed |
| 100× traffic (thousands of RPS) | Python CPU per request (JSON serialization), DB connections on cold caches | Pre-serialize forecast JSON per region at publish time; CDN/edge cache `GET /forecast` with `Cache-Control` until the next issue; keep `/schedule` in-process |
| 1000× / fleet scheduling | Single-job greedy ignores capacity: everyone piles into the same clean hour, which could *create* a peak | Capacity-aware scheduling (ILP or greedy with per-hour capacity), randomized tie-breaking/jitter, and marginal emissions as the signal |
| Sub-hourly data | Row counts ×12; Postgres tables grow | TimescaleDB hypertables + compression, or Parquet in S3 + DuckDB for training |
| Many model versions | Local model directory | Object storage + a model registry table; MLflow only if experiments multiply |

## 8. Failure modes and reliability

- **EIA down or the workbook is late:** the download fails, `ingest_log` records the error, and the previous forecast stays current. The API serves it with `stale: true` after 72 h, and `/readyz` shows per-region age. The worker retries every 30 minutes, six times.
- **EIA changes the workbook schema:** `WorkbookSchemaError` fails loudly *before* writing anything. The test covers it.
- **EIA revises history:** the upsert overwrites only when values changed, and `revisions` counts changes to CO₂ that was already ingested.
- **Open-Meteo down:** live weather is missing, so weather features are NaN. LightGBM handles missing values natively, the forecast degrades, and nothing crashes. Worth adding: alert on the weather NaN rate.
- **DB down:** `/readyz` returns 503. Cached forecasts keep serving until the TTL (5 min) expires, then requests fail with 5xx. Improvement: serve stale-from-cache on DB error (stale-while-error).
- **Partial publish:** impossible. The run and its points are written in one transaction, and the current-run flip happens in the same transaction.
- **Two workers racing:** the migration advisory lock serializes schema changes. The partial unique index rejects a second current run, and the losing transaction rolls back.
- **Idempotency:** re-running ingestion is a no-op (`ON CONFLICT ... WHERE IS DISTINCT FROM`). Re-running forecast creates a new run with the same version string, which is harmless (a gap: the version could include a hash of the inputs).
- **Timeouts:** HTTP timeout of 300 s for the large workbook and 60–120 s for weather. Requests never call external services.

## 9. Security and privacy

- No user data and no PII. The API is read-only apart from the `/schedule` computation, which writes nothing.
- No secrets in the repo. The DB password is a local-only default in compose, overridable via `POSTGRES_PASSWORD`. There's no API key at all, by design.
- Input validation:
  - pydantic bounds (`duration_hours` 1–24)
  - timezone-aware datetimes are required (naive datetimes are rejected with 422)
  - the region code must exist (404 otherwise)
  - the schedule window must sit inside the forecast
  - parameterized SQL everywhere
- The container runs as a non-root user (uid 10001).
- CI runs `pip-audit` and `npm audit`.
- Gaps to admit: no rate limiting or auth, so the API isn't safe to expose publicly as-is (ADR-004 / DESIGN NFR). CORS is `*`, which is fine for public read-only data and would be tightened if it were hosted.

## 10. Measured results (numbers to memorize) and how I measured them

**Forecast** (`gridshift backtest --start 2025-12-01 --end 2026-11-30`):
- Daily 18:00 UTC issues, horizons 1–48 h, 12 monthly refits, about 355–361 issues per region.
- Scored against EIA actuals published later.
- MAE in kg CO₂/MWh (model vs seasonal-naive):
  - ERCO 31.9 vs 55.4 (−42.5%)
  - MISO 27.0 vs 50.9 (−47.0%)
  - PJM 15.5 vs 22.5 (−30.8%)
  - NYIS 13.9 vs 21.4 (−35.2%)
  - CISO 26.3 vs 30.1 (−12.7%)
- P10–P90 coverage is 78.7–80.1% everywhere (target 80%). Before calibration it was 53–70%.
- By horizon: in CISO, seasonal-naive is slightly better at 1–12 h (20.7 vs 21.4). Everywhere else the model wins at every horizon bucket.

**Scheduler** (same backtest):
- Setup: one job per day arriving at 18:00 UTC, may start any hour in the next 24 h. The choice is made on the P50 forecast and scored on actual intensity.
- 4-hour jobs, CO₂ cut vs run-now:
  - ERCO 5.9% (66% of oracle)
  - NYIS 5.0% (70%)
  - MISO 3.6% (62%)
  - PJM 2.6% (68%)
  - CISO 0.1% (2%)
- Against a fixed 02:00 local start: CISO 59.5%, ERCO 35.5%, MISO 14.2%.
- Why CISO is low vs run-now: 18:00 UTC is 10:00 PST, already solar hours. The oracle itself only gets 6.4% there.

**API** (`scripts/loadtest.py`, uvicorn with 2 workers, M3 Pro laptop, generator on the same machine):
- `/schedule` p50/p95: 2.4/4.2 ms with 1 client; 373 req/s with p95 264 ms at 32 clients (queueing).
- `/forecast`: 1.8/3.2 ms with 1 client; 445 req/s at 32 clients.

**Pipeline:**
- Train and publish: about 11 s per region.
- Backtest: about 100 s per region (8.4 min total).
- Derived intensity matches EIA's published intensity to within 0.001 kg/MWh.

**Quality:** 48 tests, 83% line coverage. The CI eval gate (24-month CISO fixture) shows MAE 29.8 vs 32.7 naive with 83% coverage.


## 11. Challenges I hit and how I debugged them

1. **The data source in the design was wrong.** I planned to use the six-month CSVs plus the API. Downloading one CSV showed it has no CO₂ columns, so I switched to the per-BA workbook and revised ADR-001. Lesson: probe the real data before committing to a design.
2. **Publication lag.** By comparing the workbook's `Last-Modified` header (2026-12-02 17:12 GMT) with its last non-null CO₂ hour per region, I found CO₂ arrives through *local* midnight, which differs per time zone. I encoded it as `data_through()` and pinned the observed values in a test.
3. **Weather leakage.** A "forecast from 24 h before" isn't available 24 h before, because model runs publish hours late. I added a 6-hour buffer and stored runs 1, 2 and 3 days old so every horizon up to 48 h has a legal run.
4. **The duplicate-row bug.** `sort_values` defaults to an unstable quicksort, so "later duplicate wins" silently failed. A unit test with an injected duplicate caught it, and the fix was `kind="stable"`.
5. **pandas 3 copy-on-write.** `to_numpy()` started returning read-only views, which crashed in-place masking. Fixed with explicit `copy=True`.
6. **Under-covering intervals and drift** (section 6): diagnosed by looking at the yearly mean per region, fixed with CQR, and chose the variant by a backtest comparison rather than intuition.
7. **Cold start found by the eval gate:** my first CI fixture had 7 months of data, and the calibrated model *lost* to naive on it (37.3 vs 32.7). Rather than loosening the gate, I grew the fixture to 24 months to match production conditions, and documented that a new region needs about 12 months of history.
8. **Docker Hub timeouts:** BuildKit metadata lookups for `ghcr.io/astral-sh/uv` and `node:20-alpine` kept timing out locally. I installed uv via pip and used a Node 22 base that was already cached. Small, but it's the kind of thing that happens in real infra.
9. **CLI parsing:** `--regions` with `nargs="*"` swallowed the subcommand name. Changed to a comma-separated list.

## Weaknesses an interviewer may probe (be honest about these)

1. **Average vs marginal emissions.** The biggest conceptual hole. Shifting load doesn't change the average mix; it changes what the *marginal* plant does. Own it, explain why (free data, location-based reporting), and name MOER as v2.
2. **Short horizons are not better than naive.** For hours 1–12 after issue, seasonal-naive is about as good as or better than the model in some regions (see the horizon table). That's because "hour 1" is really 18+ hours past the last observation. The model's value is at 13–48 h.
3. **Cold start.** With fewer than about 6 months of history the calibrated model loses to naive (eval-gate experiment: MAE 37.3 vs 32.7). A new region needs a fallback.
4. **Coverage is approximately calibrated, not guaranteed.** Split conformal assumes exchangeability, which time series under drift violate.
5. **The weather points are hand-picked.** Three points per region chosen by judgement, not optimized. A gridded or population/capacity-weighted design would be more defensible.
6. **Scheduler savings use average intensity and assume equal energy per hour.** Real jobs have variable power draw, and moving them can have costs (spot pricing, SLAs, data freshness).
7. **There's one worker and no auth or rate limiting.** Fine for a portfolio and local use, not for public hosting.
8. **The backtest covers 12 months, one refit cadence and one hyperparameter set.** The hyperparameters weren't tuned. That's partly deliberate (no test-set tuning), but it also means there's likely headroom.
9. **EIA's own CO₂ estimates use annual average fuel factors per BA**, so hour-to-hour variation in plant efficiency isn't captured. The model forecasts EIA's estimate, not "truth".
10. **The 5 regions aren't independent samples.** Don't overstate generality.

## 12. What I'd do differently / v2

- Marginal emissions (WattTime MOER for CAISO_NORTH) as a second signal, comparing schedules under each.
- A global model across all 64 BAs on the API v2 path, with per-region embeddings via categorical features.
- Adaptive conformal inference for faster recovery from drift.
- Fleet-aware scheduling with capacity constraints, so many jobs don't create a new peak.
- Serve stale-from-cache when the DB fails, plus a CDN cache for GET endpoints.
- An inputs hash in the model version, and the training data snapshot stored for reproducibility.
- A GitHub Action / CLI (`gridshift wait --region ERCO --duration 2h --deadline 12h`) so CI pipelines can actually use it.

## 13. Likely interview questions (with model answers)

### Technical deep dives
1. **How do you know your backtest isn't leaking?** "Three layers. Availability rules derived from the real publication schedule. Training rows filtered by *publication* time of the target, not issue time. And a property test that sets every value after `data_through` to 9,999 and asserts no feature exceeds 9,000. Weather uses archived as-issued runs with a 6-hour publication buffer."
2. **Why LightGBM over a deep model?** "About 40k rows per region with strong exogenous drivers, on a CPU budget. GBMs are the standard strong baseline for tabular time series with features. I'd only switch if a deep model beat it in the *same* backtest harness, and the harness makes that a one-line experiment."
3. **Explain conformal calibration.** "Hold out recent data. Compute a conformity score for each point: how far outside the predicted interval it fell, max(q10 − y, y − q90). The 80%(1+1/n) quantile of those scores is how much to widen the interval so 80% of future points fall inside, assuming exchangeability. I also shift the median by the recent median error to handle drift."
4. **Why is coverage still not exactly 80%?** "Exchangeability is violated by drift and seasonality, and calibration is split by time. 78–79% is close. Adaptive conformal would correct online."
5. **Why predict a residual?** "Trees can't extrapolate below the minimum they've seen. CISO hit new lows in 2026. A residual against the recent 7-day profile is level-invariant."
6. **How does `/schedule` work and what's its complexity?** "Filter the forecast to the window, check it's contiguous and covers the whole window, then a cumulative-sum sliding mean over the chosen quantile. O(n), with ties going to the earliest start."
7. **How do you avoid serving a half-written forecast?** "Run plus points plus the pointer flip in one transaction, with a partial unique index `WHERE is_current` so the DB enforces one current run."
8. **What happens if EIA revises data?** "The upsert with `IS DISTINCT FROM` only rewrites changed rows and increments `revisions` when CO₂ that was already ingested changes. The 7-day profile and lags pick up the revised values at the next run."
9. **Why average, not marginal, emissions?** "Average is what's free and public. Strictly, shifting load affects the marginal generator, so average is a proxy. The README says so, and MOER is the v2 item. Average is still what most corporate reporting (location-based Scope 2) uses."
10. **How do you handle DST?** "Everything is stored in UTC hour-ending. Local time is only used to derive calendar features and publication days. The fixture is the real DST week of March 2024, and the test asserts a continuous hourly UTC grid."

### System design follow-ups
1. **Scale to all US grids and 10k RPS?** See section 7: API deltas, a global model, pre-serialized forecasts, CDN.
2. **Make it multi-tenant with API keys?** "An API gateway or middleware with hashed keys in Postgres, a per-key token bucket in Redis (this is where Redis earns its place), and usage metering."
3. **What if everyone shifts to the same hour?** "Herding. Capacity-aware fleet scheduling, jitter among near-ties (within ε of the minimum), and marginal signals."
4. **Real-time instead of daily?** "Real-time CO₂ needs a different source (ISO APIs with 5-minute fuel mix). Then a streaming ingest (Kafka or ISO polling), nowcasting at short horizons, and the same API."
5. **Model monitoring in production?** "Log every forecast. When actuals publish, compute rolling MAE and coverage per region, export them as Prometheus gauges, and alert if coverage drops below 70% or MAE rises 25% above the backtest. Feature drift checks on weather NaN rates."
6. **Retraining strategy?** "Daily retrain is cheap, and the conformal step re-anchors to the last 6 weeks. I'd add a champion/challenger gate: only promote if the backtest on the last 30 days doesn't regress (the CI eval gate is the offline version of this)."
7. **Make the pipeline exactly-once?** "Ingest is idempotent by natural key, and publishing is transactional. 'At-least-once, idempotent effects' is the honest description."
8. **Multi-region HA?** "Read replicas per region for the API, a single-writer worker with leader election (a Postgres advisory lock), and object storage for models."

### Behavioral (Amazon LPs)
1. **Dive Deep:** "I downloaded the data before trusting the design. The CSVs had no CO₂, so I changed the source and wrote the revised ADR."
2. **Are Right, A Lot:** "I didn't use an LLM or Kafka. I chose by comparing alternatives and wrote the reasoning down in ADRs."
3. **Insist on the Highest Standards:** "I refused leaky backtests: availability rules, embargoed training sets, and a poisoned-future property test, accepting worse-looking numbers."
4. **Customer Obsession:** "The persona is a platform engineer, so the output is a start time with a savings *range*, not a chart. I also compared against what they'd actually do today, a fixed 2 a.m. start."
5. **Frugality:** "$0 infrastructure: keyless data, Postgres only, in-process cache. Every component had to earn its place."
6. **Deliver Results:** "I shipped a working end-to-end system with a measured year-long backtest, CI eval gates and a dashboard, scoped to 5 regions so it finished."
7. **Earn Trust / own mistakes:** "My first model's intervals covered 56% when I claimed 80%. I reported it, diagnosed it as drift, and fixed it with conformal calibration rather than hiding it."

## 14. Concepts to master
- **Quantile regression / pinball loss:** loss = max(α·e, (α−1)·e). Minimizing it gives the α-quantile.
- **Conformal prediction (split, CQR):** distribution-free coverage under exchangeability; conformity scores; the finite-sample (1+1/n) correction.
- **Rolling-origin (walk-forward) backtesting:** expanding window, refit cadence, embargo/purge to avoid target overlap.
- **Data leakage types:** target leakage, look-ahead from publication lag, using reanalysis instead of as-issued forecasts.
- **Average vs marginal emissions:** location-based vs consequential accounting.
- **Balancing authority:** the entity that balances supply and demand in an area. ISO/RTO vs utility BAs.
- **Sliding-window minimum via prefix sums:** O(n).
- **Idempotency and upserts:** `ON CONFLICT`, natural keys.
- **Partial unique indexes:** enforcing "at most one row where X".
- **RFC 9457 problem details**, readiness vs liveness probes, Prometheus histograms and label cardinality.

## 15. Glossary
- **EIA-930:** U.S. Energy Information Administration hourly electric grid monitor form/dataset.
- **BA:** balancing authority (CISO = California ISO, ERCO = ERCOT, PJM, MISO, NYIS = NYISO).
- **Carbon intensity:** kg CO₂ per MWh generated.
- **MOER:** marginal operating emissions rate.
- **Open-Meteo previous-runs API:** archived values from forecasts issued N days before.
- **LightGBM:** gradient-boosted decision trees (histogram-based).
- **CQR:** conformalized quantile regression.
- **Pinball loss:** quantile loss.
- **MAE / MAPE:** mean absolute (percentage) error.
- **Skill score:** 1 − error_model / error_baseline.
- **Coverage:** fraction of actuals inside the predicted interval.
- **Oracle:** the best decision with perfect hindsight.
- **FastAPI / pydantic:** Python web framework / validation.
- **uv:** Python package manager.
- **Testcontainers:** throwaway Docker dependencies for tests.
- **Hypothesis:** property-based testing.
- **Recharts:** React charting.
- **RFC 9457:** HTTP problem details format.
