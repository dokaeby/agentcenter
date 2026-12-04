import { useEffect, useState } from "react";
import { apiPost } from "../../api/client";
import { useApi, useIdempotencyKeys } from "../../api/hooks";
import type { Page } from "../../api/metrics";
import type {
  OperationDetail,
  OperationListItem,
} from "../../api/types";
import { DECISION_LABELS, dash, fmtTime, Modal, shortHash } from "../../components/common";
import { auditApi } from "../audit/api";
import type { AuditItem } from "../audit/api";
import { detailsJson, pillClass, truncate } from "../audit/model";
import { opsApi, OPS_POLL_MS } from "./api";
import {
  ACTION_LABELS,
  ACTIONS,
  actionErrorMessage,
  canApplyOperation,
  CANCELLABLE,
  decisionPillClass,
  findApprovedApply,
  OPERATION_STATUSES,
  pendingApprovals,
  RETRYABLE,
  STATUS_LABELS,
  statusPillClass,
  TERMINAL,
} from "./model";

/** 변경 운영(Operations) — spec 003/004/006 변경 관리 백엔드의 운영 뷰.
 *
 * 목록 + 상태/액션 필터 + 상세(대상·스캔·승인·복구) + 상태가 허용하는
 * 작업(scan / approval-requests / apply / cancel / rollback prepare /
 * retry)을 제공한다. 모든 쓰기 요청은 Idempotency-Key를 붙인다.
 *
 * 의도적으로 제공하지 않는 것:
 * - rollback mode=execute — 승인된 rollback 계획의 approval_id·
 *   plan_hash(rollback_plan_hash)·expected_version 조합이 필요하고,
 *   어떤 승인 행이 실행 승인인지 UI 계약만으로 확정할 수 없어 보류.
 * - 변경 계획 생성(POST /operations) — asset_version·targets 스키마가
 *   복잡해 별도 폼 설계가 필요(후속 작업).
 */
