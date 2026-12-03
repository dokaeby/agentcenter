import { useApi } from "../../api/hooks";
import { useState } from "react";
import { fmtTokens } from "../../components/common";
import { LineChart, Donut, StackedBars } from "../../components/charts";
import { Icon } from "../../components/icons";
import { usageApi, USAGE_POLL_MS, type UsageSummary } from "./api";
import {
  dailyChart,
  donutSegments,
  fmtCost,
  providerColorMap,
  stackSeries,
  tokenTotal,
} from "./model";

const DAY_OPTIONS = [7, 30, 90] as const;

export default function UsagePage() {
  const [days, setDays] = useState<number>(30);
  const { data, loading, error, status } = useApi<UsageSummary>(
    usageApi.summary(days),
    USAGE_POLL_MS,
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
  const { labels, inputSeries, outputSeries, maxTokens } = dailyChart(daily);
  const totalTokens = totals ? tokenTotal(totals) : 0;
  const donutSegs = totals ? donutSegments(totals) : [];

  const byProvider = data?.by_provider ?? [];
  const byModel = data?.by_model ?? [];
  const providerDaily = data?.providers_daily ?? [];
  const trend = data?.trend;
  const provColor = providerColorMap(byProvider);
  const { labels: stackLabels, series: stackSeriesList } = stackSeries(byProvider, providerDaily);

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

          {trend && trend.observed_days > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h2>사용 페이스 <small>– 일평균 기준 · 최근 {trend.last_days}일 vs 이전 {trend.prev_days}일</small></h2>
              </header>
              <div className="panel-body">
                <div className="usage-pace">
                  <div><span>일평균</span><strong>{trend.daily_avg != null ? fmtTokens(Math.round(trend.daily_avg)) : "–"}</strong></div>
                  <div>
                    <span>전주 대비</span>
                    <strong>
                      {trend.delta_pct != null
                        ? `${trend.delta_pct > 0 ? "+" : ""}${trend.delta_pct}%`
                        : "–"}
                    </strong>
                  </div>
                  <div><span>월 환산 전망</span><strong>{trend.month_projection != null ? fmtTokens(trend.month_projection) : "–"}</strong></div>
                  <div><span>관측일</span><strong>{trend.observed_days}일</strong></div>
                </div>
              </div>
            </section>
          )}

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
                  segments={donutSegs}
                  centerTop={totalTokens ? fmtTokens(totalTokens) : "–"}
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

          {byProvider.length > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h2>AI별 사용량 <small>– {byProvider.length}개 서비스</small></h2>
              </header>
              <div className="panel-body">
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>AI 서비스</th>
                      <th>총 토큰</th>
                      <th>입력</th>
                      <th>출력</th>
                      <th>캐시</th>
                      <th>비용</th>
                      <th className="num">비중</th>
                    </tr>
                  </thead>
                  <tbody>
                    {byProvider.map((p) => (
                      <tr key={p.key}>
                        <td>
                          <span className="usage-provider">
                            <i className="usage-swatch" style={{ background: provColor.get(p.key) }} />
                            {p.label}
                            {p.family && p.family !== p.key ? <small>{p.family}</small> : null}
                          </span>
                        </td>
                        <td>{fmtTokens(p.total_tokens ?? null)}</td>
                        <td>{fmtTokens(p.input_tokens)}</td>
                        <td>{fmtTokens(p.output_tokens)}</td>
                        <td>{fmtTokens(p.cached_tokens)}</td>
                        <td>{fmtCost(p.cost_by_currency)}</td>
                        <td className="num">
                          {p.share != null ? (
                            <span className="usage-share">
                              <span className="usage-share-track">
                                <i style={{ width: `${Math.min(100, p.share * 100)}%` }} />
                              </span>
                              {(p.share * 100).toFixed(1)}%
                            </span>
                          ) : "–"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {byModel.length > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h2>모델별 사용량 <small>– {byModel.length}개 모델</small></h2>
              </header>
              <div className="panel-body">
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>모델</th>
                      <th>총 토큰</th>
                      <th>입력</th>
                      <th>출력</th>
                      <th>캐시</th>
                      <th>비용</th>
                      <th className="num">비중</th>
                    </tr>
                  </thead>
                  <tbody>
                    {byModel.map((m) => (
                      <tr key={m.key}>
                        <td>{m.key ? m.key : "미확인"}</td>
                        <td>{fmtTokens(m.total_tokens ?? null)}</td>
                        <td>{fmtTokens(m.input_tokens)}</td>
                        <td>{fmtTokens(m.output_tokens)}</td>
                        <td>{fmtTokens(m.cached_tokens)}</td>
                        <td>{fmtCost(m.cost_by_currency)}</td>
                        <td className="num">
                          {m.share != null ? `${(m.share * 100).toFixed(1)}%` : "–"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {stackSeriesList.length > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h2>AI별 일별 사용량 <small>– 측정된 토큰 기준 · 상위 {Math.min(5, byProvider.length)}개 + 기타 스택</small></h2>
              </header>
              <div className="panel-body">
                <StackedBars
                  labels={stackLabels}
                  series={stackSeriesList}
                  formatY={fmtTokens}
                />
                <ul className="usage-legend usage-stack-legend">
                  {stackSeriesList.map((s) => (
                    <li key={s.id}>
                      <i className="usage-swatch" style={{ background: s.color }} />
                      {s.name}
                    </li>
                  ))}
                </ul>
              </div>
            </section>
          )}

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
