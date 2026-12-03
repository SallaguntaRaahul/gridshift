# ADR-005: Availability-aware, rolling-origin backtesting
**Status:** Proposed · 2026-12-03

## Context
A naive time-series split leaks future information. EIA values for "yesterday" don't exist yet at forecast time, and reanalysis weather is not what a forecaster would have seen. Leakage would inflate the results, and an interviewer would rightly attack them.

## Decision
Every feature is built "as of" the issue time, using a modeled publication time per source (EIA CO₂: D+1 16:00 ET; demand forecast: D 11:00 ET for D+1; weather: the forecast issue time). Use an expanding-window, weekly-refit rolling-origin backtest. The scheduler is evaluated on **actual** intensity, using decisions made from the **forecast**.

## Alternatives
- Random k-fold: invalid for time series.
- A single train/test split: one origin gives noisy, optimistic estimates.

## Consequences
- More complex feature code (as-of joins), with property tests that assert no feature timestamp exceeds its publication time.
- The results will look worse than a leaky setup would, but they're honest.
