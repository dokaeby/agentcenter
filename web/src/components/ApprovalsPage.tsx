import { useRef, useState } from "react";
import { apiPost, ApiError } from "../api/client";
import { useApi } from "../api/hooks";
import type { Page } from "../api/metrics";

/** 승인 센터 — 변경 작업(operation) 승인 결정 + 커넥터 관측 승인 대기.
 *
 * 두 표면을 분리해 보여준다:
 * 1) awaiting_approval 작업의 pending 승인 — approver+ 결정 가능.
 *    승인은 operation 상세(GET /operations/{id})의 approvals[]에만
 *    있으므로 목록 항목마다 상세를 폴링한다.
 * 2) runs?status=waiting_approval — 외부 커넥터가 보고한 상태로
 *    로컬 결정 API가 없으므로 읽기 전용으로만 표시한다.
 */

interface OperationListItem {
  id: string;
  organization_id?: string;
  action: string;
  asset_version_id?: string;
  merge_proposal_id?: string;
  parent_operation_id?: string;
  plan_hash: string;
  status: string;
  version: number | null;
  created_by?: string;
  created_at: string | null;
  updated_at?: string | null;
  expected_snapshot_id?: string;
  target_count?: number;
}

interface OperationTarget {
  id: string;
  machine_id: string;
  client_id: string;
  project_id: string;
  scope: string;
  status: string;
}

interface ScanBrief {
  id: string;
  status: string;
  risk: string;
  completeness: string;
  rule_version: string;
  created_at: string | null;
}

interface ScopeSnapshotTarget {
  machine_id?: string;
  client_id?: string;
  project_id?: string;
  scope?: string;
}

interface ScopeSnapshot {
  action?: string;
  asset_type?: string;
  content_hash?: string;
  plan_hash?: string;
  targets?: ScopeSnapshotTarget[];
}

interface Approval {
  id: string;
  organization_id?: string;
  operation_id: string;
  purpose: string;
  plan_hash: string;
  expected_version: number | null;
  decision: string;
  requested_by: string;
  decided_by: string;
  expires_at: string;
  decided_at: string | null;
  scope_snapshot: ScopeSnapshot | null;
  created_at: string | null;
  updated_at?: string | null;
}

interface OperationDetail extends OperationListItem {
  approvals: Approval[];
  targets: OperationTarget[];
  scan: ScanBrief | null;
  recovery: { supported: boolean };
}

interface WaitingRun {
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
  status: string;
  last_observed_at: string | null;
  created_at: string | null;
  updated_at?: string | null;
}

const POLL_MS = 15000;
const OPS_LIMIT = 25;
const RUNS_LIMIT = 50;

const ACTION_LABEL: Record<string, string> = {
  apply: "적용",
  rollback: "롤백",
};

const DECISION_LABEL: Record<string, string> = {
  pending: "대기",
  approved: "승인됨",
  rejected: "거절됨",
  expired: "만료",
  invalidated: "무효화",
};

function fmtTs(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? "–"
    : d.toLocaleString("ko-KR", { hour12: false });
}

function shortHash(hash: string | null | undefined): string {
  const h = hash || "";
  if (!h) return "–";
  return h.length > 14 ? `${h.slice(0, 12)}…` : h;
}

function approvalExpired(a: Approval): boolean {
  if (!a.expires_at) return false;
  const ts = Date.parse(a.expires_at);
  return !Number.isNaN(ts) && ts <= Date.now();
}

function scopeTargetCount(a: Approval): number | null {
  const targets = a.scope_snapshot?.targets;
  return Array.isArray(targets) ? targets.length : null;
}

function decisionErrorMessage(err: unknown): { kind: "conflict" | "forbidden" | "auth" | "other"; text: string } {
  if (err instanceof ApiError) {
    if (err.status === 409) {
      return {
        kind: "conflict",
        text: "계획이 변경되었거나 이미 결정된 승인입니다. 최신 상태를 다시 불러옵니다.",
      };
    }
    if (err.status === 403) {
      return { kind: "forbidden", text: "승인 권한이 없습니다. approver 역할이 필요합니다." };
    }
    if (err.status === 401) {
      return { kind: "auth", text: "세션이 만료되었습니다. 다시 로그인하세요." };
    }
    if (err.status === 422) {
      return { kind: "other", text: "요청 형식이 올바르지 않습니다(422)." };
    }
  }
  return { kind: "other", text: "결정 요청을 처리하지 못했습니다. 잠시 후 다시 시도하세요." };
}

