import { apiErrorInfo } from "../../api/client";
import type { Approval, OperationListItem } from "../../api/types";

/** ApprovalsPage 순수 로직 — 승인 만료 판정, 승인 분할, 에러 문구 매핑. */

export const ACTION_LABEL: Record<string, string> = {
  apply: "적용",
  rollback: "롤백",
};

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
    conflict: "계획이 변경되었거나 이미 결정된 승인입니다. 최신 상태를 다시 불러옵니다.",
    forbidden: "승인 권한이 없습니다. approver 역할이 필요합니다.",
    auth: "세션이 만료되었습니다. 다시 로그인하세요.",
    invalid: "요청 형식이 올바르지 않습니다(422).",
    fallback: "결정 요청을 처리하지 못했습니다. 잠시 후 다시 시도하세요.",
  });
}
