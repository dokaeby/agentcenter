import { useState } from "react";
import { apiPost } from "../../api/client";
import { useApi, useIdempotencyKeys } from "../../api/hooks";
import type { Page } from "../../api/metrics";
import type {
  Approval,
  OperationDetail,
  OperationListItem,
  RunView,
} from "../../api/types";
import { DECISION_LABELS, fmtTime, shortHash } from "../../components/common";
import { t } from "../../i18n";
import { runHref } from "../runs/model";
import {
  approvalsApi,
  APPROVALS_POLL_MS,
  OPERATION_DETAIL_POLL_MS,
} from "./api";
import {
  ACTION_LABEL,
  decisionErrorMessage,
  mergeOperations,
  partitionApprovals,
  scopeTargetCount,
} from "./model";

/** 승인 센터 — 변경 작업(operation) 승인 결정 + 커넥터 관측 승인 대기.
 *
 * 두 표면을 분리해 보여준다:
 * 1) awaiting_approval 작업의 pending 승인 — approver+ 결정 가능.
 *    승인은 operation 상세(GET /operations/{id})의 approvals[]에만
 *    있으므로 목록 항목마다 상세를 폴링한다.
 * 2) runs?status=waiting_approval — 외부 커넥터가 보고한 상태로
 *    로컬 결정 API가 없으므로 읽기 전용으로만 표시한다.
 */
