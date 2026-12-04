import { apiErrorInfo } from "../../api/client";
import { labelMap, t } from "../../i18n";
import type { Approval, OperationListItem } from "../../api/types";

/** ApprovalsPage 순수 로직 — 승인 만료 판정, 승인 분할, 에러 문구 매핑. */

export const ACTION_LABEL: Record<string, string> = labelMap(
  ["apply", "rollback"] as const,
  "approvals.action",
);

export function approvalExpired(a: Approval): boolean {
  if (!a.expires_at) return false;
  const ts = Date.parse(a.expires_at);
  return !Number.isNaN(ts) && ts <= Date.now();
}

export function scopeTargetCount(a: Approval): number | null {
  const targets = a.scope_snapshot?.targets;
  return Array.isArray(targets) ? targets.length : null;
}

/** awaiting_approval + rollback_pending 두 목록을 id 기준으로 중복 제거해 합친다. */
export function mergeOperations(
  ops: OperationListItem[],
  rollbackOps: OperationListItem[],
): OperationListItem[] {
  const seen = new Set<string>();
  return [...ops, ...rollbackOps]
    .filter((op) => (seen.has(op.id) ? false : (seen.add(op.id), true)));
}

export interface ApprovalPartition {
  pending: Approval[];
  actionable: Approval[];
  expiredPending: Approval[];
  decided: Approval[];
}

export function partitionApprovals(approvals: Approval[]): ApprovalPartition {
  const pending = approvals.filter((a) => a.decision === "pending");
  return {
    pending,
    actionable: pending.filter((a) => !approvalExpired(a)),
    expiredPending: pending.filter((a) => approvalExpired(a)),
    decided: approvals.filter((a) => a.decision !== "pending"),
  };
}

export function decisionErrorMessage(err: unknown) {
  return apiErrorInfo(err, {
    conflict: t("approvals.err.conflict"),
    forbidden: t("approvals.err.forbidden"),
    auth: t("approvals.err.auth"),
    invalid: t("approvals.err.invalid"),
    fallback: t("approvals.err.fallback"),
  });
}
