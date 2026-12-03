import { useState } from "react";
import { useApi, useCursorStack } from "../api/hooks";
import type { Page, RunView } from "../api/types";
import {
  dash,
  FieldTable,
  fmtTime,
  modelOf,
  RUN_STATUS_LABELS,
  runPillClass,
} from "./common";
import { Pager } from "./Pager";

interface SessionView {
  id: string;
  agent_id: string | null;
  external_session_id: string | null;
  project_id: string | null;
  client_name: string | null;
  display_name: string | null;
  machine_id: string | null;
  status: string;
  run_count: number | null;
  started_at: string | null;
  ended_at: string | null;
  created_at: string;
  updated_at: string;
}

const SESSION_STATUSES = [
  { value: "", label: "전체" },
  { value: "active", label: "활성" },
  { value: "ended", label: "종료" },
] as const;

const SESSION_STATUS_LABELS: Record<string, string> = {
  active: "활성", ended: "종료",
};

const LIMIT = 50;
const POLL_MS = 15000;

/** 세션 상태 → pill 톤. 'ended'는 run 상태에 없는 세션 전용 값이라
 *  runPillClass에 위임하되 여기서만 end로 매핑한다. */
function sessionPillClass(status: string): string {
  return status === "ended" ? "end" : runPillClass(status);
}

function sessionLabel(session: SessionView): string {
  return session.external_session_id || session.id;
}

function agentLabel(session: SessionView): string {
  return session.display_name || session.client_name || "–";
}

