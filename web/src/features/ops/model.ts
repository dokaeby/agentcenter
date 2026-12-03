import { apiErrorInfo } from "../../api/client";
import type { Approval } from "../../api/types";

/** OperationsPage 순수 로직 — 상태/액션 라벨·톤 매핑, 전이 게이트,
 *  승인 필터, 에러 문구 매핑. */

export const OPERATION_STATUSES = [
  "planned",
  "scanning",
  "awaiting_approval",
  "applying",
  "verifying",
  "completed",
  "blocked",
  "failed",
  "rollback_pending",
  "rolled_back",
  "partial",
  "cancelled",
] as const;

export const STATUS_LABELS: Record<string, string> = {
  planned: "계획됨",
  scanning: "검사 중",
  awaiting_approval: "승인 대기",
  applying: "적용 중",
  verifying: "검증 중",
  completed: "완료",
  blocked: "차단됨",
  failed: "실패",
  rollback_pending: "롤백 대기",
  rolled_back: "롤백됨",
  partial: "부분 적용",
  cancelled: "취소됨",
};

export const ACTION_LABELS: Record<string, string> = {
  install: "설치",
  remove: "제거",
  enable: "활성화",
  disable: "비활성화",
  disconnect: "연결 해제",
  merge_apply: "병합 적용",
};

export const ACTIONS = Object.keys(ACTION_LABELS);

/** 상태 → 기존 pill 톤 (RunsPage 규칙 준용: terminal=보라 end, 실패=planning). */
export function statusPillClass(status: string): string {
  switch (status) {
    case "scanning":
    case "applying":
    case "verifying":
      return "running";
    case "awaiting_approval":
    case "rollback_pending":
      return "waiting";
    case "planned":
      return "start";
    case "blocked":
    case "partial":
      return "stale";
    case "failed":
      return "planning";
    case "completed":
    case "rolled_back":
    case "cancelled":
      return "end";
    default:
      return "";
  }
}

export function decisionPillClass(decision: string): string {
  if (decision === "approved") return "online";
  if (decision === "pending") return "waiting";
  return "stale";
}

// OPERATION_TRANSITIONS(services/operations.py)에서 파생한 클라이언트 측
// 게이트 — 서버가 최종 판정하므로 여기서는 '분명히 불가'한 버튼만 숨긴다.
export const CANCELLABLE = new Set([
  "planned",
  "scanning",
  "awaiting_approval",
  "applying",
  "verifying",
]);
export const RETRYABLE = new Set(["failed", "partial", "cancelled", "blocked"]);
export const TERMINAL = new Set(["completed", "rolled_back"]);

export function pendingApprovals(approvals: Approval[]): Approval[] {
  return approvals.filter((a) => a.decision === "pending");
}

export function findApprovedApply(approvals: Approval[]): Approval | undefined {
  return approvals.find(
    (a) => a.purpose === "apply" && a.decision === "approved",
  );
}

export function canApplyOperation(
  status: string,
  approvals: Approval[],
  version: number | null | undefined,
): boolean {
  return (
    status === "awaiting_approval" &&
    findApprovedApply(approvals) != null &&
    version != null
  );
}

export function actionErrorMessage(err: unknown) {
  return apiErrorInfo(err, {
    conflict: "작업 상태가 변경되었거나 전제 조건이 충족되지 않습니다. 최신 상태를 다시 불러옵니다.",
    forbidden: "이 작업을 수행할 권한이 없습니다. operator 역할이 필요합니다.",
    auth: "세션이 만료되었습니다. 다시 로그인하세요.",
    invalid: "요청 형식이 올바르지 않습니다(422).",
    notFound: "작업을 찾을 수 없습니다(404).",
    fallback: "요청을 처리하지 못했습니다. 잠시 후 다시 시도하세요.",
  });
}
