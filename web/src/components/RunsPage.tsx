import { useEffect, useState } from "react";
import { useApi, useCursorStack } from "../api/hooks";
import type { EventView, Page, RunView } from "../api/types";
import {
  dash,
  FieldTable,
  fmtTime,
  fmtTokens,
  modelOf,
  RUN_STATUSES,
  RUN_STATUS_LABELS,
  runPillClass,
} from "./common";
import { Pager } from "./Pager";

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

const LIMIT = 50;
const POLL_MS = 15000;

function fmtCost(cost: string | null | undefined, currency: string | null | undefined): string {
  if (cost == null || cost === "") return "–";
  const cur = currency || "";
  return cur ? `${cur} ${cost}` : cost;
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

export default function RunsPage() {
  const [status, setStatus] = useState("");
  const { cursor, canPrev, push, pop, reset } = useCursorStack();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [goneNotice, setGoneNotice] = useState(false);

  const query = new URLSearchParams({ limit: String(LIMIT) });
  if (status) query.set("status", status);
  if (cursor) query.set("cursor", cursor);
  const list = useApi<Page<RunView>>(`/api/v1/runs?${query.toString()}`, POLL_MS);

  const detail = useApi<RunDetail>(
    selectedId ? `/api/v1/runs/${encodeURIComponent(selectedId)}` : null,
    POLL_MS,
  );

  // 삭제된 run을 계속 폴링하지 않도록 404면 선택을 해제하고 안내를 한 번 표시.
  useEffect(() => {
    if (detail.status === 404 && selectedId) {
      setSelectedId(null);
      setGoneNotice(true);
    }
  }, [detail.status, selectedId]);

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
                reset();
              }}
              aria-label="상태 필터"
            >
              <option value="">전체</option>
              {RUN_STATUSES.map((key) => (
                <option key={key} value={key}>{RUN_STATUS_LABELS[key]}</option>
              ))}
            </select>
          </label>
          {(canPrev || next) && (
            <Pager
              canPrev={canPrev}
              canNext={Boolean(next)}
              loading={list.loading}
              onPrev={pop}
              onNext={() => push(next)}
            />
          )}
        </div>
        <div className="panel-body">
          {list.loading && !list.data ? (
            <p className="empty" role="status">불러오는 중입니다.</p>
          ) : list.error && !list.data ? (
            <p className="empty" role="status">실행 목록을 불러오지 못했습니다.</p>
          ) : items.length === 0 ? (
            <p className="empty">
              {status ? `"${RUN_STATUS_LABELS[status] ?? status}" 상태의 실행 기록이 없습니다.` : "표시할 실행 기록이 없습니다."}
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
                    onClick={() => { setSelectedId(item.id); setGoneNotice(false); }}
                    style={{ cursor: "pointer" }}
                    aria-selected={selectedId === item.id}
                  >
                    <td>
                      <span className={`pill ${runPillClass(item.status)}`}>
                        {RUN_STATUS_LABELS[item.status] ?? item.status}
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
          {goneNotice && (
            <p className="notice" role="status">선택한 실행이 삭제되었거나 존재하지 않습니다.</p>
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
                  ["상태", RUN_STATUS_LABELS[run.status] ?? run.status],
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
