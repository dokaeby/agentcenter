import { useState } from "react";
import { useApi } from "../api/hooks";

interface RunView {
  id: string;
  session_id: string | null;
  session_external_id: string | null;
  external_run_id: string | null;
  snapshot_id: string | null;
  project_id: string | null;
  agent_id: string | null;
  machine_id: string | null;
  client_name: string | null;
  requested_model: string | null;
  response_model: string | null;
  model_evidence: string | null;
  status: string;
  last_source_epoch: string | null;
  last_source_sequence: number | null;
  last_observed_at: string | null;
  version: number | null;
  created_at: string;
  updated_at: string;
}

interface EventView {
  id: string;
  event_id: string | null;
  connector_id: string | null;
  type: string;
  occurred_at: string | null;
  received_at: string | null;
  receive_cursor: number;
  session_id: string | null;
  run_id: string | null;
  resolved_session_id: string | null;
  resolved_run_id: string | null;
  source_epoch: string | null;
  source_sequence: number | null;
  payload: Record<string, unknown>;
  created_at: string;
}

interface UsageRow {
  id: string;
  run_id: string;
  event_id: string;
  input_tokens: number | null;
  output_tokens: number | null;
  cached_tokens: number | null;
  estimated_cost: string | null;
  currency: string;
  pricing_version: string;
  evidence: string;
  created_at: string;
}

interface RunConfiguration {
  snapshot_id?: string | null;
  configuration_hash?: string | null;
  machine_id?: string | null;
  observed_at?: string | null;
}

interface RunDetail {
  run: RunView;
  session: Record<string, unknown> | null;
  agent: Record<string, unknown> | null;
  configuration: RunConfiguration;
  usage: UsageRow[];
  history: EventView[];
}