export default function OperationsPage() {
  const [status, setStatus] = useState("");
  const [action, setAction] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [listTick, setListTick] = useState(0);
  const list = useApi<Page<OperationListItem>>(
    opsApi.list({ status, action, tick: listTick }),
    OPS_POLL_MS,
  );

  const items = list.data?.items ?? [];
  const authBlocked = list.status === 401 || list.status === 403;

  return (
    <>
      <div className="page-head">
        <h1>변경 <em>운영</em></h1>
        <p>
          변경 계획(operation)의 상태·승인·적용·복구를 관리합니다.
          15초마다 자동 갱신됩니다.
        </p>
      </div>

      {authBlocked ? (
        <p className="notice" role="status">
          운영 정보를 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요.
          {list.status === 403 ? " (충분한 역할이 필요합니다)" : ""}
        </p>
      ) : null}

      <section className="panel">
        <header className="panel-head">
          <h2>
            변경 작업 목록{" "}
            <small>– 상태·액션 필터 적용 · 행을 클릭하면 상세가 열립니다</small>
          </h2>
          <small>{items.length ? `총 ${items.length}건` : ""}</small>
        </header>
        <div className="work-controls">
          <label>
            상태{" "}
            <select
              value={status}
              onChange={(e) => setStatus(e.target.value)}
              aria-label="상태 필터"
            >
              <option value="">전체</option>
              {OPERATION_STATUSES.map((s) => (
                <option key={s} value={s}>
                  {STATUS_LABELS[s]}
                </option>
              ))}
            </select>
          </label>
          <label>
            액션{" "}
            <select
              value={action}
              onChange={(e) => setAction(e.target.value)}
              aria-label="액션 필터"
            >
              <option value="">전체</option>
              {ACTIONS.map((a) => (
                <option key={a} value={a}>
                  {ACTION_LABELS[a]}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="panel-body">
          {list.loading && !list.data ? (
            <p className="empty" role="status">
              변경 작업을 불러오는 중입니다.
            </p>
          ) : list.error && !list.data ? (
            <p className="empty" role="status">
              변경 작업을 불러오지 못했습니다.
            </p>
          ) : items.length === 0 ? (
            <p className="empty">
              {status || action
                ? "필터 조건에 맞는 변경 작업이 없습니다."
                : "표시할 변경 작업이 없습니다."}
            </p>
          ) : (
            <table className="usage-table" aria-label="변경 작업 목록">
              <thead>
                <tr>
                  <th>상태</th>
                  <th>작업 ID</th>
                  <th>액션</th>
                  <th className="num">대상</th>
                  <th>계획 해시</th>
                  <th>생성</th>
                  <th>수정</th>
                </tr>
              </thead>
              <tbody>
                {items.map((op) => (
                  <tr
                    key={op.id}
                    onClick={() => setSelectedId(op.id)}
                    style={{ cursor: "pointer" }}
                    aria-selected={selectedId === op.id}
                  >
                    <td>
                      <span className={`pill ${statusPillClass(op.status)}`}>
                        {STATUS_LABELS[op.status] ?? op.status}
                      </span>
                    </td>
                    <td title={op.id}>
                      {op.id.length > 14 ? `${op.id.slice(0, 12)}…` : op.id}
                    </td>
                    <td>{ACTION_LABELS[op.action] ?? dash(op.action)}</td>
                    <td className="num">{op.target_count ?? "–"}</td>
                    <td
                      title={op.plan_hash || ""}
                      style={{ fontFamily: "ui-monospace, monospace" }}
                    >
                      {shortHash(op.plan_hash)}
                    </td>
                    <td>{fmtTime(op.created_at)}</td>
                    <td>{fmtTime(op.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {list.error && list.data ? (
            <p className="notice" role="status">
              최신 갱신에 실패했습니다. 마지막으로 불러온 목록이 표시됩니다.
            </p>
          ) : null}
        </div>
      </section>

      {selectedId ? (
        <Modal
          title={`작업 상세 — ${shortHash(selectedId)}`}
          close={() => setSelectedId(null)}
        >
          <OperationDetailPanel
            key={selectedId}
            opId={selectedId}
            onChanged={() => setListTick((t) => t + 1)}
          />
        </Modal>
      ) : null}
    </>
  );
}

function OperationDetailPanel({
  opId,
  onChanged,
}: {
  opId: string;
  onChanged: () => void;
}) {
  const [tick, setTick] = useState(0);
  const detail = useApi<OperationDetail>(
    opsApi.detail(opId, tick),
    OPS_POLL_MS,
  );
  const [busy, setBusy] = useState<string | null>(null);
  const [armed, setArmed] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(
    null,
  );
  // 같은 동작의 재시도는 같은 Idempotency-Key를 재사용한다 — 응답 유실 후
  // 재클릭이 서버에서 중복 실행(예: retry의 새 operation 생성)되지 않게.
  // 성공하면 키를 버려 다음 의도적 동작은 새 키를 받는다.
  const { idemKeyFor, release } = useIdempotencyKeys();

  const refresh = () => {
    setTick((t) => t + 1);
    onChanged();
  };

  const runAction = async (
    key: string,
    path: string,
    body: unknown,
    okText: string,
    destructive = false,
  ) => {
    // 파괴적 동작은 두 번 클릭 확인 — 첫 클릭은 armed 상태만 만든다.
    if (destructive && armed !== key) {
      setArmed(key);
      setNotice(null);
      return;
    }
    setBusy(key);
    setNotice(null);
    try {
      await apiPost(path, body, { idempotencyKey: idemKeyFor(key, body) });
      release(key);
      setNotice({ ok: true, text: okText });
      setArmed(null);
      refresh();
    } catch (err) {
      const mapped = actionErrorMessage(err);
      setNotice({ ok: false, text: mapped.text });
      if (mapped.kind === "conflict" || mapped.kind === "auth") refresh();
    } finally {
      setBusy(null);
    }
  };

  const d = detail.data;
  const status = d?.status ?? "";
  // 상태가 폴링으로 바뀌면 이전 armed 확인 상태를 해제한다 — 버튼이
  // 사라졌다 돌아와도 한 번의 클릭으로 파괴 동작이 실행되지 않게.
  useEffect(() => {
    setArmed(null);
  }, [status]);
  const approvals = d?.approvals ?? [];
  const pending = pendingApprovals(approvals);
  const approvedApply = findApprovedApply(approvals);
  const canApply = canApplyOperation(status, approvals, d?.version);
  const authBlocked = detail.status === 401 || detail.status === 403;

  const actionDefs: {
    key: string;
    label: string;
    run: () => void;
    destructive?: boolean;
    disabled?: boolean;
    hint?: string;
  }[] = [];

  if (d) {
    if (status === "planned") {
      actionDefs.push({
        key: "scan",
        label: "스캔 실행",
        run: () =>
          void runAction(
            "scan",
            opsApi.scan(d.id),
            {},
            "스캔 작업을 큐에 넣었습니다. 완료되면 상태가 자동 갱신됩니다.",
          ),
      });
    }
    if (status === "awaiting_approval") {
      actionDefs.push({
        key: "approval-request",
        label: "승인 요청 생성",
        run: () =>
          void runAction(
            "approval-request",
            opsApi.approvalRequests(d.id),
            { purpose: "apply" },
            "승인 요청을 생성했습니다(동일 조건의 기존 요청은 재사용됩니다).",
          ),
      });
      actionDefs.push({
        key: "apply",
        label: "적용 실행",
        disabled: !canApply,
        hint: approvedApply
          ? undefined
          : "승인된 '적용' 승인이 있어야 적용할 수 있습니다.",
        run: () => {
          if (!canApply || !approvedApply || d.version == null) return;
          void runAction(
            "apply",
            opsApi.apply(d.id),
            {
              approval_id: approvedApply.id,
              plan_hash: approvedApply.plan_hash,
              expected_version: d.version,
            },
            "적용을 시작했습니다. 상태가 '적용 중'으로 전이됩니다.",
          );
        },
      });
    }
    if (CANCELLABLE.has(status)) {
      actionDefs.push({
        key: "cancel",
        label: "취소",
        destructive: true,
        run: () =>
          void runAction(
            "cancel",
            opsApi.cancel(d.id),
            {},
            "취소를 요청했습니다. 쓰기 여부에 따라 상태가 분류됩니다.",
            true,
          ),
      });
    }
    if (d.recovery?.supported && status !== "rollback_pending") {
      actionDefs.push({
        key: "rollback-prepare",
        label: "롤백 준비",
        destructive: true,
        run: () =>
          void runAction(
            "rollback-prepare",
            opsApi.rollback(d.id),
            { mode: "prepare" },
            "롤백 계획을 준비했습니다. 승인 후 실행할 수 있습니다.",
            true,
          ),
      });
    }
    if (RETRYABLE.has(status)) {
      actionDefs.push({
        key: "retry",
        label: "재시도",
        run: () =>
          void runAction(
            "retry",
            opsApi.retry(d.id),
            {},
            "재시도용 새 작업(planned)을 생성했습니다.",
          ),
      });
    }
  }

  const audit = useApi<Page<AuditItem>>(
    auditApi.list({ operationId: opId, limit: 100, refreshTick: tick }),
    30000,
  );
  const auditItems = audit.data?.items ?? [];
  const auditDenied = audit.status === 401 || audit.status === 403;

  return (
    <div aria-label={`작업 상세 ${opId}`}>
      <div className="panel-body" style={{ paddingTop: 0 }}>
        {detail.loading && !d ? (
          <p className="empty" role="status">
            작업 상세를 불러오는 중입니다.
          </p>
        ) : detail.error && !d ? (
          <p className="empty" role="status">
            작업 상세를 불러오지 못했습니다.
            {authBlocked ? " (로그인 또는 권한을 확인하세요)" : ""}
          </p>
        ) : d ? (
          <>
            {notice ? (
              <p
                className="notice"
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

            <h3 style={{ fontSize: 14, margin: "8px 0 4px" }}>작업 정보</h3>
            <table className="usage-table">
              <tbody>
                {(
                  [
                    ["내부 ID", d.id],
                    ["액션", ACTION_LABELS[d.action] ?? dash(d.action)],
                    [
                      "상태",
                      `${STATUS_LABELS[d.status] ?? d.status} (${d.status})`,
                    ],
                    ["계획 해시", d.plan_hash || "–"],
                    ["버전", d.version != null ? String(d.version) : "–"],
                    [
                      "부모 작업",
                      d.parent_operation_id
                        ? d.parent_operation_id.length > 14
                          ? `${d.parent_operation_id.slice(0, 12)}…`
                          : d.parent_operation_id
                        : "–",
                    ],
                    ["에셋 버전", dash(d.asset_version_id)],
                    ["병합 제안", dash(d.merge_proposal_id)],
                    ["예상 스냅샷", dash(d.expected_snapshot_id)],
                    ["생성자", dash(d.created_by)],
                    ["생성", fmtTime(d.created_at)],
                    ["수정", fmtTime(d.updated_at)],
                  ] as [string, string][]
                ).map(([label, value]) => (
                  <tr key={label}>
                    <th style={{ width: "22%" }}>{label}</th>
                    <td style={{ overflowWrap: "anywhere" }}>{value}</td>
                  </tr>
                ))}
              </tbody>
            </table>

            <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>
              대상 <small>– {d.targets.length}개</small>
            </h3>
            {d.targets.length === 0 ? (
              <p className="empty">대상 정보가 없습니다.</p>
            ) : (
              <table className="usage-table" aria-label="작업 대상">
                <thead>
                  <tr>
                    <th>머신</th>
                    <th>클라이언트</th>
                    <th>프로젝트</th>
                    <th>범위</th>
                    <th>상태</th>
                    <th>변경 전 → 후</th>
                  </tr>
                </thead>
                <tbody>
                  {d.targets.map((t) => (
                    <tr key={t.id}>
                      <td title={t.machine_id}>{dash(t.machine_id)}</td>
                      <td title={t.client_id}>{dash(t.client_id)}</td>
                      <td title={t.project_id}>{dash(t.project_id)}</td>
                      <td>{dash(t.scope)}</td>
                      <td>{STATUS_LABELS[t.status] ?? dash(t.status)}</td>
                      <td
                        title={`${t.before_ref || "–"} → ${t.after_ref || "–"}`}
                        style={{ overflowWrap: "anywhere" }}
                      >
                        {dash(t.before_ref)} → {dash(t.after_ref)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>스캔 요약</h3>
            {d.scan ? (
              <table className="usage-table">
                <tbody>
                  {(
                    [
                      ["상태", d.scan.status || "–"],
                      ["위험도", d.scan.risk || "–"],
                      ["완전성", d.scan.completeness || "–"],
                      ["규칙 버전", d.scan.rule_version || "–"],
                      ["스캔 시각", fmtTime(d.scan.created_at)],
                    ] as [string, string][]
                  ).map(([label, value]) => (
                    <tr key={label}>
                      <th style={{ width: "22%" }}>{label}</th>
                      <td>{value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="empty">연결된 스캔 보고가 없습니다.</p>
            )}

            <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>
              승인 <small>– {approvals.length}건</small>
            </h3>
            {approvals.length === 0 ? (
              <p className="empty">승인 기록이 없습니다.</p>
            ) : (
              <table className="usage-table" aria-label="승인 목록">
                <thead>
                  <tr>
                    <th>목적</th>
                    <th>결정</th>
                    <th>계획 해시</th>
                    <th>요청자</th>
                    <th>결정자</th>
                    <th>만료</th>
                    <th>결정 시각</th>
                  </tr>
                </thead>
                <tbody>
                  {approvals.map((a) => (
                    <tr key={a.id}>
                      <td>{a.purpose || "–"}</td>
                      <td>
                        <span className={`pill ${decisionPillClass(a.decision)}`}>
                          {DECISION_LABELS[a.decision] ?? a.decision}
                        </span>
                      </td>
                      <td
                        title={a.plan_hash || ""}
                        style={{ fontFamily: "ui-monospace, monospace" }}
                      >
                        {shortHash(a.plan_hash)}
                      </td>
                      <td>{dash(a.requested_by)}</td>
                      <td>{dash(a.decided_by)}</td>
                      <td>{a.expires_at ? fmtTime(a.expires_at) : "–"}</td>
                      <td>{a.decided_at ? fmtTime(a.decided_at) : "–"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {pending.length > 0 ? (
              <p className="empty" style={{ paddingTop: 4 }}>
                대기 중인 승인 {pending.length}건 — 결정은{" "}
                <a href="#approvals">승인 센터</a>에서 수행합니다.
              </p>
            ) : null}

            <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>복구</h3>
            <p className="empty" style={{ paddingTop: 0 }}>
              {d.recovery?.supported
                ? "이 상태에서는 롤백 준비(prepare)가 가능합니다. 롤백 실행(execute)은 승인된 롤백 계획이 필요합니다."
                : "현재 상태에서는 롤백을 지원하지 않습니다."}
            </p>

            <div className="work-controls" style={{ padding: "8px 2px" }}>
              {actionDefs.map((def) => (
                <span key={def.key} style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>
                  <button
                    type="button"
                    disabled={busy != null || def.disabled}
                    title={def.hint}
                    onClick={def.run}
                  >
                    {busy === def.key
                      ? "처리 중…"
                      : armed === def.key
                        ? "확인?"
                        : def.label}
                  </button>
                  {def.hint ? (
                    <small className="empty" style={{ padding: 0 }}>
                      {def.hint}
                    </small>
                  ) : null}
                </span>
              ))}
              {actionDefs.length === 0 && !TERMINAL.has(status) ? (
                <small className="empty" style={{ padding: 0 }}>
                  현재 상태({STATUS_LABELS[status] ?? status})에서는 수행할 수 있는
                  작업이 없습니다.
                </small>
              ) : null}
              {actionDefs.length === 0 && TERMINAL.has(status) ? (
                <small className="empty" style={{ padding: 0 }}>
                  종결 상태({STATUS_LABELS[status] ?? status})입니다. 재시도가
                  필요하면 상태에 따라 위 버튼을 사용하세요.
                </small>
              ) : null}
            </div>
            {detail.error && detail.data ? (
              <p className="notice" role="status">
                상세 갱신에 실패했습니다. 마지막으로 불러온 내용이 표시됩니다.
              </p>
            ) : null}
          </>
        ) : null}

        <h3 style={{ fontSize: 13, margin: "16px 0 6px" }}>
          관련 감사 로그{" "}
          <small>– 이 작업에 연결된 audit-logs (최대 100건)</small>
        </h3>
        {audit.loading && !audit.data ? (
          <p className="empty" role="status">
            감사 로그를 불러오는 중입니다.
          </p>
        ) : auditDenied ? (
          <p className="empty">
            감사 로그는 operator 이상 권한이 필요합니다.
          </p>
        ) : audit.error && !audit.data ? (
          <p className="empty" role="status">
            감사 로그를 불러오지 못했습니다.
          </p>
        ) : auditItems.length === 0 ? (
          <p className="empty">이 작업과 연결된 감사 로그가 없습니다.</p>
        ) : (
          <table className="usage-table">
            <thead>
              <tr>
                <th>기록 시각</th>
                <th>행위자</th>
                <th>행위</th>
                <th>결정</th>
                <th>사유</th>
                <th>상세</th>
              </tr>
            </thead>
            <tbody>
              {auditItems.map((item) => {
                const json = detailsJson(item);
                return (
                  <tr key={item.id}>
                    <td style={{ whiteSpace: "nowrap" }}>{fmtTime(item.recorded_at)}</td>
                    <td title={`${item.actor_type}:${item.actor_id}`}>
                      {dash(item.actor_type)}{" "}
                      <small>{truncate(item.actor_id, 18)}</small>
                    </td>
                    <td title={item.action}>{truncate(item.action, 32)}</td>
                    <td>
                      <span className={`pill ${pillClass(item.decision)}`}>
                        {dash(item.decision)}
                      </span>
                    </td>
                    <td
                      title={item.reason}
                      style={{ maxWidth: 220, overflowWrap: "anywhere" }}
                    >
                      {truncate(item.reason, 40)}
                    </td>
                    <td>
                      {json ? (
                        <details>
                          <summary style={{ cursor: "pointer" }}>보기</summary>
                          <pre
                            style={{
                              margin: "6px 0 0",
                              fontSize: 11,
                              whiteSpace: "pre-wrap",
                              wordBreak: "break-all",
                            }}
                          >
                            {json}
                          </pre>
                        </details>
                      ) : (
                        dash(null)
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
