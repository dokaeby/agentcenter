import { useState } from "react";
import { useApi } from "../api/hooks";
import { type Agent, type Page } from "../api/metrics";
import { StackedBars } from "./charts";
import { Icon } from "./icons";

interface RunView {
  id: string;
  session_id: string | null;
  session_external_id: string | null;
  external_run_id: string | null;
  project_id: string | null;
  agent_id: string | null;
  machine_id: string | null;
  client_name: string | null;
  requested_model: string | null;
  response_model: string | null;
  model_evidence: string | null;
  status: string;
  last_observed_at: string | null;
  created_at: string;
  updated_at: string;
}

interface EventView {
  id: string;
  type: string;
  occurred_at: string | null;
  received_at: string | null;
  run_id: string | null;
  resolved_run_id: string | null;
  session_id: string | null;
  payload: Record<string, unknown>;
  receive_cursor: number;
}

const RUN_STATUSES = [
  "unknown", "idle", "queued", "running", "waiting_input",
  "waiting_approval", "completed", "failed", "cancelled",
] as const;

const STATUS_LABELS: Record<string, string> = {
  unknown: "알 수 없음", idle: "유휴", queued: "대기", running: "실행 중",
  waiting_input: "입력 대기", waiting_approval: "승인 대기",
  completed: "완료", failed: "실패", cancelled: "취소됨",
};

const TERMINAL = new Set(["completed", "failed", "cancelled"]);
const ACTIVE = new Set(["running", "waiting_input", "waiting_approval"]);

const POLL_MS = 30000;
const PERIODS = {
  "24h": { hours: 24, label: "24시간" },
  "7d": { hours: 24 * 7, label: "7일" },
  "30d": { hours: 24 * 30, label: "30일" },
} as const;
type Period = keyof typeof PERIODS;

const PALETTE = ["#099fff", "#ce7ff3", "#00dd9c", "#e2a354", "#f26d7d", "#7cc4ff", "#b78cff", "#5ee0b0"];

function dash(value: string | number | null | undefined): string {
  return value == null || value === "" ? "–" : String(value);
}

function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? "–"
    : date.toLocaleString("ko-KR", { hour12: false });
}

function pct(part: number, total: number): string {
  return total > 0 ? `${((part / total) * 100).toFixed(1)}%` : "–";
}

function modelOf(run: RunView): string {
  return run.response_model || run.requested_model || "미확인";
}

function pillClass(status: string): string {
  if (status === "running") return "running";
  if (status === "waiting_input" || status === "waiting_approval") return "waiting";
  if (status === "completed" || status === "cancelled") return "end";
  if (status === "failed") return "planning";
  return "start";
}

/** ISO 문자열의 파싱 가능 시각(ms). 파싱 불가/누락은 null — 0으로 위장하지 않는다. */
function timeMs(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  return Number.isFinite(t) ? t : null;
}

interface ModelAgg {
  total: number;
  completed: number;
  terminal: number;
  failed: number;
  lastSeen: string | null;
}

interface ClientAgg {
  total: number;
  active: number;
  failed: number;
}