export default function SessionsPage() {
  const [status, setStatus] = useState("");
  const [clientDraft, setClientDraft] = useState("");
  const [clientName, setClientName] = useState("");
  const { cursor, canPrev, push, pop, reset } = useCursorStack();
  const [selected, setSelected] = useState<SessionView | null>(null);

  const query = new URLSearchParams({ limit: String(LIMIT) });
  if (status) query.set("status", status);
  if (clientName) query.set("client_name", clientName);
  if (cursor) query.set("cursor", cursor);
  const list = useApi<Page<SessionView>>(`/api/v1/sessions?${query.toString()}`, POLL_MS);

  // runs의 session_id 필터는 외부/내부 id 모두 허용 — 외부 id 우선.
  const sessionKey = selected ? selected.external_session_id || selected.id : "";
  const runsQuery = new URLSearchParams({ limit: String(LIMIT) });
  if (sessionKey) runsQuery.set("session_id", sessionKey);
  const runs = useApi<Page<RunView>>(
    selected ? `/api/v1/runs?${runsQuery.toString()}` : null,
    POLL_MS,
  );

  const denied = list.status === 401 || list.status === 403 || runs.status === 401 || runs.status === 403;
  if (denied) {
    return (
      <div className="page-head">
        <h1>세션 <em>뷰</em></h1>
        <p className="notice" role="status">
          세션 목록을 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요.
        </p>
      </div>
    );
  }

  const items = list.data?.items ?? [];
  const next = list.data?.next_cursor ?? null;
  const runItems = runs.data?.items ?? [];
  // 선택 시점의 스냅샷은 오래될 수 있다 — 최신 목록의 행으로 갱신하되
  // 목록에서 사라진 경우(다른 페이지/필터)는 마지막 스냅샷을 유지한다.
  const current = items.find((s) => s.id === selected?.id) ?? selected;

  return (
    <>
      <div className="page-head">
        <h1>세션 <em>뷰</em></h1>
        <p>에이전트 세션과 세션별 실행 기록을 조회합니다. 15초마다 자동 갱신됩니다.</p>
      </div>

      <section className="panel">
        <header className="panel-head">
          <h2>세션 목록 <small>– 최근 활동 순</small></h2>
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
              {SESSION_STATUSES.map((opt) => (
                <option key={opt.value} value={opt.value}>{opt.label}</option>
              ))}
            </select>
          </label>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              setClientName(clientDraft.trim());
              reset();
            }}
          >
            <label>
              클라이언트{" "}
              <input
                type="search"
                value={clientDraft}
                onChange={(event) => setClientDraft(event.target.value)}
                placeholder="client_name"
                aria-label="클라이언트 필터"
              />
            </label>
            <button type="submit">적용</button>
          </form>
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
            <p className="empty" role="status">세션 목록을 불러오지 못했습니다.</p>
          ) : items.length === 0 ? (
            <p className="empty">
              {status || clientName
                ? "조건에 맞는 세션이 없습니다."
                : "표시할 세션이 없습니다."}
            </p>
          ) : (
            <table className="usage-table">
              <thead>
                <tr>
                  <th>세션</th>
                  <th>에이전트</th>
                  <th>프로젝트</th>
                  <th>상태</th>
                  <th className="num">실행 수</th>
                  <th>시작</th>
                  <th>마지막 활동</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr
                    key={item.id}
                    onClick={() => setSelected(item)}
                    style={{ cursor: "pointer" }}
                    aria-selected={selected?.id === item.id}
                  >
                    <td title={item.id}>{sessionLabel(item)}</td>
                    <td title={item.client_name ?? ""}>{agentLabel(item)}</td>
                    <td>{dash(item.project_id)}</td>
                    <td>
                      <span className={`pill ${sessionPillClass(item.status)}`}>
                        {SESSION_STATUS_LABELS[item.status] ?? item.status}
                      </span>
                    </td>
                    <td className="num">{dash(item.run_count)}</td>
                    <td>{fmtTime(item.started_at)}</td>
                    <td>{fmtTime(item.updated_at)}</td>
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

      {current && (
        <section className="panel">
          <header className="panel-head">
            <h2>
              세션 상세 <small>– {sessionLabel(current)}</small>
            </h2>
            <button className="panel-link" onClick={() => setSelected(null)}>닫기</button>
          </header>
          <div className="panel-body">
            <h3 style={{ fontSize: 14, margin: "8px 0 4px" }}>세션 정보</h3>
            <FieldTable rows={[
              ["내부 ID", current.id],
              ["외부 세션 ID", dash(current.external_session_id)],
              ["에이전트", agentLabel(current)],
              ["클라이언트", dash(current.client_name)],
              ["머신", dash(current.machine_id)],
              ["프로젝트", dash(current.project_id)],
              ["상태", SESSION_STATUS_LABELS[current.status] ?? current.status],
              ["실행 수", dash(current.run_count)],
              ["시작", fmtTime(current.started_at)],
              ["종료", fmtTime(current.ended_at)],
              ["생성", fmtTime(current.created_at)],
              ["수정", fmtTime(current.updated_at)],
            ]} />

            <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>
              실행 기록 <small>– 최대 {LIMIT}건</small>
            </h3>
            {runs.loading && !runs.data ? (
              <p className="empty" role="status">실행 기록을 불러오는 중입니다.</p>
            ) : runs.error && !runs.data ? (
              <p className="empty" role="status">실행 기록을 불러오지 못했습니다.</p>
            ) : runItems.length === 0 ? (
              <p className="empty">이 세션의 실행 기록이 없습니다.</p>
            ) : (
              <table className="usage-table">
                <thead>
                  <tr>
                    <th>상태</th>
                    <th>작업 ID</th>
                    <th>모델</th>
                    <th>마지막 관측</th>
                  </tr>
                </thead>
                <tbody>
                  {runItems.map((run) => (
                    <tr key={run.id}>
                      <td>
                        <span className={`pill ${runPillClass(run.status)}`}>
                          {RUN_STATUS_LABELS[run.status] ?? run.status}
                        </span>
                      </td>
                      <td title={run.external_run_id ?? run.id}>
                        {run.external_run_id || run.id}
                      </td>
                      <td title={modelOf(run)}>{modelOf(run)}</td>
                      <td>{fmtTime(run.last_observed_at || run.updated_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {runs.error && runs.data && (
              <p className="notice" role="status">실행 기록 갱신에 실패했습니다. 마지막으로 불러온 내용이 표시됩니다.</p>
            )}
          </div>
        </section>
      )}
    </>
  );
}
