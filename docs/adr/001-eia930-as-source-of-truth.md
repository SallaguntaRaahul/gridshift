# ADR-001: EIA-930 BA workbooks as source of truth; average (not marginal) carbon intensity
**Status:** Accepted (revised during M1, 2026-12-03)

## Context
We need an hourly CO₂ signal for US grids that is free, public and reproducible. EIA-930 publishes hourly net generation by energy source and estimated CO₂ for 64 balancing authorities (CO₂ estimates from 2018-07-01). Commercial marginal-emissions signals (WattTime MOER) are paid beyond a single free region.

## Decision
Use the **per-BA EIA-930 workbook** (`/electricity/gridmonitor/knownissues/xls/{BA}.xlsx`) for both history and daily refresh. Compute **average** intensity as CO₂ generated ÷ positive generation, in kg/MWh.

## What changed during the build (and why)
The design draft planned to use the six-month bulk CSVs for history and **API v2** (free key) for daily updates. Probing the real sources on 2026-12-03 showed:
- the six-month CSVs carry the generation mix but **no CO₂ columns**;
- the per-BA workbook carries EIA's own hourly CO₂ (`CO2 Emissions Generated`, metric tons), the per-fuel factors, and EIA's published intensity, and it is **refreshed daily** (it had `Last-Modified: 2026-12-02 17:12 GMT` with CO₂ through the end of local 12-01);
- the API needs a key and we could not confirm a BA-level hourly CO₂ route.

So the workbook is the only source that is keyless, daily and includes CO₂. Our derived intensity matches EIA's published intensity column to < 0.001 kg/MWh (unit test `test_intensity_matches_eia_published_value`).

## Alternatives
- **API v2 + reconstructing CO₂ from fuel mix × EIA per-BA factors**: a smaller daily download, but it needs a key and duplicates EIA's estimate. This is the path to take if we scale to all 64 BAs.
- **WattTime MOER**: the right signal for load shifting, but the forecast is paid and the free tier covers one region.
- **Electricity Maps**: global coverage, but free access is limited to academics and Home Assistant users.

## Consequences
- No API key is needed. Reproducible by anyone.
- About 75–115 MB is downloaded per BA per refresh (each workbook holds the full history since 2015). We use `If-Modified-Since` to skip unchanged files. Fine for 5 BAs, wasteful at 64, where the API becomes the right choice.
- The publication lag is real and was measured: CO₂ for local day D is available around 17:00 UTC on D+1, so every forecast is effectively 18–66 h past the last observation.
- Average intensity is not the marginal impact of extra load, and the README and interview prep say so. v2: add WattTime MOER for CAISO_NORTH as a comparison.
- EIA counts battery discharge as zero-emission positive generation, which is part of why CISO intensity fell from 169 (2025) to 115 kg/MWh (2026). We inherit EIA's accounting.
