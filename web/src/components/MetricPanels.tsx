import { MOCK_THROUGHPUT, MOCK_MODEL_SHARE, MOCK_COST, type ThroughputSeries } from "../api/mock";
import { LineChart } from "./charts";
import { ArrowRightIcon } from "./icons";

/** LLM 요청 & 토큰 처리량 — RPS/TPS 라인 차트 + 모델별 사용 비중 바.
 *  API 미구현 지표 → 목업 값 (mock.ts). */
export function ThroughputPanel() {
  const t: ThroughputSeries = MOCK_THROUGHPUT;
  return (
    <section className="panel">
      <header className="panel-head">
        <h2 className="panel-title">LLM 요청 &amp; 토큰 처리량</h2>
        <span className="spacer" />
        <a className="panel-link" href="/app/">
          상세 보기 <ArrowRightIcon size={11} />
        </a>
      </header>
      <div className="panel-body">
        <div className="chart-legend" style={{ marginBottom: 6 }}>
          <span>
            <i className="key" style={{ background: "#00e5ff" }} />
            RPS (요청/초)
          </span>
          <span>
            <i className="key" style={{ background: "#9a5cff" }} />
            TPS (토큰/초 · ×20 스케일)
          </span>
        </div>
        <LineChart
          labels={t.labels}
          max={t.max}
          height={74}
          series={[
            { name: "RPS", color: "#00e5ff", values: t.rps },
            { name: "TPS", color: "#9a5cff", values: t.tps.map((v) => v * 20) }, // 스케일 통일용 시각화
          ]}
        />
        <div className="share-block">
          <div className="share-bar" role="img" aria-label="모델별 사용 비중">
            {MOCK_MODEL_SHARE.map((m) => (
              <i key={m.name} style={{ width: `${m.pct}%`, background: m.color }} title={`${m.name} ${m.pct}%`} />
            ))}
          </div>
          <div className="share-legend share-legend-inline">
            {MOCK_MODEL_SHARE.map((m) => (
              <span className="share-legend-row" key={m.name}>
                <i className="dot" style={{ background: m.color }} />
                {m.name}
                <span className="pct num">{m.pct.toFixed(1)}%</span>
              </span>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}

/** 비용 추이 (USD) — 라인+영역 차트, 현재 $18.42. API 미구현 → 목업 값. */
export function CostPanel() {
  const c = MOCK_COST;
  return (
    <section className="panel">
      <header className="panel-head">
        <h2 className="panel-title">비용 추이 (USD)</h2>
        <span className="spacer" />
        <div className="cost-head">
          <span className="cost-value num">{c.current}</span>
          <span className="cost-change">▲ +12.4%</span>
        </div>
      </header>
      <div className="panel-body">
        <LineChart
          labels={c.labels}
          max={20}
          height={80}
          areaIndex={0}
          areaGradientId="costAreaGrad"
          formatY={(v) => `$${v.toFixed(0)}`}
          series={[{ name: "cost", color: "#00e5ff", values: c.values }]}
        />
      </div>
    </section>
  );
}