interface RunsPage {
  items: RunView[];
  next_cursor: string | null;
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

const LIMIT = 50;
const POLL_MS = 15000;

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

function fmtTokens(n: number | null | undefined): string {
  if (n == null) return "–";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

function fmtCost(cost: string | null | undefined, currency: string | null | undefined): string {
  if (cost == null || cost === "") return "–";
  const cur = currency || "";
  return cur ? `${cur} ${cost}` : cost;
}

/** 상태 → 기존 pill 톤. terminal은 end(보라), 실패만 planning으로 구분한다. */
function pillClass(status: string): string {
  if (status === "running") return "running";
  if (status === "waiting_input" || status === "waiting_approval") return "waiting";
  if (status === "completed" || status === "cancelled") return "end";
  if (status === "failed") return "planning";
  return "start"; // queued / idle / unknown
}

function modelOf(run: RunView): string {
  return run.response_model || run.requested_model || "–";
}

function payloadSummary(payload: Record<string, unknown>): string {
  try {
    const text = JSON.stringify(payload);
    return text.length > 140 ? `${text.slice(0, 140)}…` : text;
  } catch {
    return "–";
  }
}

/** session/agent 원시 행에서 문자열/숫자 필드만 안전하게 꺼낸다. */
function pickRaw(row: Record<string, unknown> | null, key: string): string | null {
  const value = row?.[key];
  if (typeof value === "string") return value === "" ? null : value;
  if (typeof value === "number") return String(value);
  return null;
}

function pick(row: Record<string, unknown> | null, key: string): string {
  return dash(pickRaw(row, key));
}

function pickTime(row: Record<string, unknown> | null, key: string): string {
  return fmtTime(pickRaw(row, key));
}

function FieldTable({ rows }: { rows: [string, string][] }) {
  return (
    <table className="usage-table">
      <tbody>
        {rows.map(([label, value]) => (
          <tr key={label}>
            <th style={{ width: "34%" }}>{label}</th>
            <td style={{ overflowWrap: "anywhere" }}>{value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function RunsPage() {
  const [status, setStatus] = useState("");
  const [cursors, setCursors] = useState<string[]>([""]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const cursor = cursors.at(-1) ?? "";

  const query = new URLSearchParams({ limit: String(LIMIT) });
  if (status) query.set("status", status);
  if (cursor) query.set("cursor", cursor);
  const list = useApi<RunsPage>(`/api/v1/runs?${query.toString()}`, POLL_MS);

  const detail = useApi<RunDetail>(
    selectedId ? `/api/v1/runs/${encodeURIComponent(selectedId)}` : null,
    POLL_MS,
  );

  const denied = list.status === 401 || list.status === 403 || detail.status === 401 || detail.status === 403;
  if (denied) {
    return (
      <div className="page-head">
        <h1>실행 <em>탐색기</em></h1>
        <p className="notice" role="status">
          실행 기록을 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요.
        </p>
      </div>
    );
  }

  const items = list.data?.items ?? [];
  const next = list.data?.next_cursor ?? null;
  const run = detail.data?.run ?? null;
  const history = [...(detail.data?.history ?? [])].sort(
    (a, b) => a.receive_cursor - b.receive_cursor,
  );

  return (
    <>
      <div className="page-head">
        <h1>실행 <em>탐색기</em></h1>
        <p>에이전트 실행(Run) 이력, 사용량, 이벤트를 조회합니다. 15초마다 자동 갱신됩니다.</p>
      </div>

      <section className="panel">
        <header className="panel-head">
          <h2>실행 목록 <small>– 상태 필터 적용</small></h2>
        </header>
        <div className="work-controls">
          <label>
            상태{" "}
            <select
              value={status}
              onChange={(event) => {
                setStatus(event.target.value);
                setCursors([""]);
              }}
              aria-label="상태 필터"
            >
              <option value="">전체</option>
              {RUN_STATUSES.map((key) => (
                <option key={key} value={key}>{STATUS_LABELS[key]}</option>
              ))}
            </select>
          </label>
          {(cursors.length > 1 || next) && (
            <>
              <button
                disabled={cursors.length < 2 || list.loading}
                onClick={() => setCursors(cursors.slice(0, -1))}
              >
                이전
              </button>
              <button
                disabled={!next || list.loading}
                onClick={() => { if (next) setCursors([...cursors, next]); }}
              >
                다음
              </button>
            </>
          )}
        </div>
        <div className="panel-body">
          {list.loading && !list.data ? (
            <p className="empty" role="status">불러오는 중입니다.</p>
          ) : list.error && !list.data ? (
            <p className="empty" role="status">실행 목록을 불러오지 못했습니다.</p>
          ) : items.length === 0 ? (
            <p className="empty">
              {status ? `"${STATUS_LABELS[status] ?? status}" 상태의 실행 기록이 없습니다.` : "표시할 실행 기록이 없습니다."}
            </p>
          ) : (
            <table className="usage-table">
              <thead>
                <tr>
                  <th>상태</th>
                  <th>작업 ID</th>
                  <th>클라이언트</th>
                  <th>모델</th>
                  <th>세션</th>
                  <th>마지막 관측</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr
                    key={item.id}
                    onClick={() => setSelectedId(item.id)}
                    style={{ cursor: "pointer" }}
                    aria-selected={selectedId === item.id}
                  >
                    <td>
                      <span className={`pill ${pillClass(item.status)}`}>
                        {STATUS_LABELS[item.status] ?? item.status}
                      </span>
                    </td>
                    <td title={item.external_run_id ?? item.id}>
                      {dash(item.external_run_id) !== "–" ? item.external_run_id : item.id}
                    </td>
                    <td>{dash(item.client_name)}</td>
                    <td title={modelOf(item)}>{modelOf(item)}</td>
                    <td title={item.session_external_id ?? ""}>{dash(item.session_external_id)}</td>
                    <td>{fmtTime(item.last_observed_at || item.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {list.error && list.data && (
            <p className="notice" role="status">최신 갱신에 실패했습니다. 마지막으로 불러온 목록이 표시됩니다.</p>
          )}
        </div>
      </section>

      {selectedId && (
        <section className="panel">
          <header className="panel-head">
            <h2>
              실행 상세 <small>– {run ? (run.external_run_id || run.id) : selectedId}</small>
            </h2>
            <button className="panel-link" onClick={() => setSelectedId(null)}>닫기</button>
          </header>
          <div className="panel-body">
            {detail.loading && !detail.data ? (
              <p className="empty" role="status">상세 정보를 불러오는 중입니다.</p>
            ) : detail.error && !detail.data ? (
              <p className="empty" role="status">실행 상세를 불러오지 못했습니다.</p>
            ) : run ? (
              <>
                <h3 style={{ fontSize: 14, margin: "8px 0 4px" }}>실행 정보</h3>
                <FieldTable rows={[
                  ["내부 ID", run.id],
                  ["외부 실행 ID", dash(run.external_run_id)],
                  ["상태", STATUS_LABELS[run.status] ?? run.status],
                  ["모델", modelOf(run)],
                  ["모델 근거", dash(run.model_evidence)],
                  ["프로젝트", dash(run.project_id)],
                  ["머신", dash(run.machine_id)],
                  ["스냅샷", dash(run.snapshot_id)],
                  ["버전", dash(run.version)],
                  ["마지막 소스", run.last_source_epoch || run.last_source_sequence != null
                    ? `${dash(run.last_source_epoch)}#${dash(run.last_source_sequence)}`
                    : "–"],
                  ["생성", fmtTime(run.created_at)],
                  ["수정", fmtTime(run.updated_at)],
                  ["마지막 관측", fmtTime(run.last_observed_at)],
                ]} />

                <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>세션 / 에이전트</h3>
                <FieldTable rows={[
                  ["세션 ID", dash(run.session_id)],
                  ["외부 세션 ID", dash(run.session_external_id)],
                  ["세션 프로젝트", pick(detail.data!.session, "project_id")],
                  ["세션 시작", pickTime(detail.data!.session, "started_at")],
                  ["세션 종료", pickTime(detail.data!.session, "ended_at")],
                  ["에이전트", pick(detail.data!.agent, "display_name") !== "–" ? pick(detail.data!.agent, "display_name") : pick(detail.data!.agent, "client_name")],
                  ["클라이언트", pick(detail.data!.agent, "client_name")],
                  ["제공자", pick(detail.data!.agent, "provider_family")],
                  ["모델 라벨", pick(detail.data!.agent, "model_label")],
                  ["등록 방식", pick(detail.data!.agent, "registration_mode")],
                  ["마지막 확인", pickTime(detail.data!.agent, "last_confirmed_at")],
                ]} />

                <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>실행 구성 스냅샷</h3>
                <FieldTable rows={[
                  ["스냅샷 ID", dash(detail.data!.configuration.snapshot_id)],
                  ["구성 해시", dash(detail.data!.configuration.configuration_hash)],
                  ["머신", dash(detail.data!.configuration.machine_id)],
                  ["관측 시각", fmtTime(detail.data!.configuration.observed_at)],
                ]} />

                <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>
                  사용량 <small>– {detail.data!.usage.length}건</small>
                </h3>
                {detail.data!.usage.length === 0 ? (
                  <p className="empty">기록된 사용량이 없습니다.</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>시각 (UTC)</th>
                        <th className="num">입력</th>
                        <th className="num">출력</th>
                        <th className="num">캐시</th>
                        <th>비용</th>
                        <th>근거</th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.data!.usage.map((u) => (
                        <tr key={u.id}>
                          <td>{fmtTime(u.created_at)}</td>
                          <td className="num">{fmtTokens(u.input_tokens)}</td>
                          <td className="num">{fmtTokens(u.output_tokens)}</td>
                          <td className="num">{fmtTokens(u.cached_tokens)}</td>
                          <td>{fmtCost(u.estimated_cost, u.currency)}</td>
                          <td>{dash(u.evidence)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}

                <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>
                  이벤트 이력 <small>– 시간순 {history.length}건</small>
                </h3>
                {history.length === 0 ? (
                  <p className="empty">기록된 이벤트가 없습니다.</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>시각 (UTC)</th>
                        <th>유형</th>
                        <th>페이로드</th>
                      </tr>
                    </thead>
                    <tbody>
                      {history.map((event) => (
                        <tr key={event.id}>
                          <td style={{ whiteSpace: "nowrap" }}>{fmtTime(event.occurred_at || event.received_at)}</td>
                          <td>{dash(event.type)}</td>
                          <td title={payloadSummary(event.payload)} style={{ overflowWrap: "anywhere" }}>
                            {payloadSummary(event.payload)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                {detail.error && (
                  <p className="notice" role="status">상세 갱신에 실패했습니다. 마지막으로 불러온 내용이 표시됩니다.</p>
                )}
              </>
            ) : null}
          </div>
        </section>
      )}
    </>
  );
}
