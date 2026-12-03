import { useState } from "react";
import { useApi } from "../../api/hooks";
import type { Agent, Page } from "../../api/metrics";
import type { EventView, RunView } from "../../api/types";
import {
  dash,
  fmtTime,
  modelOf,
  RUN_STATUS_LABELS,
  runPillClass,
} from "../../components/common";
import { StackedBars } from "../../components/charts";
import { Icon } from "../../components/icons";
import { monitorApi, MONITOR_POLL_MS } from "./api";
import {
  aggregateAgentStates,
  aggregateByClient,
  aggregateByModel,
  aggregateEventTypes,
  filterEventsByCutoff,
  filterRunsByCutoff,
  hourlyEventCounts,
  PALETTE,
  PERIODS,
  pct,
  summarizeRuns,
  type Period,
} from "./model";

export default function MonitorPage() {
  const [period, setPeriod] = useState<Period>("7d");
  const runs = useApi<Page<RunView>>(monitorApi.runs(), MONITOR_POLL_MS);
  const agents = useApi<Page<Agent>>(monitorApi.agents(), MONITOR_POLL_MS);
  const events = useApi<Page<EventView>>(monitorApi.events(), MONITOR_POLL_MS);

  const denied = [runs, agents, events].some((r) => r.status === 401 || r.status === 403);
  if (denied) {
    return (
      <div className="page-head">
        <h1>실행 <em>분석</em></h1>
        <p className="notice" role="status">
          실행 분석을 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요.
        </p>
      </div>
    );
  }

  // 클라이언트 측 기간 필터 — /runs·/events 엔드포인트에 from/to가 없어
  // 최근 수집 페이지(각 최대 200건) 안에서만 집계한다.
  const cutoff = Date.now() - PERIODS[period].hours * 3600_000;
  const runItems = filterRunsByCutoff(runs.data?.items ?? [], cutoff);
  const eventItems = filterEventsByCutoff(events.data?.items ?? [], cutoff);

  const {
    totalRuns, statusCounts, terminalCount, failedCount, cancelledCount,
    activeCount, failureRate, orderedStatuses, recentFailed,
  } = summarizeRuns(runItems);

  const modelRows = aggregateByModel(runItems);
  const clientRows = aggregateByClient(runItems);

  const { rows: typeRows, total: typeTotal } = aggregateEventTypes(eventItems);

  // 시간대 히스토그램은 선택 기간과 무관하게 "최근 24시간" 고정 —
  // 기간 필터 전 원본 events.items 전체를 버킷팅한다.
  const { counts: hourCounts, labels: hourLabels } = hourlyEventCounts(events.data?.items ?? []);

  const agentStateRows = aggregateAgentStates(agents.data?.items ?? []);

  const refreshFailed =
    (runs.error && runs.data) || (agents.error && agents.data) || (events.error && events.data);

  const bootLoading = runs.loading && !runs.data;
  const bootError = runs.error && !runs.data;

  return (
    <>
      <div className="page-head">
        <h1>실행 <em>분석</em></h1>
        <p>
          실행·이벤트 데이터를 상태·모델·클라이언트·시간대별로 집계합니다. 30초마다 자동 갱신됩니다.
          토큰 사용량은 <a href="#usage">토큰 사용량</a> 페이지에서 확인하세요.
        </p>
      </div>

      <div className="usage-controls">
        <div className="work-controls" role="tablist" aria-label="집계 기간">
          {(Object.keys(PERIODS) as Period[]).map((key) => (
            <button
              key={key}
              className={period === key ? "selected" : ""}
              onClick={() => setPeriod(key)}
              aria-pressed={period === key}
            >
              {PERIODS[key].label}
            </button>
          ))}
        </div>
        <small className="usage-since">
          최근 수집된 최대 200건 기준 · {PERIODS[period].label} 필터 적용 · 클라이언트 측 집계
        </small>
      </div>

      {bootLoading ? (
        <p className="empty" role="status">불러오는 중입니다.</p>
      ) : bootError ? (
        <p className="empty" role="status">실행 분석 데이터를 불러오지 못했습니다.</p>
      ) : (
        <>
          {refreshFailed && (
            <p className="notice" role="status">일부 데이터의 최신 갱신에 실패했습니다. 마지막으로 불러온 내용이 표시됩니다.</p>
          )}

          <section className="kpi-grid" aria-label="실행 분석 핵심 지표">
            <KpiCard icon="play" tone="blue" label={`총 실행 (${PERIODS[period].label})`} value={String(totalRuns)} />
            <KpiCard icon="ring" tone="green" label="활성 실행" value={String(activeCount)} />
            <KpiCard
              icon="bell"
              tone="purple"
              label="실패·취소"
              value={`${failedCount + cancelledCount} (${pct(failedCount + cancelledCount, terminalCount)})`}
            />
            <KpiCard
              icon="shield"
              tone="green"
              label="실패율 (종료 기준)"
              value={failureRate != null ? `${(failureRate * 100).toFixed(1)}%` : "–"}
            />
            <KpiCard icon="message" tone="blue" label={`이벤트 (${PERIODS[period].label})`} value={String(eventItems.length)} />
            <KpiCard icon="user" tone="purple" label="클라이언트" value={String(clientRows.length)} />
          </section>

          <section className="panel">
            <header className="panel-head">
              <h2>상태 분포 <small>– {PERIODS[period].label} 내 실행 {totalRuns}건</small></h2>
            </header>
            <div className="panel-body">
              {totalRuns === 0 ? (
                <p className="empty">선택한 기간에 집계할 실행 기록이 없습니다.</p>
              ) : (
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>상태</th>
                      <th className="num">건수</th>
                      <th className="num">비중</th>
                      <th style={{ width: "30%" }} />
                    </tr>
                  </thead>
                  <tbody>
                    {orderedStatuses.map((s) => {
                      const count = statusCounts.get(s) ?? 0;
                      return (
                        <tr key={s}>
                          <td>
                            <span className={`pill ${runPillClass(s)}`}>
                              {RUN_STATUS_LABELS[s] ?? s}
                            </span>
                          </td>
                          <td className="num">{count}</td>
                          <td className="num">{pct(count, totalRuns)}</td>
                          <td>
                            <span className="usage-share-track" style={{ width: "100%" }}>
                              <i style={{ width: `${totalRuns ? (count / totalRuns) * 100 : 0}%`, background: "#099fff" }} />
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </section>

          <div className="usage-grid">
            <section className="panel">
              <header className="panel-head">
                <h2>실패·주의 현황 <small>– 최근 실패·취소 {recentFailed.length}건</small></h2>
              </header>
              <div className="panel-body">
                <div className="usage-pace" style={{ marginBottom: 10 }}>
                  <div><span>실패</span><strong>{failedCount}</strong></div>
                  <div><span>취소됨</span><strong>{cancelledCount}</strong></div>
                  <div><span>종료 실행</span><strong>{terminalCount}</strong></div>
                  <div><span>실패율</span><strong>{failureRate != null ? `${(failureRate * 100).toFixed(1)}%` : "–"}</strong></div>
                </div>
                {recentFailed.length === 0 ? (
                  <p className="empty">선택한 기간에 실패·취소된 실행이 없습니다.</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>상태</th>
                        <th>작업</th>
                        <th>클라이언트</th>
                        <th>모델</th>
                        <th>마지막 관측</th>
                      </tr>
                    </thead>
                    <tbody>
                      {recentFailed.map((r) => (
                        <tr key={r.id}>
                          <td>
                            <span className={`pill ${runPillClass(r.status)}`}>
                              {RUN_STATUS_LABELS[r.status] ?? r.status}
                            </span>
                          </td>
                          <td title={r.external_run_id ?? r.id}>
                            {dash(r.external_run_id) !== "–" ? r.external_run_id : r.id}
                          </td>
                          <td>{dash(r.client_name)}</td>
                          <td title={modelOf(r, "미확인")}>{modelOf(r, "미확인")}</td>
                          <td style={{ whiteSpace: "nowrap" }}>{fmtTime(r.last_observed_at || r.updated_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </section>

            <section className="panel">
              <header className="panel-head">
                <h2>모델별 실행 <small>– {modelRows.length}개 모델</small></h2>
              </header>
              <div className="panel-body">
                {modelRows.length === 0 ? (
                  <p className="empty">선택한 기간에 집계할 실행이 없습니다.</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>모델</th>
                        <th className="num">실행</th>
                        <th className="num">성공률</th>
                        <th className="num">실패</th>
                        <th>마지막 관측</th>
                      </tr>
                    </thead>
                    <tbody>
                      {modelRows.map(([model, agg]) => (
                        <tr key={model}>
                          <td>{model}</td>
                          <td className="num">{agg.total}</td>
                          <td className="num">
                            {agg.terminal > 0 ? `${((agg.completed / agg.terminal) * 100).toFixed(1)}%` : "–"}
                          </td>
                          <td className="num">{agg.failed}</td>
                          <td style={{ whiteSpace: "nowrap" }}>{fmtTime(agg.lastSeen)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </section>
          </div>

          <div className="usage-grid">
            <section className="panel">
              <header className="panel-head">
                <h2>클라이언트별 활동 <small>– {clientRows.length}개 클라이언트</small></h2>
              </header>
              <div className="panel-body">
                {clientRows.length === 0 ? (
                  <p className="empty">선택한 기간에 집계할 실행이 없습니다.</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>클라이언트</th>
                        <th className="num">실행</th>
                        <th className="num">활성</th>
                        <th className="num">실패</th>
                        <th className="num">비중</th>
                      </tr>
                    </thead>
                    <tbody>
                      {clientRows.map(([client, agg]) => (
                        <tr key={client}>
                          <td>{client}</td>
                          <td className="num">{agg.total}</td>
                          <td className="num">{agg.active}</td>
                          <td className="num">{agg.failed}</td>
                          <td className="num">
                            <span className="usage-share">
                              <span className="usage-share-track">
                                <i style={{ width: `${totalRuns ? (agg.total / totalRuns) * 100 : 0}%` }} />
                              </span>
                              {pct(agg.total, totalRuns)}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </section>

            <section className="panel">
              <header className="panel-head">
                <h2>에이전트 연결 상태 <small>– {agents.data ? `${agents.data.items.length}개 등록` : "–"}</small></h2>
              </header>
              <div className="panel-body">
                {agents.loading && !agents.data ? (
                  <p className="empty" role="status">불러오는 중입니다.</p>
                ) : agents.error && !agents.data ? (
                  <p className="empty" role="status">에이전트 목록을 불러오지 못했습니다.</p>
                ) : agentStateRows.length === 0 ? (
                  <p className="empty">등록된 에이전트가 없습니다.</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>연결 상태</th>
                        <th className="num">에이전트 수</th>
                      </tr>
                    </thead>
                    <tbody>
                      {agentStateRows.map(([state, count]) => (
                        <tr key={state}>
                          <td>{state}</td>
                          <td className="num">{count}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </section>
          </div>

          <div className="usage-grid">
            <section className="panel">
              <header className="panel-head">
                <h2>이벤트 유형 <small>– 상위 {typeRows.length}개 · {PERIODS[period].label}</small></h2>
              </header>
              <div className="panel-body">
                {typeRows.length === 0 ? (
                  <p className="empty">선택한 기간에 집계할 이벤트가 없습니다.</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>유형</th>
                        <th className="num">건수</th>
                        <th className="num">비중</th>
                      </tr>
                    </thead>
                    <tbody>
                      {typeRows.map(([type, count], i) => (
                        <tr key={type}>
                          <td>
                            <span className="usage-provider">
                              <i className="usage-swatch" style={{ background: PALETTE[i % PALETTE.length] }} />
                              {type}
                            </span>
                          </td>
                          <td className="num">{count}</td>
                          <td className="num">
                            <span className="usage-share">
                              <span className="usage-share-track">
                                <i style={{ width: `${typeTotal ? (count / typeTotal) * 100 : 0}%`, background: PALETTE[i % PALETTE.length] }} />
                              </span>
                              {pct(count, typeTotal)}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </section>

            <section className="panel">
              <header className="panel-head">
                <h2>이벤트 흐름 <small>– 최근 24시간 · 시간당 건수</small></h2>
              </header>
              <div className="panel-body">
                {hourCounts.every((c) => c === 0) ? (
                  <p className="empty">최근 24시간에 수집된 이벤트가 없습니다.</p>
                ) : (
                  <StackedBars
                    labels={hourLabels}
                    series={[{ id: "events", name: "이벤트", color: "#099fff", values: hourCounts }]}
                  />
                )}
              </div>
            </section>
          </div>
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
  icon: "play" | "ring" | "bell" | "shield" | "message" | "user";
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
