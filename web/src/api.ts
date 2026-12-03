// Typed client for the GridShift API. In dev, Vite proxies /api -> :8000; in Docker, nginx does.
const BASE = import.meta.env.VITE_API_BASE ?? "/api";

export interface Region { code: string; name: string; timezone: string }
export interface ForecastPoint { valid_at: string; p10: number; p50: number; p90: number }
export interface Forecast {
  ba: string; issued_at: string; data_through: string; model_version: string; stale: boolean;
  points: ForecastPoint[];
}
export interface Actuals { ba: string; points: { valid_at: string; intensity: number }[] }
export interface Window { start: string; end: string; avg_p10: number; avg_p50: number; avg_p90: number }
export interface Schedule {
  ba: string; best: Window; run_now: Window; risk: string; stale: boolean; model_version: string;
  savings_pct: { expected: number; low: number; high: number }; candidates_considered: number;
}
export interface BacktestRow {
  kind: "forecast" | "scheduler"; model: string; period_start: string; period_end: string;
  metrics: Record<string, unknown>;
}

export class ApiError extends Error {}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail ?? detail; } catch { /* non-JSON error */ }
    throw new ApiError(`${r.status}: ${detail}`);
  }
  return r.json() as Promise<T>;
}

export const api = {
  regions: () => req<Region[]>("/v1/regions"),
  forecast: (ba: string) => req<Forecast>(`/v1/forecast/${ba}?include_past=true`),
  actuals: (ba: string, hours = 72) => req<Actuals>(`/v1/actuals/${ba}?hours=${hours}`),
  backtest: (ba: string) => req<{ ba: string; results: BacktestRow[] }>(`/v1/backtest/${ba}`),
  schedule: (body: { ba: string; duration_hours: number; deadline: string; earliest_start?: string; risk: string }) =>
    req<Schedule>("/v1/schedule", { method: "POST", body: JSON.stringify(body) }),
};
