# ADR-002: LightGBM quantile regression as the forecaster
**Status:** Proposed · 2026-12-03

## Context
We need P10/P50/P90 forecasts 1–48 h ahead per BA, with exogenous inputs (weather forecasts, EIA day-ahead demand forecast), on about 35k hourly rows per BA, trainable on a laptop in CI.

## Decision
Direct multi-horizon LightGBM with `objective=quantile`, one model per (BA, α), and horizon as a feature. Sort the quantiles after prediction to remove crossings.

## Alternatives
- **Seasonal naive / 7-day profile**: kept as **baselines** the model must beat.
- **SARIMAX**: linear, slow with many exogenous variables, and weak at regime changes such as solar ramps.
- **Prophet**: weak on hourly multi-seasonality with strong exogenous drivers; intervals are not calibrated quantiles.
- **TFT / N-HiTS (deep)**: heavier, needs a GPU to be practical and is harder to debug; not justified at 5 BAs × 35k rows.
- **Conformal intervals around a point model**: an attractive v2 alternative for calibration guarantees.

## Consequences
- Fast and explainable (feature importance); runs in CI.
- Three models per BA (15 total) to version.
- Quantiles aren't guaranteed to be calibrated, so empirical coverage is measured and reported.
