import { t } from "../i18n";
import { Donut, LineChart } from "./charts";
import { useApi } from "../api/hooks";
import { usageApi, type UsageSummary } from "../features/usage/api";
import { hudApi, type HudTokensResponse } from "../features/usage/hud/api";
import { PROVIDER_COLORS } from "../features/usage/model";

const time = ["00:00", "", "", "03:00", "", "", "06:00", "", "", "09:00", "", "", "12:00", "", "", "15:00", "", "", "18:00", "", "", "21:00", ""];
const requests = [1540, 2000, 1720, 1530, 2080, 2690, 2160, 2810, 2390, 2860, 2310, 2110, 2970, 3150, 3780, 3270, 3120, 3540, 4240, 3880, 2670, 3590, 3360];
const tokens = [570, 1000, 755, 625, 990, 1300, 950, 750, 1200, 1770, 1360, 1020, 1540, 2200, 1590, 1230, 1000, 1390, 1990, 1650, 1090, 1540, 1220];
const models = [
  { name: "Claude", pct: 41.2, color: "#ff434c", count: "5,296" },
  { name: "GPT", pct: 28.6, color: "#ffc548", count: "3,677" },
  { name: "Qwen", pct: 18.4, color: "#00e5a2", count: "2,363" },
  { name: "Gemini", pct: 7.1, color: "#8b45ee", count: "913" },
  { nameKey: "common.other", pct: 4.7, color: "#c8bde5", count: "598" },
] as const;
const costs = [5, 8, 10.8, 10.2, 12.2, 14.8, 18.42];

const USAGE_POLL = 60000;

function EmptyMetric() {
  return <p className="empty metric-empty">{t("mp.empty")}</p>;
}

const dayLabel = (iso: string) => iso.slice(5); // YYYY-MM-DD → MM-DD

/** usage summary의 daily 버킷은 total_tokens를 내려주지 않는다 —
 *  서버 _group_out과 동일하게 수집된 토큰 필드만 합산(null은 0이 아니라 미수집). */
function dayTotalTokens(d: { input_tokens?: number | null; output_tokens?: number | null; cached_tokens?: number | null; total_tokens?: number | null }): number | null {
  if (d.total_tokens != null) return d.total_tokens;
  const parts = [d.input_tokens, d.output_tokens, d.cached_tokens];
  return parts.some((v) => v != null) ? parts.reduce<number>((a, v) => a + (v ?? 0), 0) : null;
}

export function ThroughputPanel({ demo }: { demo: boolean }) {
  const { data } = useApi<UsageSummary>(demo ? null : usageApi.summary(7), USAGE_POLL);
  const daily = data?.daily ?? [];
  const hasData = daily.some((d) => (d.records ?? 0) > 0 || dayTotalTokens(d) != null);
  const tokenM = daily.map((d) => {
    const total = dayTotalTokens(d);
    return total == null ? null : total / 1_000_000;
  });
  const max = Math.max(1, ...daily.map((d) => d.records), ...tokenM.map((v) => v ?? 0));
  return <section className="panel metric-panel">
    <header className="panel-head"><h2>{t("mp.throughput")}</h2>
      <div className="chart-legend">
        <span><i style={{ background: "#007bff" }} />{demo ? t("mp.legendReq") : t("mp.legendReqDay")}</span>
        <span><i style={{ background: "#00dcf6" }} />{demo ? t("mp.legendTok") : t("mp.legendTokDay")}</span>
      </div>
    </header>
    {demo ? <LineChart labels={time} max={5000} height={136} formatY={(value) => value ? `${value / 1000}K` : "0"}
      series={[{ name: "RPS", color: "#007dff", values: requests }, { name: "TPS", color: "#00d9ed", values: tokens }]} />
      : hasData ? <LineChart labels={daily.map((d) => dayLabel(d.date))} max={max} height={136}
        formatY={(value) => Math.round(value).toLocaleString()}
        series={[
          { name: t("mp.legendReqDay"), color: "#007dff", values: daily.map((d) => d.records) },
          { name: t("mp.legendTokDay"), color: "#00d9ed", values: tokenM },
        ]} /> : <EmptyMetric />}
  </section>;
}

const MODEL_TOP = 5;

