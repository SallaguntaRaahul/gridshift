# ADR-003: No LLM in v1
**Status:** Proposed · 2026-12-03

## Context
My recent portfolio is LLM-heavy. This problem is numeric forecasting plus an optimization over a time window.

## Decision
No LLM in the request path or the pipeline.

## Alternatives
- An LLM "explain this forecast" endpoint: decorative, adds cost and latency, and could hallucinate numbers.
- LLM-based time-series foundation models (e.g. TimeGPT or Chronos-style): considered. A zero-shot foundation model *could* be a v2 challenger evaluated in the same backtest harness, but not a v1 dependency.

## Consequences
- Deterministic and $0 per request.
- It shows the judgement to pick the right tool. A v2 challenger slot in the backtest harness keeps the door open on evidence, not hype.
