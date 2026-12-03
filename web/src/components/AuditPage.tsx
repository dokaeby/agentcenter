import { Fragment, useMemo, useState } from "react";
import { useApi } from "../api/hooks";
import type { Page } from "../api/metrics";

interface AuditItem {
  id: string;
  organization_id: string;
  actor_type: string;
  actor_id: string;
  operation_id: string | null;
  action: string;
  decision: string;
  reason: string;
  request_id: string;
  redacted_details: Record<string, unknown> | null;
  recorded_at: string | null;
}

const LIMIT = 50;
const POLL_MS = 30000;

/** 서버측 actor_type 값 — deps.py scope.kind(session/api_key/connector)와
 *  services의 수동 기록(user/system)에서 확인한 값들. */
const ACTOR_TYPES = ["session", "api_key", "connector", "user", "system", "service"] as const;

/** action equality 필터용 datalist 제안 — src/agentcenter 라우터/서비스의
 *  ctx._audit·audit_svc.record 호출에서 확인한 action 문자열. */
const ACTION_SUGGESTIONS = [
  "approval_decided", "approval_requested", "artifact_deleted", "artifact_download",
  "asset_import_enqueued", "asset_source_created", "auth_login_oidc", "auth_logout",
  "auth_oidc_failed", "auth_signup_oidc", "command_claimed", "command_results_recorded",
  "command_write_grant_issued", "conflict_check_queued", "connector_enrolled",
  "connector_enrollment_created", "connector_revoked", "inventory_snapshot_ingested",
  "inventory_snapshot_rejected", "machine_created", "machine_updated",
  "manual_agent_registered", "manual_agent_updated", "merge_proposal_created",
  "merge_proposal_patched", "observability_events_batch", "observability_heartbeat",
  "observability_ingest_rejected", "observability_run_viewed", "operation_blocked",
  "operation_cancel_classified", "operation_cancelled", "operation_created",
  "operation_restore_blocked", "operation_retried", "operation_scan_queued",
  "operation_rollback_prepared", "org_personal_created", "project_created",
  "radar_collect_enqueued", "readme_analysis_enqueued", "scan_queued",
] as const;

/** decision equality 필터용 datalist 제안 — 승인/작업 상태 전이 값들. */
const DECISION_SUGGESTIONS = [
  "approved", "rejected", "denied", "deny", "pending", "expired", "invalidated",
  "voided", "applied", "planned", "rollback_pending",
] as const;

const ALLOW_DECISIONS = new Set(["approved", "allowed", "applied", "permit", "accepted"]);
const DENY_DECISIONS = new Set(["denied", "rejected", "deny", "invalidated", "voided"]);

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

function pillClass(decision: string): string {
  const d = decision.toLowerCase();
  if (ALLOW_DECISIONS.has(d)) return "running";
  if (DENY_DECISIONS.has(d)) return "waiting";
  return "start";
}

function detailsJson(item: AuditItem): string {
  if (item.redacted_details == null) return "";
  try {
    return JSON.stringify(item.redacted_details, null, 2);
  } catch {
    return String(item.redacted_details);
  }
}