export function ModelPanel({ demo }: { demo: boolean }) {
  const { data } = useApi<UsageSummary>(demo ? null : usageApi.summary(30), USAGE_POLL);
  // 서버 share는 토큰 비중 — 패널 라벨 "(요청수)"에 맞춰 records 기준 비중을 직접 계산한다.
  const byModel = [...(data?.by_model ?? [])].sort((a, b) => b.records - a.records);
  const totalRecords = byModel.reduce((acc, m) => acc + m.records, 0);
  const hasData = totalRecords > 0;
  const top = byModel.slice(0, MODEL_TOP);
  const restRecords = byModel.slice(MODEL_TOP).reduce((acc, m) => acc + m.records, 0);
  const shareOf = (records: number) => (totalRecords > 0 ? (records / totalRecords) * 100 : 0);
  const segments = [
    ...top.map((m, i) => ({ name: m.key, pct: shareOf(m.records), color: PROVIDER_COLORS[i % PROVIDER_COLORS.length] })),
    ...(restRecords > 0 ? [{ name: t("common.other"), pct: shareOf(restRecords), color: PROVIDER_COLORS[MODEL_TOP % PROVIDER_COLORS.length] }] : []),
  ];
  const legend = [
    ...top.map((m, i) => ({ key: m.key, name: m.key, pct: shareOf(m.records), color: PROVIDER_COLORS[i % PROVIDER_COLORS.length], count: m.records })),
    ...(restRecords > 0 ? [{ key: "__other__", name: t("common.other"), pct: shareOf(restRecords), color: PROVIDER_COLORS[MODEL_TOP % PROVIDER_COLORS.length], count: restRecords }] : []),
  ];
  return <section className="panel metric-panel">
    <header className="panel-head"><h2>{t("mp.modelShare")} <small>{t("mp.modelShareSub")}</small></h2></header>
    {demo ? <div className="model-body"><Donut segments={models.map((m) => ({ ...m, name: "nameKey" in m ? t(m.nameKey) : m.name }))} size={124} thickness={19} centerTop="12,847" centerBottom={t("mp.totalRequests")} />
      <ul>{models.map((model) => <li key={"nameKey" in model ? model.nameKey : model.name}><i style={{ background: model.color }} /><span>{"nameKey" in model ? t(model.nameKey) : model.name} ({model.pct}%)</span><span>{model.count}</span></li>)}</ul>
    </div>
      : hasData ? <div className="model-body"><Donut segments={segments} size={124} thickness={19}
        centerTop={totalRecords.toLocaleString()} centerBottom={t("mp.totalRequests")} />
        <ul>{legend.map((m) => <li key={m.key}><i style={{ background: m.color }} /><span>{m.name} ({m.pct.toFixed(1)}%)</span><span>{m.count.toLocaleString()}</span></li>)}</ul>
      </div> : <EmptyMetric />}
  </section>;
}

export function CostPanel({ demo }: { demo: boolean }) {
  const { data } = useApi<HudTokensResponse>(demo ? null : hudApi.tokens(14), USAGE_POLL * 2);
  const byDay = new Map<string, number>();
  let pricedDays = 0;
  for (const d of data?.daily ?? []) {
    if (d.cost_usd == null) continue;
    const v = Number(d.cost_usd);
    if (!Number.isFinite(v)) continue;
    byDay.set(d.day, (byDay.get(d.day) ?? 0) + v);
    pricedDays += 1;
  }
  const days = [...byDay.keys()].sort();
  const values = days.map((d) => byDay.get(d) ?? 0);
  const hasData = pricedDays > 0;
  const max = Math.max(0.01, ...values) * 1.15;
  return <section className="panel metric-panel">
    <header className="panel-head"><h2>{t("mp.costTrend")} <small>(USD)</small></h2></header>
    {demo ? <svg className="chart-svg cost-chart" viewBox="0 0 430 132" role="img" aria-label={t("mp.costAria")}>
      <defs><linearGradient id="cost-bars" x2="0%" y2="100%"><stop stopColor="#a34fea" /><stop offset="1" stopColor="#502e90" /></linearGradient></defs>
      {[0, 5, 10, 15, 20, 25].map((n) => <g key={n}><line className="chart-grid" x1="42" x2="414" y1={110 - n * 3.7} y2={110 - n * 3.7} />
        <text x="31" y={114 - n * 3.7} textAnchor="end">{n}</text></g>)}
      <path className="chart-axis" d="M42 17V110H414" />
      {costs.map((cost, i) => <g key={i}><rect x={56 + i * 51} y={110 - cost * 3.7} width="31" height={cost * 3.7} fill="url(#cost-bars)" stroke="#a454ed" />
        <text x={71 + i * 51} y="128" textAnchor="middle">11/{22 + i}</text></g>)}
      <rect x="348" y="9" width="61" height="21" rx="5" fill="#782fc5" stroke="#cf86ff" />
      <text x="378" y="24" textAnchor="middle">$18.42</text>
    </svg>
      : hasData ? <LineChart labels={days.map(dayLabel)} max={max} height={136}
        formatY={(value) => `$${value >= 100 ? Math.round(value) : value.toFixed(value >= 10 ? 1 : 2)}`}
        series={[{ name: "USD", color: "#a34fea", values }]}
      /> : <EmptyMetric />}
  </section>;
}