export default function MonitorPage() {
  const [period, setPeriod] = useState<Period>("7d");
  const runs = useApi<Page<RunView>>("/api/v1/runs?limit=200", POLL_MS);
  const agents = useApi<Page<Agent>>("/api/v1/agents?limit=200", POLL_MS);
  const events = useApi<Page<EventView>>("/api/v1/events?limit=200", POLL_MS);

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
  const runItems = (runs.data?.items ?? []).filter((r) => {
    const t = timeMs(r.last_observed_at || r.updated_at || r.created_at);
    return t != null && t >= cutoff;
  });
  const eventItems = (events.data?.items ?? []).filter((e) => {
    const t = timeMs(e.occurred_at || e.received_at);
    return t != null && t >= cutoff;
  });

  const totalRuns = runItems.length;
  const statusCounts = new Map<string, number>();
  for (const r of runItems) statusCounts.set(r.status, (statusCounts.get(r.status) ?? 0) + 1);
  const terminalCount = runItems.filter((r) => TERMINAL.has(r.status)).length;
  const failedCount = statusCounts.get("failed") ?? 0;
  const cancelledCount = statusCounts.get("cancelled") ?? 0;
  const activeCount = runItems.filter((r) => ACTIVE.has(r.status)).length;
  const failureRate = terminalCount > 0 ? failedCount / terminalCount : null;

  const orderedStatuses = [
    ...RUN_STATUSES.filter((s) => statusCounts.has(s)),
    ...[...statusCounts.keys()].filter((s) => !(RUN_STATUSES as readonly string[]).includes(s)),
  ];

  const recentFailed = runItems
    .filter((r) => r.status === "failed" || r.status === "cancelled")
    .sort((a, b) => (timeMs(b.last_observed_at || b.updated_at) ?? 0) - (timeMs(a.last_observed_at || a.updated_at) ?? 0))
    .slice(0, 5);

  const modelMap = new Map<string, ModelAgg>();
  for (const r of runItems) {
    const key = modelOf(r);
    const agg = modelMap.get(key) ?? { total: 0, completed: 0, terminal: 0, failed: 0, lastSeen: null };
    agg.total += 1;
    if (r.status === "completed") agg.completed += 1;
    if (TERMINAL.has(r.status)) agg.terminal += 1;
    if (r.status === "failed") agg.failed += 1;
    const seen = r.last_observed_at || r.updated_at;
    if (seen && (agg.lastSeen == null || (timeMs(seen) ?? 0) > (timeMs(agg.lastSeen) ?? 0))) agg.lastSeen = seen;
    modelMap.set(key, agg);
  }
  const modelRows = [...modelMap.entries()].sort((a, b) => b[1].total - a[1].total);

  const clientMap = new Map<string, ClientAgg>();
  for (const r of runItems) {
    const key = r.client_name || "미확인";
    const agg = clientMap.get(key) ?? { total: 0, active: 0, failed: 0 };
    agg.total += 1;
    if (ACTIVE.has(r.status)) agg.active += 1;
    if (r.status === "failed") agg.failed += 1;
    clientMap.set(key, agg);
  }
  const clientRows = [...clientMap.entries()].sort((a, b) => b[1].total - a[1].total);

  const typeCounts = new Map<string, number>();
  for (const e of eventItems) typeCounts.set(e.type || "(유형 없음)", (typeCounts.get(e.type || "(유형 없음)") ?? 0) + 1);
  const typeRows = [...typeCounts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8);
  const typeTotal = eventItems.length;

  // 시간대 히스토그램은 선택 기간과 무관하게 "최근 24시간" 고정 —
  // occurred_at 우선, 없으면 received_at으로 버킷팅한다.
  const HOUR_MS = 3600_000;
  const nowMs = Date.now();
  const windowStart = Math.floor(nowMs / HOUR_MS) * HOUR_MS - 23 * HOUR_MS;
  const hourCounts = new Array<number>(24).fill(0);
  for (const e of events.data?.items ?? []) {
    const t = timeMs(e.occurred_at || e.received_at);
    if (t == null || t < windowStart || t > nowMs) continue;
    hourCounts[Math.min(23, Math.floor((t - windowStart) / HOUR_MS))] += 1;
  }
  const hourLabels = hourCounts.map((_, i) => {
    const d = new Date(windowStart + i * HOUR_MS);
    return i % 3 === 0
      ? d.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", hour12: false })
      : "";
  });

  const agentStateCounts = new Map<string, number>();
  for (const a of agents.data?.items ?? []) {
    const key = a.connection_state || "미확인";
    agentStateCounts.set(key, (agentStateCounts.get(key) ?? 0) + 1);
  }
  const agentStateRows = [...agentStateCounts.entries()].sort((a, b) => b[1] - a[1]);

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
                            <span className={`pill ${pillClass(s)}`}>
                              {STATUS_LABELS[s] ?? s}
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
                            <span className={`pill ${pillClass(r.status)}`}>
                              {STATUS_LABELS[r.status] ?? r.status}
                            </span>
                          </td>
                          <td title={r.external_run_id ?? r.id}>
                            {dash(r.external_run_id) !== "–" ? r.external_run_id : r.id}
                          </td>
                          <td>{dash(r.client_name)}</td>
                          <td title={modelOf(r)}>{modelOf(r)}</td>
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