function truncate(value: string | null | undefined, max = 24): string {
  const text = dash(value);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

export default function AuditPage() {
  const [actorType, setActorType] = useState("");
  const [action, setAction] = useState("");
  const [decision, setDecision] = useState("");
  const [search, setSearch] = useState("");
  const [cursors, setCursors] = useState<string[]>([""]);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const cursor = cursors.at(-1) ?? "";

  const query = new URLSearchParams({ limit: String(LIMIT) });
  if (actorType) query.set("actor_type", actorType);
  if (action.trim()) query.set("action", action.trim());
  if (decision.trim()) query.set("decision", decision.trim());
  if (cursor) query.set("cursor", cursor);
  // 수동 갱신용 더미 파라미터 — 백엔드는 알 수 없는 쿼리 파라미터를 무시한다.
  if (refreshTick) query.set("refresh", String(refreshTick));
  const list = useApi<Page<AuditItem>>(`/api/v1/audit-logs?${query.toString()}`, POLL_MS);

  const denied = list.status === 401 || list.status === 403;
  if (denied) {
    return (
      <div className="page-head">
        <h1>감사 <em>로그</em></h1>
        <p className="notice" role="status">
          {list.status === 403
            ? "감사 로그는 운영자(operator) 이상 권한이 필요합니다. 권한이 없습니다."
            : (
              <>
                감사 로그를 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요.
              </>
            )}
        </p>
      </div>
    );
  }

  const items = list.data?.items ?? [];
  const next = list.data?.next_cursor ?? null;

  /** 클라이언트측 필터 — 현재 페이지에 로드된 항목만 대상으로 한다.
   *  서버 equality 필터가 아니므로 "로드된 페이지 내 검색"으로 표기한다. */
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return items;
    return items.filter((item) =>
      [item.action, item.actor_id, item.request_id, item.operation_id, item.reason, item.id]
        .some((field) => (field ?? "").toLowerCase().includes(needle)),
    );
  }, [items, search]);

  const resetPage = () => setCursors([""]);

  return (
    <>
      <div className="page-head">
        <h1>감사 <em>로그</em></h1>
        <p>
          조직의 감사 로그를 최신순으로 조회합니다. 30초마다 자동 갱신되며,
          조회에는 운영자(operator) 이상 권한이 필요합니다.
        </p>
      </div>

      <section className="panel">
        <header className="panel-head">
          <h2>
            감사 로그 <small>– 서버 필터: 행위자 유형/행위/결정 · 페이지 내 검색: 나머지</small>
          </h2>
        </header>
        <div className="work-controls">
          <label>
            행위자 유형{" "}
            <select
              value={actorType}
              onChange={(event) => { setActorType(event.target.value); resetPage(); }}
              aria-label="행위자 유형 필터"
            >
              <option value="">전체</option>
              {ACTOR_TYPES.map((key) => (
                <option key={key} value={key}>{key}</option>
              ))}
            </select>
          </label>
          <label>
            행위{" "}
            <input
              list="audit-action-suggestions"
              value={action}
              onChange={(event) => { setAction(event.target.value); resetPage(); }}
              placeholder="정확히 일치 (예: operation_created)"
              aria-label="행위 필터"
              style={{ width: 220 }}
            />
          </label>
          <label>
            결정{" "}
            <input
              list="audit-decision-suggestions"
              value={decision}
              onChange={(event) => { setDecision(event.target.value); resetPage(); }}
              placeholder="정확히 일치 (예: approved)"
              aria-label="결정 필터"
              style={{ width: 140 }}
            />
          </label>
          <datalist id="audit-action-suggestions">
            {ACTION_SUGGESTIONS.map((s) => <option key={s} value={s} />)}
          </datalist>
          <datalist id="audit-decision-suggestions">
            {DECISION_SUGGESTIONS.map((s) => <option key={s} value={s} />)}
          </datalist>
          <span className="search">
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="로드된 페이지 내 검색 (행위자ID/요청ID/사유…)"
              aria-label="페이지 내 검색"
            />
          </span>
          <button
            onClick={() => setRefreshTick((tick) => tick + 1)}
            disabled={list.loading}
          >
            새로고침
          </button>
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
            <p className="empty" role="status">감사 로그를 불러오지 못했습니다.</p>
          ) : filtered.length === 0 ? (
            <p className="empty">
              {items.length === 0
                ? "조건에 맞는 감사 로그가 없습니다."
                : "검색 조건에 맞는 항목이 이 페이지에 없습니다. (서버 필터를 조정하거나 다음 페이지를 확인하세요)"}
            </p>
          ) : (
            <table className="usage-table">
              <thead>
                <tr>
                  <th>기록 시각</th>
                  <th>행위자</th>
                  <th>행위</th>
                  <th>결정</th>
                  <th>사유</th>
                  <th>요청 ID</th>
                  <th>작업 ID</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((item) => {
                  const open = expandedId === item.id;
                  const json = detailsJson(item);
                  return (
                    <Fragment key={item.id}>
                      <tr
                        onClick={() => setExpandedId(open ? null : item.id)}
                        style={{ cursor: "pointer" }}
                        aria-selected={open}
                        title={json ? "클릭하면 상세를 펼칩니다" : undefined}
                      >
                        <td style={{ whiteSpace: "nowrap" }}>{fmtTime(item.recorded_at)}</td>
                        <td title={`${item.actor_type}:${item.actor_id}`}>
                          {dash(item.actor_type)} <small>{truncate(item.actor_id, 18)}</small>
                        </td>
                        <td title={item.action}>{truncate(item.action, 32)}</td>
                        <td>
                          <span className={`pill ${pillClass(item.decision)}`}>
                            {dash(item.decision)}
                          </span>
                        </td>
                        <td title={item.reason} style={{ maxWidth: 220, overflowWrap: "anywhere" }}>
                          {truncate(item.reason, 40)}
                        </td>
                        <td title={item.request_id} style={{ fontFamily: "monospace", fontSize: 12 }}>
                          {truncate(item.request_id, 14)}
                        </td>
                        <td title={item.operation_id ?? ""} style={{ fontFamily: "monospace", fontSize: 12 }}>
                          {truncate(item.operation_id, 14)}
                        </td>
                      </tr>
                      {open && (
                        <tr>
                          <td colSpan={7} style={{ background: "#07131c", padding: "10px 14px" }}>
                            <table className="usage-table">
                              <tbody>
                                <tr><th style={{ width: "18%" }}>기록 ID</th><td>{item.id}</td></tr>
                                <tr><th>조직</th><td>{dash(item.organization_id)}</td></tr>
                                <tr><th>행위자 유형</th><td>{dash(item.actor_type)}</td></tr>
                                <tr><th>행위자 ID</th><td style={{ overflowWrap: "anywhere" }}>{dash(item.actor_id)}</td></tr>
                                <tr><th>행위</th><td>{dash(item.action)}</td></tr>
                                <tr><th>결정</th><td>{dash(item.decision)}</td></tr>
                                <tr><th>사유</th><td style={{ overflowWrap: "anywhere" }}>{dash(item.reason)}</td></tr>
                                <tr><th>요청 ID</th><td style={{ fontFamily: "monospace", fontSize: 12 }}>{dash(item.request_id)}</td></tr>
                                <tr><th>작업 ID</th><td style={{ fontFamily: "monospace", fontSize: 12 }}>{dash(item.operation_id)}</td></tr>
                                <tr><th>기록 시각</th><td>{fmtTime(item.recorded_at)}</td></tr>
                              </tbody>
                            </table>
                            <h3 style={{ fontSize: 13, margin: "10px 0 4px" }}>
                              마스킹된 상세 <small>– redacted_details</small>
                            </h3>
                            {json ? (
                              <pre
                                title={json}
                                style={{
                                  margin: 0,
                                  maxHeight: 260,
                                  overflow: "auto",
                                  fontSize: 12,
                                  whiteSpace: "pre-wrap",
                                  overflowWrap: "anywhere",
                                }}
                              >
                                {json}
                              </pre>
                            ) : (
                              <p className="empty">기록된 상세 정보가 없습니다.</p>
                            )}
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          )}
          {list.error && list.data && (
            <p className="notice" role="status">최신 갱신에 실패했습니다. 마지막으로 불러온 목록이 표시됩니다.</p>
          )}
        </div>
      </section>
    </>
  );
}
