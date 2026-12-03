import { useEffect, useMemo, useState } from "react";
import {
  Area, CartesianGrid, ComposedChart, Legend, Line, ReferenceArea, ReferenceLine,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { api, type Actuals, type BacktestRow, type Forecast, type Region, type Schedule } from "./api";

type Row = { t: number; actual?: number; p50?: number; band?: [number, number] };

const fmt = (iso: string | number, tz: string, withDay = true) =>
  new Intl.DateTimeFormat("en-US", {
    timeZone: tz, hour: "numeric", minute: "2-digit",
    ...(withDay ? { weekday: "short", month: "short", day: "numeric" } : {}),
  }).format(new Date(iso));

function useRegionData(ba: string | null) {
  const [forecast, setForecast] = useState<Forecast | null>(null);
  const [actuals, setActuals] = useState<Actuals | null>(null);
  const [backtest, setBacktest] = useState<BacktestRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!ba) return;
    let cancelled = false;
    setError(null); setForecast(null); setActuals(null); setBacktest([]);
    Promise.allSettled([api.forecast(ba), api.actuals(ba, 96), api.backtest(ba)]).then(([f, a, b]) => {
      if (cancelled) return;
      if (f.status === "fulfilled") setForecast(f.value); else setError(String(f.reason.message ?? f.reason));
      if (a.status === "fulfilled") setActuals(a.value);
      if (b.status === "fulfilled") setBacktest(b.value.results);
    });
    return () => { cancelled = true; };
  }, [ba]);
  return { forecast, actuals, backtest, error };
}

