-- 001: initial schema. Applied by gridshift.db.migrate (plain-SQL migrations, see DESIGN.md §2).

CREATE TABLE IF NOT EXISTS balancing_authority (
    code            TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    tz              TEXT NOT NULL,
    weather_points  JSONB NOT NULL
);

-- One row per BA per hour. ts_utc is the END of the hour (EIA convention).
-- PK (ba, ts_utc): natural key for idempotent upserts and per-BA range scans.
CREATE TABLE IF NOT EXISTS grid_hourly (
    ba                  TEXT NOT NULL REFERENCES balancing_authority(code),
    ts_utc              TIMESTAMPTZ NOT NULL,
    demand_mwh          DOUBLE PRECISION,
    demand_fcst_mwh     DOUBLE PRECISION,
    net_gen_mwh         DOUBLE PRECISION,
    positive_gen_mwh    DOUBLE PRECISION,
    co2_tonnes          DOUBLE PRECISION,
    eia_intensity_lbs_kwh DOUBLE PRECISION,
    gen_coal_mwh        DOUBLE PRECISION,
    gen_gas_mwh         DOUBLE PRECISION,
    gen_nuclear_mwh     DOUBLE PRECISION,
    gen_oil_mwh         DOUBLE PRECISION,
    gen_hydro_mwh       DOUBLE PRECISION,
    gen_solar_mwh       DOUBLE PRECISION,
    gen_wind_mwh        DOUBLE PRECISION,
    gen_other_mwh       DOUBLE PRECISION,
    intensity_kg_mwh    DOUBLE PRECISION,
    quality_flag        SMALLINT NOT NULL DEFAULT 0,
    revisions           SMALLINT NOT NULL DEFAULT 0,
    ingested_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (ba, ts_utc)
);

-- Weather forecasts as issued. lead_days = 1 means "the forecast issued ~24h before valid_at".
CREATE TABLE IF NOT EXISTS weather_forecast (
    ba              TEXT NOT NULL REFERENCES balancing_authority(code),
    point           TEXT NOT NULL,
    valid_at        TIMESTAMPTZ NOT NULL,
    lead_days       SMALLINT NOT NULL,   -- 0 = live (latest run), 1/2 = previous-day runs
    temp_c          REAL,
    wind100_kmh     REAL,
    shortwave_wm2   REAL,
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (ba, point, lead_days, valid_at)
);

CREATE TABLE IF NOT EXISTS forecast_run (
    id              BIGSERIAL PRIMARY KEY,
    ba              TEXT NOT NULL REFERENCES balancing_authority(code),
    issued_at       TIMESTAMPTZ NOT NULL,
    data_through    TIMESTAMPTZ NOT NULL,   -- last observed hour used as input
    model_version   TEXT NOT NULL,
    is_current      BOOLEAN NOT NULL DEFAULT false,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Database-enforced invariant: at most one current forecast per BA.
CREATE UNIQUE INDEX IF NOT EXISTS forecast_run_one_current_per_ba
    ON forecast_run (ba) WHERE is_current;
CREATE INDEX IF NOT EXISTS forecast_run_ba_issued ON forecast_run (ba, issued_at DESC);

CREATE TABLE IF NOT EXISTS forecast_point (
    run_id      BIGINT NOT NULL REFERENCES forecast_run(id) ON DELETE CASCADE,
    valid_at    TIMESTAMPTZ NOT NULL,
    p10         REAL NOT NULL,
    p50         REAL NOT NULL,
    p90         REAL NOT NULL,
    PRIMARY KEY (run_id, valid_at),
    CHECK (p10 <= p50 AND p50 <= p90)
);

CREATE TABLE IF NOT EXISTS backtest_result (
    id              BIGSERIAL PRIMARY KEY,
    ba              TEXT NOT NULL REFERENCES balancing_authority(code),
    kind            TEXT NOT NULL CHECK (kind IN ('forecast', 'scheduler')),
    model           TEXT NOT NULL,
    period_start    DATE NOT NULL,
    period_end      DATE NOT NULL,
    metrics         JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS backtest_result_ba_kind ON backtest_result (ba, kind, created_at DESC);

CREATE TABLE IF NOT EXISTS ingest_log (
    id          BIGSERIAL PRIMARY KEY,
    source      TEXT NOT NULL,
    ba          TEXT,
    status      TEXT NOT NULL,
    detail      JSONB,
    at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
