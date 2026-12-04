import { t } from "../i18n";
import { Donut, LineChart } from "./charts";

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

function EmptyMetric() {
  return <p className="empty metric-empty">{t("mp.empty")}</p>;
}

export function ThroughputPanel({ demo }: { demo: boolean }) {
  return <section className="panel metric-panel">
    <header className="panel-head"><h2>{t("mp.throughput")}</h2>
      <div className="chart-legend"><span><i style={{ background: "#007bff" }} />{t("mp.legendReq")}</span><span><i style={{ background: "#00dcf6" }} />{t("mp.legendTok")}</span></div>
    </header>
    {demo ? <LineChart labels={time} max={5000} height={136} formatY={(value) => value ? `${value / 1000}K` : "0"}
      series={[{ name: "RPS", color: "#007dff", values: requests }, { name: "TPS", color: "#00d9ed", values: tokens }]} /> : <EmptyMetric />}
  </section>;
}

export function ModelPanel({ demo }: { demo: boolean }) {
  return <section className="panel metric-panel">
    <header className="panel-head"><h2>{t("mp.modelShare")} <small>{t("mp.modelShareSub")}</small></h2></header>
    {demo ? <div className="model-body"><Donut segments={models.map((m) => ({ ...m, name: "nameKey" in m ? t(m.nameKey) : m.name }))} size={124} thickness={19} centerTop="12,847" centerBottom={t("mp.totalRequests")} />
      <ul>{models.map((model) => <li key={"nameKey" in model ? model.nameKey : model.name}><i style={{ background: model.color }} /><span>{"nameKey" in model ? t(model.nameKey) : model.name} ({model.pct}%)</span><span>{model.count}</span></li>)}</ul>
    </div> : <EmptyMetric />}
  </section>;
}

export function CostPanel({ demo }: { demo: boolean }) {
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
    </svg> : <EmptyMetric />}
  </section>;
}