export default function ApprovalsPage() {
  // 목록 경로에 _r을 붙여 결정 후 즉시 재조회할 수 있게 한다 — 서버는
  // 알 수 없는 쿼리 파라미터를 무시한다.
  const [listTick, setListTick] = useState(0);
  const ops = useApi<Page<OperationListItem>>(
    `/api/v1/operations?status=awaiting_approval&limit=${OPS_LIMIT}&_r=${listTick}`,
    POLL_MS,
  );
  const runs = useApi<Page<WaitingRun>>(
    `/api/v1/runs?status=waiting_approval&limit=${RUNS_LIMIT}`,
    POLL_MS,
  );

  const opItems = ops.data?.items ?? [];
  const runItems = runs.data?.items ?? [];
  const authStatus = ops.status === 401 || ops.status === 403 ? ops.status : runs.status;

  return (
    <>
      <div className="page-head">
        <h1>승인 <em>센터</em></h1>
        <p>
          변경 작업의 승인 결정과 커넥터가 보고한 승인 대기 실행을 함께
          확인합니다. 15초마다 자동 갱신됩니다.
        </p>
      </div>

      {authStatus === 401 || authStatus === 403 ? (
        <p className="notice" role="status">
          승인 정보를 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요.
          {authStatus === 403 ? " (충분한 역할이 필요합니다)" : ""}
        </p>
      ) : null}

      <section className="panel" aria-label="승인 대기 작업">
        <header className="panel-head">
          <h2>
            승인 대기 작업 <small>– 스캔 평가를 통과해 승인을 기다리는 변경 계획</small>
          </h2>
          <small>{opItems.length ? `총 ${opItems.length}건` : ""}</small>
        </header>
        <div className="panel-body">
          {ops.loading && !ops.data ? (
            <p className="empty" role="status">승인 대기 작업을 불러오는 중입니다.</p>
          ) : ops.error && !ops.data ? (
            <p className="empty" role="status">승인 대기 작업을 불러오지 못했습니다.</p>
          ) : opItems.length === 0 ? (
            <p className="empty">
              현재 승인을 기다리는 변경 작업이 없습니다.
            </p>
          ) : (
            opItems.map((op) => (
              <OperationCard
                key={op.id}
                op={op}
                onChanged={() => setListTick((t) => t + 1)}
              />
            ))
          )}
        </div>
      </section>

      <section className="panel" aria-label="관측된 승인 대기 실행">
        <header className="panel-head">
          <h2>
            관측된 승인 대기 실행{" "}
            <small>– 커넥터 보고 상태 · 읽기 전용</small>
          </h2>
          <small>{runItems.length ? `총 ${runItems.length}건` : ""}</small>
        </header>
        <div className="panel-body">
          <p className="empty" role="note" style={{ paddingTop: 6, paddingBottom: 2 }}>
            아래 실행은 외부 커넥터가 보고한 waiting_approval 상태입니다.
            agentcenter에는 이 실행에 대한 로컬 결정 경로가 없으므로 여기서는
            승인·거절을 제공하지 않습니다. 실제 결정은 해당 커넥터/실행
            시스템에서 수행하세요.
          </p>
          {runs.loading && !runs.data ? (
            <p className="empty" role="status">관측된 실행을 불러오는 중입니다.</p>
          ) : runs.error && !runs.data ? (
            <p className="empty" role="status">관측된 실행을 불러오지 못했습니다.</p>
          ) : runItems.length === 0 ? (
            <p className="empty">승인 대기로 관측된 실행이 없습니다.</p>
          ) : (
            <table className="usage-table" aria-label="관측된 승인 대기 실행">
              <thead>
                <tr>
                  <th>실행</th>
                  <th>세션</th>
                  <th>클라이언트</th>
                  <th>모델</th>
                  <th>마지막 관측 (UTC)</th>
                </tr>
              </thead>
              <tbody>
                {runItems.map((run) => (
                  <tr key={run.id}>
                    <td title={run.id}>
                      {run.external_run_id || run.id}
                    </td>
                    <td title={run.session_external_id || run.session_id || ""}>
                      {run.session_external_id || run.session_id || "–"}
                    </td>
                    <td>{run.client_name || "–"}</td>
                    <td title={run.response_model || run.requested_model || ""}>
                      {run.response_model || run.requested_model || "–"}
                    </td>
                    <td>{fmtTs(run.last_observed_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </>
  );
}

function OperationCard({
  op,
  onChanged,
}: {
  op: OperationListItem;
  onChanged: () => void;
}) {
  // 상세를 자체 폴링한다 — 결정 후 _r을 바꿔 즉시 재조회.
  const [tick, setTick] = useState(0);
  const detail = useApi<OperationDetail>(
    `/api/v1/operations/${encodeURIComponent(op.id)}?_r=${tick}`,
    POLL_MS,
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [rejectFor, setRejectFor] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [requestBusy, setRequestBusy] = useState(false);
  // 응답 유실 후 재시도가 중복 결정/중복 요청이 되지 않도록 동작별
  // Idempotency-Key를 성공까지 재사용한다.
  const idemKeys = useRef(new Map<string, string>());
  const idemKeyFor = (slot: string): string => {
    let k = idemKeys.current.get(slot);
    if (!k) {
      k = crypto.randomUUID();
      idemKeys.current.set(slot, k);
    }
    return k;
  };

  const refresh = () => {
    setTick((t) => t + 1);
    onChanged();
  };

  const decide = async (approval: Approval, decision: "approve" | "reject") => {
    const rejectReason = reason.trim();
    if (decision === "reject" && !rejectReason) {
      setNotice({ ok: false, text: "거절 사유를 입력하세요." });
      return;
    }
    setBusyId(approval.id);
    setNotice(null);
    try {
      // 결정 API는 {decision, plan_hash, expected_version}만 계약한다.
      // reason은 서버가 무시하는 부가 필드 — 향후 감사 확장 여지로 보낸다.
      await apiPost<Approval>(
        `/api/v1/approvals/${encodeURIComponent(approval.id)}/decisions`,
        {
          decision,
          plan_hash: approval.plan_hash,
          expected_version: approval.expected_version,
          ...(decision === "reject" ? { reason: rejectReason } : {}),
        },
        { idempotencyKey: idemKeyFor(`decide-${approval.id}-${decision}`) },
      );
      idemKeys.current.delete(`decide-${approval.id}-${decision}`);
      setNotice({
        ok: true,
        text: decision === "approve" ? "승인했습니다." : "거절했습니다.",
      });
      setRejectFor(null);
      setReason("");
      refresh();
    } catch (err) {
      const mapped = decisionErrorMessage(err);
      setNotice({ ok: false, text: mapped.text });
      // 409는 서버 상태가 이미 바뀐 것 — 즉시 최신화한다.
      if (mapped.kind === "conflict" || mapped.kind === "auth") refresh();
    } finally {
      setBusyId(null);
    }
  };

  const requestApproval = async () => {
    setRequestBusy(true);
    setNotice(null);
    try {
      await apiPost<Approval>(
        `/api/v1/operations/${encodeURIComponent(op.id)}/approval-requests`,
        { purpose: "apply" },
        { idempotencyKey: idemKeyFor(`req-${op.id}`) },
      );
      idemKeys.current.delete(`req-${op.id}`);
      setNotice({ ok: true, text: "승인 요청을 생성했습니다." });
      refresh();
    } catch (err) {
      const mapped = decisionErrorMessage(err);
      setNotice({ ok: false, text: mapped.text });
      if (mapped.kind === "conflict" || mapped.kind === "auth") refresh();
    } finally {
      setRequestBusy(false);
    }
  };

  const d = detail.data;
  const approvals = d?.approvals ?? [];
  const pending = approvals.filter((a) => a.decision === "pending");
  const actionable = pending.filter((a) => !approvalExpired(a));
  const expiredPending = pending.filter((a) => approvalExpired(a));
  const decided = approvals.filter((a) => a.decision !== "pending");
  const authBlocked =
    detail.status === 401 || detail.status === 403;

  return (
    <article
      className="panel"
      style={{ marginBottom: 10 }}
      aria-label={`작업 ${op.id}`}
    >
      <header className="panel-head">
        <h2 style={{ fontSize: 15 }}>
          {op.action || "작업"}{" "}
          <small>
            {op.id} · 상태 {op.status} · 대상{" "}
            {op.target_count ?? d?.targets.length ?? "–"}개 · 계획{" "}
            {shortHash(op.plan_hash)}
          </small>
        </h2>
        <small>{fmtTs(op.created_at)}</small>
      </header>
      <div className="panel-body">
        {detail.loading && !d ? (
          <p className="empty">승인 상세를 불러오는 중입니다.</p>
        ) : detail.error && !d ? (
          <p className="empty">
            승인 상세를 불러오지 못했습니다.
            {authBlocked ? " (로그인 또는 권한을 확인하세요)" : ""}
          </p>
        ) : (
          <>
            {notice ? (
              <p
                className={notice.ok ? "notice" : "notice"}
                role="status"
                style={
                  notice.ok
                    ? { borderLeftColor: "#00cd9a", background: "#0d2a20" }
                    : undefined
                }
              >
                {notice.text}
              </p>
            ) : null}

            {actionable.length === 0 && expiredPending.length === 0 ? (
              <p className="empty">
                이 작업에 대기 중인 승인이 없습니다.
                {decided.length > 0
                  ? ` (결정된 승인 ${decided.length}건)`
                  : ""}
              </p>
            ) : (
              <>
                {expiredPending.map((a) => (
                  <ApprovalRow
                    key={a.id}
                    approval={a}
                    expired
                    busy={false}
                    rejectOpen={false}
                    reason={reason}
                    onReasonChange={setReason}
                    onApprove={() => undefined}
                    onRejectToggle={() => undefined}
                    onRejectConfirm={() => undefined}
                    onRejectCancel={() => undefined}
                  />
                ))}
                {actionable.map((a) => {
                  const rejectOpen = rejectFor === a.id;
                  return (
                    <ApprovalRow
                      key={a.id}
                      approval={a}
                      expired={false}
                      busy={busyId === a.id}
                      rejectOpen={rejectOpen}
                      reason={reason}
                      onReasonChange={setReason}
                      onApprove={() => void decide(a, "approve")}
                      onRejectToggle={() => {
                        setRejectFor(rejectOpen ? null : a.id);
                        setReason("");
                        setNotice(null);
                      }}
                      onRejectConfirm={() => void decide(a, "reject")}
                      onRejectCancel={() => {
                        setRejectFor(null);
                        setReason("");
                      }}
                    />
                  );
                })}
              </>
            )}

            {d && actionable.length === 0 && (
              <div className="work-controls" style={{ padding: "4px 0" }}>
                <button
                  type="button"
                  disabled={requestBusy}
                  onClick={() => void requestApproval()}
                >
                  {requestBusy ? "요청 중…" : "승인 요청 생성"}
                </button>
                <small className="empty" style={{ padding: 0 }}>
                  대기 중인 승인이 없으면 새 승인 요청을 만듭니다(기존 동일
                  요청은 재사용됩니다).
                </small>
              </div>
            )}

            {decided.length > 0 ? (
              <p className="empty" style={{ paddingBottom: 2 }}>
                최근 결정:{" "}
                {decided
                  .slice(0, 3)
                  .map(
                    (a) =>
                      `${ACTION_LABEL[a.purpose] ?? a.purpose} → ${
                        DECISION_LABEL[a.decision] ?? a.decision
                      }`,
                  )
                  .join(" · ")}
                {decided.length > 3 ? ` 외 ${decided.length - 3}건` : ""}
              </p>
            ) : null}
          </>
        )}
      </div>
    </article>
  );
}

function ApprovalRow({
  approval: a,
  expired,
  busy,
  rejectOpen,
  reason,
  onReasonChange,
  onApprove,
  onRejectToggle,
  onRejectConfirm,
  onRejectCancel,
}: {
  approval: Approval;
  expired: boolean;
  busy: boolean;
  rejectOpen: boolean;
  reason: string;
  onReasonChange: (v: string) => void;
  onApprove: () => void;
  onRejectToggle: () => void;
  onRejectConfirm: () => void;
  onRejectCancel: () => void;
}) {
  const scopeCount = scopeTargetCount(a);
  return (
    <div
      style={{
        borderTop: "1px solid #172d39",
        padding: "7px 2px",
      }}
    >
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: "4px 12px",
          fontSize: 13,
        }}
      >
        <strong>{ACTION_LABEL[a.purpose] ?? (a.purpose || "승인")}</strong>
        <span className="pill waiting">대기</span>
        {expired ? <span className="pill end">만료됨</span> : null}
        <span title={a.plan_hash}>
          계획 {shortHash(a.plan_hash)}
        </span>
        <span>
          범위 {scopeCount ?? "–"}개 대상
        </span>
        <span>요청자 {a.requested_by || "–"}</span>
        <span title={a.expires_at || ""}>
          만료 {a.expires_at ? fmtTs(a.expires_at) : "없음"}
        </span>
        {!expired ? (
          <span style={{ marginLeft: "auto" }} className="work-controls" >
            <button type="button" disabled={busy} onClick={onApprove}>
              {busy ? "처리 중…" : "승인"}
            </button>
            <button type="button" disabled={busy} onClick={onRejectToggle}>
              거절
            </button>
          </span>
        ) : null}
      </div>
      {rejectOpen ? (
        <div
          className="work-controls"
          style={{ padding: "6px 0 2px" }}
        >
          <label className="search">
            <input
              value={reason}
              onChange={(e) => onReasonChange(e.target.value)}
              placeholder="거절 사유 (필수)"
              aria-label="거절 사유"
              maxLength={500}
            />
          </label>
          <button type="button" disabled={busy} onClick={onRejectConfirm}>
            {busy ? "처리 중…" : "거절 확정"}
          </button>
          <button type="button" disabled={busy} onClick={onRejectCancel}>
            취소
          </button>
        </div>
      ) : null}
    </div>
  );
}
