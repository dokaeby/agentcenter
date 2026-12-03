import { useApi } from "../api/hooks";
import { useState } from "react";
import { LineChart, Donut } from "./charts";
import { Icon } from "./icons";

interface UsageDay {
  date: string;
  records: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cached_tokens: number | null;
  cost_by_currency: Record<string, string>;
}

interface UsageSummary {
  days: number;
  since: string;
  totals: {
    records: number;
    input_tokens: number | null;
    output_tokens: number | null;
    cached_tokens: number | null;
    cost_by_currency: Record<string, string>;
  };
  daily: UsageDay[];
}

const DAY_OPTIONS = [7, 30, 90] as const;

function fmtTokens(n: number | null): string {
  if (n == null) return "–";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

function fmtCost(costs: Record<string, string>): string {
  const entries = Object.entries(costs);
  if (!entries.length) return "–";
  return entries
    .map(([cur, v]) => {
      const n = Number(v);
      // 유한·표현 가능 범위 밖 값은 원문 유지 — Number 변환 시
      // 정밀도 손실/지수 표기로 원래 Decimal 값이 왜곡된다.
      const amount =
        Number.isFinite(n) && Math.abs(n) < 1e15 ? n.toFixed(4) : v;
      // 통화 미수집("")은 USD로 간주하지 않고 기호 없이 표시한다.
      return cur ? `${cur} ${amount}` : amount;
    })
    .join(" / ");
}

function dayLabel(iso: string): string {
  return iso.slice(5); // MM-DD
}

export default function UsagePage() {
  const [days, setDays] = useState<number>(30);
  const { data, loading, error, status } = useApi<UsageSummary>(
    `/api/v1/usage/summary?days=${days}`,
    60000,
  );

  if (status === 401 || status === 403) {
    return (
      <div className="page-head">
        <h1>토큰 사용량</h1>
        <p className="notice" role="status">
          사용량 데이터를 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요.
        </p>
      </div>
    );
  }

  const totals = data?.totals;
  const daily = data?.daily ?? [];
  const labels = daily.map((d) => dayLabel(d.date));
  const inputSeries = daily.map((d) => d.input_tokens);
  const outputSeries = daily.map((d) => d.output_tokens);
  const maxTokens = Math.max(
    1,
    ...inputSeries.map((v) => v ?? 0),
    ...outputSeries.map((v) => v ?? 0),
  );
  const tokenTotal =
    (totals?.input_tokens ?? 0) + (totals?.output_tokens ?? 0) + (totals?.cached_tokens ?? 0);
  const donutSegments = [
    { name: "input", pct: tokenTotal ? ((totals!.input_tokens ?? 0) / tokenTotal) * 100 : 0, color: "#099fff" },
    { name: "output", pct: tokenTotal ? ((totals!.output_tokens ?? 0) / tokenTotal) * 100 : 0, color: "#ce7ff3" },
    { name: "cached", pct: tokenTotal ? ((totals!.cached_tokens ?? 0) / tokenTotal) * 100 : 0, color: "#00dd9c" },
  ].filter((s) => s.pct > 0);

  return (
    <>
      <div className="page-head">
        <h1>토큰 <em>사용량</em> 대시보드</h1>
        <p>LLM 호출의 입력·출력·캐시 토큰과 추정 비용을 기간별로 집계합니다.</p>
      </div>

      <div className="usage-controls">
        <div className="work-controls" role="tablist" aria-label="집계 기간">
          {DAY_OPTIONS.map((d) => (
            <button
              key={d}
              className={days === d ? "selected" : ""}
              onClick={() => setDays(d)}
              aria-pressed={days === d}
            >
              {d}일
            </button>
          ))}
        </div>
        {data && <small className="usage-since">집계 시작 {data.since} (UTC)</small>}
      </div>

      {loading && !data ? (
        <p className="empty" role="status">불러오는 중입니다.</p>
      ) : error && !data ? (
        <p className="empty" role="status">사용량 데이터를 불러오지 못했습니다.</p>
      ) : !totals || totals.records === 0 ? (
        <section className="panel">
          <div className="panel-body">
            <p className="empty">
              {days}일간 기록된 사용량이 없습니다. 에이전트 실행 이벤트가 수집되면 여기에 표시됩니다.
            </p>
          </div>
        </section>
      ) : (
        <>
          <section className="kpi-grid" aria-label="사용량 핵심 지표">
            <KpiCard icon="message" tone="blue" label="입력 토큰" value={fmtTokens(totals.input_tokens)} />
            <KpiCard icon="spark" tone="purple" label="출력 토큰" value={fmtTokens(totals.output_tokens)} />
            <KpiCard icon="refresh" tone="green" label="캐시 토큰" value={fmtTokens(totals.cached_tokens)} />
            <KpiCard icon="dollar" tone="purple" label="추정 비용" value={fmtCost(totals.cost_by_currency)} />
            <KpiCard icon="layers" tone="cyan" label="사용량 기록" value={String(totals.records)} />
            <KpiCard
              icon="calendar"
              tone="blue"
              label="집계 기간"
              value={`${data!.days}일`}
            />
          </section>

          <div className="usage-grid">
            <section className="panel">
              <header className="panel-head">
                <h2>일별 토큰 흐름 <small>– 입력 vs 출력</small></h2>
              </header>
              <div className="panel-body">
                <LineChart
                  labels={labels}
                  max={maxTokens}
                  formatY={fmtTokens}
                  series={[
                    { name: "input", color: "#099fff", values: inputSeries },
                    { name: "output", color: "#ce7ff3", values: outputSeries },
                  ]}
                />
              </div>
            </section>
            <section className="panel">
              <header className="panel-head"><h2>토큰 구성비</h2></header>
              <div className="panel-body usage-donut-wrap">
                <Donut
                  segments={donutSegments}
                  centerTop={tokenTotal ? fmtTokens(tokenTotal) : "–"}
                  centerBottom="총 토큰"
                />
                <ul className="usage-legend">
                  <li><i className="usage-swatch" style={{ background: "#099fff" }} />입력 {fmtTokens(totals.input_tokens)}</li>
                  <li><i className="usage-swatch" style={{ background: "#ce7ff3" }} />출력 {fmtTokens(totals.output_tokens)}</li>
                  <li><i className="usage-swatch" style={{ background: "#00dd9c" }} />캐시 {fmtTokens(totals.cached_tokens)}</li>
                </ul>
              </div>
            </section>
          </div>

          <section className="panel">
            <header className="panel-head">
              <h2>일별 상세 <small>– 최근 {daily.length}일</small></h2>
            </header>
            <div className="panel-body">
              <table className="usage-table">
                <thead>
                  <tr>
                    <th>날짜 (UTC)</th>
                    <th>기록</th>
                    <th>입력</th>
                    <th>출력</th>
                    <th>캐시</th>
                    <th>비용</th>
                  </tr>
                </thead>
                <tbody>
                  {[...daily].reverse().map((d) => (
                    <tr key={d.date}>
                      <td>{d.date}</td>
                      <td>{d.records}</td>
                      <td>{fmtTokens(d.input_tokens)}</td>
                      <td>{fmtTokens(d.output_tokens)}</td>
                      <td>{fmtTokens(d.cached_tokens)}</td>
                      <td>{fmtCost(d.cost_by_currency)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </>
  );
}

function KpiCard({
  icon,
  tone,
  label,
  value,
}: {
  icon: "message" | "spark" | "refresh" | "dollar" | "layers" | "calendar";
  tone: string;
  label: string;
  value: string;
}) {
  return (
    <article className={`kpi-card ${tone}`}>
      <Icon name={icon} size={33} />
      <div>
        <div className="kpi-label">{label}</div>
        <div className="kpi-value">{value}</div>
      </div>
    </article>
  );
}