export default function ApprovalsPage() {
  // 목록 경로에 _r을 붙여 결정 후 즉시 재조회할 수 있게 한다 — 서버는
  // 알 수 없는 쿼리 파라미터를 무시한다.
  const [listTick, setListTick] = useState(0);
  const ops = useApi<Page<OperationListItem>>(
    approvalsApi.opsAwaitingApproval(listTick),
    APPROVALS_POLL_MS,
  );
  const rollbackOps = useApi<Page<OperationListItem>>(
    approvalsApi.opsRollbackPending(listTick),
    APPROVALS_POLL_MS,
  );
  const runs = useApi<Page<RunView>>(
    approvalsApi.waitingApprovalRuns(),
    APPROVALS_POLL_MS,
  );

  const opItems = mergeOperations(ops.data?.items ?? [], rollbackOps.data?.items ?? []);
  const runItems = runs.data?.items ?? [];
  const authStatus = ops.status === 401 || ops.status === 403 ? ops.status : runs.status;

  return (
    <>
      <div className="page-head">
        <h1>{t("approvals.titlePre")}<em>{t("approvals.titleEm")}</em></h1>
        <p>{t("approvals.desc")}</p>
      </div>

      {authStatus === 401 || authStatus === 403 ? (
        <p className="notice" role="status">
          {t("approvals.loginPre")}<a href="/api/v1/auth/oidc/login">{t("common.login")}</a>{t("approvals.loginPost")}
          {authStatus === 403 ? t("common.insufficientRole") : ""}
        </p>
      ) : null}

      <section className="panel" aria-label={t("approvals.sectionOps")}>
        <header className="panel-head">
          <h2>
            {t("approvals.sectionOps")} <small>{t("approvals.sectionOpsSub")}</small>
          </h2>
          <small>{opItems.length ? t("common.totalCount", { n: opItems.length }) : ""}</small>
        </header>
        <div className="panel-body">
          {(ops.loading || rollbackOps.loading) && !ops.data && !rollbackOps.data ? (
            <p className="empty" role="status">{t("approvals.opsLoading")}</p>
          ) : (ops.error || rollbackOps.error) && !ops.data && !rollbackOps.data ? (
            <p className="empty" role="status">{t("approvals.opsFail")}</p>
          ) : opItems.length === 0 ? (
            <p className="empty">
              {t("approvals.opsEmpty")}
            </p>
          ) : (
            opItems.map((op) => (
              <OperationCard
                key={op.id}
                op={op}
                onChanged={() => setListTick((tick) => tick + 1)}
              />
            ))
          )}
        </div>
      </section>

      <section className="panel" aria-label={t("approvals.sectionRuns")}>
        <header className="panel-head">
          <h2>
            {t("approvals.sectionRuns")}{" "}
            <small>{t("approvals.sectionRunsSub")}</small>
          </h2>
          <small>{runItems.length ? t("common.totalCount", { n: runItems.length }) : ""}</small>
        </header>
        <div className="panel-body">
          <p className="empty" role="note" style={{ paddingTop: 6, paddingBottom: 2 }}>
            {t("approvals.obsNote")}
          </p>
          {runs.loading && !runs.data ? (
            <p className="empty" role="status">{t("approvals.runsLoading")}</p>
          ) : runs.error && !runs.data ? (
            <p className="empty" role="status">{t("approvals.runsFail")}</p>
          ) : runItems.length === 0 ? (
            <p className="empty">{t("approvals.runsEmpty")}</p>
          ) : (
            <table className="usage-table" aria-label={t("approvals.sectionRuns")}>
              <thead>
                <tr>
                  <th>{t("approvals.th.run")}</th>
                  <th>{t("approvals.th.session")}</th>
                  <th>{t("approvals.th.client")}</th>
                  <th>{t("approvals.th.model")}</th>
                  <th>{t("approvals.th.lastObservedUtc")}</th>
                </tr>
              </thead>
              <tbody>
                {runItems.map((run) => (
                  <tr key={run.id}>
                    <td title={run.id}>
                      <a href={runHref(run.id)} title={t("approvals.runOpen")}>
                        {run.external_run_id || run.id}
                      </a>
                    </td>
                    <td title={run.session_external_id || run.session_id || ""}>
                      {run.session_external_id || run.session_id || "–"}
                    </td>
                    <td>{run.client_name || "–"}</td>
                    <td title={run.response_model || run.requested_model || ""}>
                      {run.response_model || run.requested_model || "–"}
                    </td>
                    <td>{fmtTime(run.last_observed_at)}</td>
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
    approvalsApi.operationDetail(op.id, tick),
    OPERATION_DETAIL_POLL_MS,
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [rejectFor, setRejectFor] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [requestBusy, setRequestBusy] = useState(false);
  // 응답 유실 후 재시도가 중복 결정/중복 요청이 되지 않도록 동작별
  // Idempotency-Key를 성공까지 재사용한다.
  const { idemKeyFor, release } = useIdempotencyKeys();

  const refresh = () => {
    setTick((tick) => tick + 1);
    onChanged();
  };

  const decide = async (approval: Approval, decision: "approve" | "reject") => {
    const rejectReason = reason.trim();
    if (decision === "reject" && !rejectReason) {
      setNotice({ ok: false, text: t("approvals.rejectReasonRequired") });
      return;
    }
    setBusyId(approval.id);
    setNotice(null);
    try {
      // 결정 API는 {decision, plan_hash, expected_version, reason?} 계약.
      const decideBody = {
        decision,
        plan_hash: approval.plan_hash,
        expected_version: approval.expected_version,
        ...(decision === "reject" ? { reason: rejectReason } : {}),
      };
      await apiPost<Approval>(
        approvalsApi.decision(approval.id),
        decideBody,
        { idempotencyKey: idemKeyFor(`decide-${approval.id}-${decision}`, decideBody) },
      );
      release(`decide-${approval.id}-${decision}`);
      setNotice({
        ok: true,
        text: decision === "approve" ? t("approvals.approved") : t("approvals.rejected"),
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
      const reqBody = { purpose: "apply" };
      await apiPost<Approval>(
        approvalsApi.approvalRequest(op.id),
        reqBody,
        { idempotencyKey: idemKeyFor(`req-${op.id}`, reqBody) },
      );
      release(`req-${op.id}`);
      setNotice({ ok: true, text: t("approvals.requestCreated") });
      refresh();
    } catch (err) {
      const mapped = decisionErrorMessage(err);
      // approval-requests는 operator+ — approver 전용 사용자에게는
      // 결정용 메시지와 다른 안내가 필요하다.
      const text = mapped.kind === "forbidden"
        ? t("approvals.needOperator")
        : mapped.text;
      setNotice({ ok: false, text });
      if (mapped.kind === "conflict" || mapped.kind === "auth") refresh();
    } finally {
      setRequestBusy(false);
    }
  };

  const d = detail.data;
  const approvals = d?.approvals ?? [];
  const { actionable, expiredPending, decided } = partitionApprovals(approvals);
  const authBlocked =
    detail.status === 401 || detail.status === 403;

  return (
    <article
      className="panel"
      style={{ marginBottom: 10 }}
      aria-label={t("approvals.opAria", { id: op.id })}
    >
      <header className="panel-head">
        <h2 style={{ fontSize: 15 }}>
          {op.action || t("approvals.actionFallback")}{" "}
          <small>
            {t("approvals.opMeta", {
              id: op.id,
              status: op.status,
              n: op.target_count ?? d?.targets.length ?? "–",
              hash: shortHash(op.plan_hash),
            })}
          </small>
        </h2>
        <small>{fmtTime(op.created_at)}</small>
      </header>
      <div className="panel-body">
        {detail.loading && !d ? (
          <p className="empty">{t("approvals.detailLoading")}</p>
        ) : detail.error && !d ? (
          <p className="empty">
            {t("approvals.detailFail")}
            {authBlocked ? t("common.authHint") : ""}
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
                {t("approvals.noPending")}
                {decided.length > 0
                  ? t("approvals.decidedCount", { n: decided.length })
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

            {d && d.status === "awaiting_approval" && actionable.length === 0 && (
              <div className="work-controls" style={{ padding: "4px 0" }}>
                <button
                  type="button"
                  disabled={requestBusy}
                  onClick={() => void requestApproval()}
                >
                  {requestBusy ? t("approvals.requestBusy") : t("approvals.requestCreate")}
                </button>
                <small className="empty" style={{ padding: 0 }}>
                  {t("approvals.requestHint")}
                </small>
              </div>
            )}

            {decided.length > 0 ? (
              <p className="empty" style={{ paddingBottom: 2 }}>
                {t("approvals.recentDecisions")}
                {decided
                  .slice(0, 3)
                  .map(
                    (a) =>
                      `${ACTION_LABEL[a.purpose] ?? a.purpose} → ${
                        DECISION_LABELS[a.decision] ?? a.decision
                      }`,
                  )
                  .join(" · ")}
                {decided.length > 3 ? t("approvals.andMore", { n: decided.length - 3 }) : ""}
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
        <strong>{ACTION_LABEL[a.purpose] ?? (a.purpose || t("approvals.purposeFallback"))}</strong>
        <span className="pill waiting">{t("decision.pending")}</span>
        {expired ? <span className="pill end">{t("approvals.expiredPill")}</span> : null}
        <span title={a.plan_hash}>
          {t("approvals.plan", { hash: shortHash(a.plan_hash) })}
        </span>
        <span>
          {t("approvals.scope", { n: scopeCount ?? "–" })}
        </span>
        <span>{t("approvals.requester", { name: a.requested_by || "–" })}</span>
        <span title={a.expires_at || ""}>
          {a.expires_at ? t("approvals.expiresAt", { time: fmtTime(a.expires_at) }) : t("approvals.noExpiry")}
        </span>
        {!expired ? (
          <span style={{ marginLeft: "auto" }} className="work-controls" >
            <button type="button" disabled={busy} onClick={onApprove}>
              {busy ? t("common.busy") : t("approvals.approve")}
            </button>
            <button type="button" disabled={busy} onClick={onRejectToggle}>
              {t("approvals.reject")}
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
              placeholder={t("approvals.reasonPlaceholder")}
              aria-label={t("approvals.reasonAria")}
              maxLength={500}
            />
          </label>
          <button type="button" disabled={busy} onClick={onRejectConfirm}>
            {busy ? t("common.busy") : t("approvals.rejectConfirm")}
          </button>
          <button type="button" disabled={busy} onClick={onRejectCancel}>
            {t("common.cancel")}
          </button>
        </div>
      ) : null}
    </div>
  );
}
