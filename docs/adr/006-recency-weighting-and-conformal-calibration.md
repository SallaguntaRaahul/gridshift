# ADR-006: Recency weighting + split-conformal calibration (CQR) on top of LightGBM quantiles
**Status:** Accepted (M2, 2026-12-03). Added during the build because the first backtest failed its own success metric.

## Context
The first honest CISO backtest (12 months from 2025-12-01, monthly refits, plain LightGBM quantile models) gave:
- MAE 26.9 against seasonal-naive 30.1 (a better point forecast), **but**
- P10–P90 coverage of **55.7%** against an 80% target, and a **+10.3 kg/MWh bias**.

Diagnosis: CISO's mean intensity fell from 169 kg/MWh (2025) to 115 (2026), driven by batteries and solar (EIA counts battery discharge as zero-emission generation). Models trained on older years over-predict, and raw quantile GBMs are known to under-cover.

## Decision
`production_model() = LgbmQuantile(half_life_days=180, conformal_days=42)`:
1. Sample weights halve every 180 days of age.
2. Hold out the last 42 days of issues as a calibration set. The proper training set is embargoed so that only targets published before the calibration window are used.
3. On the calibration set, compute `shift` = median(y − p50) and `widen` = the 0.8·(1 + 1/n) quantile of the conformity scores max(p10 − y, y − p90) after the shift.
4. At prediction time, apply the shift to all quantiles and widen P10/P90 symmetrically.

## Alternatives (all run through the same 12-month backtest, monthly refits)

| Variant | CISO MAE | CISO coverage | CISO bias | ERCO MAE | ERCO coverage | ERCO bias | PJM MAE | PJM coverage | PJM bias |
|---|---|---|---|---|---|---|---|---|---|
| B: recency weights only | 27.2 | 52.8% | +10.4 | 31.6 | 69.5% | +4.7 | 14.9 | 62.4% | +1.3 |
| **C: recency + CQR (chosen)** | **26.3** | **78.6%** | +3.6 | 31.9 | **79.4%** | +0.3 | **15.5** | **79.6%** | +0.3 |
| D: C, then refit on all data | 27.0 | 77.1% | +2.6 | 31.7 | 77.9% | −0.5 | 15.4 | 79.2% | +0.4 |
| seasonal naive | 30.1 | 77.0% | +0.1 | 55.5 | 82.8% | +0.4 | 22.5 | 77.7% | +0.3 |
| plain LightGBM (first run, CISO only) | 26.9 | 55.7% | +10.3 | — | — | — | — | — | — |

- Recency weighting alone does not fix coverage: 53–70% against an 80% target. In PJM it has the lowest MAE, but its intervals are badly overconfident.
- C and D are within ±0.3 MAE of each other in ERCO and PJM. C was chosen because it has the best CISO MAE, is within 0.6 of the best MAE elsewhere while being calibrated (~79–80% coverage everywhere), and its calibration is statistically valid (the offsets are computed for the same model they're applied to).
- D refits on the newest 6 weeks too, which should help under drift, but then the calibration offsets belong to a different model, and it came out slightly worse in CISO.

## Consequences
- Intervals become honest (≈ 79% against an 80% target), so the scheduler's savings *range* means something.
- The final model doesn't see the most recent 6 weeks of targets. That's partly offset by the shift and widening, which come from exactly that window.
- **Cold start:** with only 3–4 months of history the calibrated model loses to seasonal-naive (CI fixture experiment: MAE 37.3 vs 32.7). The eval gate therefore uses a 24-month fixture, and a new region needs about 12 months of history before the model should be trusted. Until then, fall back to the profile baseline (v2).
- Future option: adaptive conformal inference (online α updates) for faster drift response.