export default function App() {
  const [regions, setRegions] = useState<Region[]>([]);
  const [ba, setBa] = useState<string | null>(null);
  const [duration, setDuration] = useState(3);
  const [deadlineH, setDeadlineH] = useState(24);
  const [risk, setRisk] = useState<"p50" | "p90">("p50");
  const [plan, setPlan] = useState<Schedule | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const { forecast, actuals, backtest, error } = useRegionData(ba);

  useEffect(() => {
    api.regions().then((r) => { setRegions(r); setBa(r[0]?.code ?? null); }).catch((e) => setPlanError(String(e)));
  }, []);
  useEffect(() => { setPlan(null); setPlanError(null); }, [ba]);

  const region = regions.find((r) => r.code === ba);
  const tz = region?.timezone ?? "UTC";
  const now = Date.now();

  const maxDeadline = useMemo(() => {
    if (!forecast?.points.length) return 24;
    const last = new Date(forecast.points[forecast.points.length - 1].valid_at).getTime();
    return Math.max(1, Math.floor((last - now) / 3.6e6));
  }, [forecast, now]);

  const rows = useMemo<Row[]>(() => {
    const m = new Map<number, Row>();
    for (const a of actuals?.points ?? []) {
      const t = new Date(a.valid_at).getTime();
      m.set(t, { ...(m.get(t) ?? { t }), actual: a.intensity });
    }
    for (const p of forecast?.points ?? []) {
      const t = new Date(p.valid_at).getTime();
      m.set(t, { ...(m.get(t) ?? { t }), p50: p.p50, band: [p.p10, p.p90] });
    }
    return [...m.values()].sort((a, b) => a.t - b.t);
  }, [actuals, forecast]);

  async function runSchedule() {
    if (!ba) return;
    setPlanError(null);
    try {
      const deadline = new Date(now + Math.min(deadlineH, maxDeadline) * 3.6e6).toISOString();
      setPlan(await api.schedule({ ba, duration_hours: duration, deadline, risk }));
    } catch (e) {
      setPlan(null);
      setPlanError(e instanceof Error ? e.message : String(e));
    }
  }

  const fcMetrics = backtest.filter((b) => b.kind === "forecast");
  const schedRows = backtest
    .filter((b) => b.kind === "scheduler" && b.model === "lgbm_quantile")
    .flatMap((b) => b.metrics as unknown as Record<string, number>[]);

  return (
    <main>
      <header>
        <h1>GridShift</h1>
        <p className="sub">
          48-hour carbon-intensity forecasts for US grids, and when to run your flexible jobs. Built on public
          EIA-930 data. Average intensity, kg CO₂ per MWh generated.
        </p>
      </header>

      <nav className="pills" aria-label="Region">
        {regions.map((r) => (
          <button key={r.code} className={r.code === ba ? "active" : ""} onClick={() => setBa(r.code)}>
            <strong>{r.code}</strong> <span>{r.name}</span>
          </button>
        ))}
      </nav>

      {error && <div className="error">Forecast unavailable: {error}</div>}

      {forecast && (
        <section className="meta">
          <div><label>Forecast issued</label>{fmt(forecast.issued_at, tz)}</div>
          <div><label>Observed data through</label>{fmt(forecast.data_through, tz)}</div>
          <div><label>Model</label><code>{forecast.model_version}</code></div>
          <div>
            <label>Status</label>
            <span className={forecast.stale ? "badge warn" : "badge ok"}>{forecast.stale ? "stale" : "fresh"}</span>
          </div>
        </section>
      )}

      <section className="card">
        <h2>Observed and forecast intensity <small>({tz})</small></h2>
        <div className="chart">
          <ResponsiveContainer width="100%" height={340}>
            <ComposedChart data={rows} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
              <CartesianGrid stroke="var(--grid)" vertical={false} />
              <XAxis
                dataKey="t" type="number" scale="time" domain={["dataMin", "dataMax"]}
                tickFormatter={(t) => fmt(t, tz, false)} stroke="var(--muted)" minTickGap={40}
              />
              <YAxis stroke="var(--muted)" width={48} unit="" />
              <Tooltip
                labelFormatter={(t) => fmt(t as number, tz)}
                formatter={(v: number | number[], name: string) =>
                  Array.isArray(v) ? [`${v[0].toFixed(0)} – ${v[1].toFixed(0)}`, name] : [v.toFixed(0), name]}
                contentStyle={{ background: "var(--panel)", border: "1px solid var(--grid)" }}
              />
              <Legend />
              <Area dataKey="band" name="P10–P90" stroke="none" fill="var(--band)" isAnimationActive={false} />
              <Line dataKey="p50" name="Forecast P50" stroke="var(--accent)" strokeDasharray="5 3" dot={false}
                isAnimationActive={false} />
              <Line dataKey="actual" name="Observed" stroke="var(--fg)" dot={false} isAnimationActive={false} />
              <ReferenceLine x={now} stroke="var(--muted)" label={{ value: "now", fill: "var(--muted)", position: "top" }} />
              {plan && (
                <ReferenceArea x1={new Date(plan.best.start).getTime()} x2={new Date(plan.best.end).getTime()}
                  fill="var(--good)" fillOpacity={0.25} label={{ value: "best", fill: "var(--good)" }} />
              )}
            </ComposedChart>
          </ResponsiveContainer>
        </div>
        <p className="note">
          The gap between observed and forecast is real: EIA publishes CO₂ about a day late, so the model
          forecasts 18–66 h past its last observation.
        </p>
      </section>

      <section className="card">
        <h2>When should my job run?</h2>
        <div className="form">
          <label>Duration
            <select value={duration} onChange={(e) => setDuration(Number(e.target.value))}>
              {[1, 2, 3, 4, 6, 8, 12].map((d) => <option key={d} value={d}>{d} h</option>)}
            </select>
          </label>
          <label>Must finish within
            <select value={deadlineH} onChange={(e) => setDeadlineH(Number(e.target.value))}>
              {[6, 12, 18, 24, 36].filter((h) => h <= maxDeadline || h === 6).map((h) =>
                <option key={h} value={h}>{h} h</option>)}
            </select>
          </label>
          <label>Risk
            <select value={risk} onChange={(e) => setRisk(e.target.value as "p50" | "p90")}>
              <option value="p50">Expected (P50)</option>
              <option value="p90">Cautious (P90)</option>
            </select>
          </label>
          <button className="primary" onClick={runSchedule} disabled={!forecast}>Find best start</button>
        </div>
        {planError && <div className="error">{planError}</div>}
        {plan && (
          <div className="result">
            <div>
              <label>Start at</label>
              <strong>{fmt(plan.best.start, tz)}</strong>
              <span className="muted"> · your time {new Date(plan.best.start).toLocaleString()}</span>
            </div>
            <div>
              <label>Expected CO₂ cut vs running now</label>
              <strong>{plan.savings_pct.expected.toFixed(0)}%</strong>
              <span className="muted"> (range {plan.savings_pct.low.toFixed(0)}% to {plan.savings_pct.high.toFixed(0)}%)</span>
            </div>
            <div>
              <label>Avg intensity, best vs now (P50)</label>
              {plan.best.avg_p50.toFixed(0)} vs {plan.run_now.avg_p50.toFixed(0)} kg/MWh
            </div>
          </div>
        )}
      </section>

      <section className="card">
        <h2>How good is it? Backtest on data the model never saw</h2>
        {fcMetrics.length === 0 ? <p className="muted">No backtest stored yet. Run <code>gridshift backtest</code>.</p> : (
          <table>
            <thead><tr><th>Forecast</th><th>MAE</th><th>MAPE</th><th>P10–P90 coverage</th><th>Period</th></tr></thead>
            <tbody>
              {fcMetrics.map((b) => {
                const a = (b.metrics as Record<string, Record<string, number>>).all;
                return (
                  <tr key={b.model} className={b.model === "lgbm_quantile" ? "hl" : ""}>
                    <td>{b.model}</td><td>{a.mae.toFixed(1)}</td><td>{a.mape_pct.toFixed(1)}%</td>
                    <td>{(a.coverage_p10_p90 * 100).toFixed(0)}%</td><td>{b.period_start} → {b.period_end}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        {schedRows.length > 0 && (
          <table>
            <thead><tr><th>Job length</th><th>CO₂ cut vs run-now</th><th>vs fixed 2 am</th><th>Oracle captured</th></tr></thead>
            <tbody>
              {schedRows.map((r) => (
                <tr key={r.duration_h}>
                  <td>{r.duration_h} h</td><td>{r.reduction_vs_now_pct.toFixed(1)}%</td>
                  <td>{r.reduction_vs_2am_pct.toFixed(1)}%</td><td>{r.oracle_capture_pct.toFixed(0)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <footer>
        Data: U.S. EIA Form EIA-930 (hourly), Open-Meteo weather forecasts. Average, not marginal, emissions.
      </footer>
    </main>
  );
}
