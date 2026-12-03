# ADR-004: Postgres only — no Kafka, Redis, or TimescaleDB
**Status:** Proposed · 2026-12-03

## Context
Data volume is under 2 GB even at 64 BAs. Writes are a once-daily batch, and reads hit one small immutable forecast per BA.

## Decision
A single PostgreSQL 16 instance with composite `(ba, ts)` keys and a partial unique index for the current forecast run. Caching is in-process with a TTL. The worker runs a daily batch schedule; there is no message broker.

## Alternatives
- **Kafka**: no streaming source (EIA is batch, published daily) and no fan-out consumers. It would be padding.
- **Redis**: the cached object is about 5 KB and changes daily, and an in-process cache is enough per replica.
- **TimescaleDB**: hypertables and compression pay off at billions of rows, not 1M.

## Consequences
- Two fewer containers, simpler ops, and a $0 footprint.
- Revisit if sub-hourly data, real-time sources or multi-replica rate limiting arrive (see the scaling notes in INTERVIEW_PREP).
