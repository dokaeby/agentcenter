/** ApprovalsPage 전용 API 경로 빌더.
 *  타입(Approval/OperationDetail/OperationListItem)은 api/types.ts 공유본을 사용. */

export const APPROVALS_POLL_MS = 15000;
export const OPS_LIMIT = 25;
export const RUNS_LIMIT = 50;
/** 목록 카드의 상세는 목록보다 느리게 폴링한다. */
export const OPERATION_DETAIL_POLL_MS = APPROVALS_POLL_MS * 4;

export const approvalsApi = {
  /** _r은 결정 후 즉시 재조회를 위한 더미 파라미터 — 서버는 알 수 없는
   *  쿼리 파라미터를 무시한다. */
  opsAwaitingApproval(tick: number): string {
    return `/api/v1/operations?status=awaiting_approval&limit=${OPS_LIMIT}&_r=${tick}`;
  },
  /** 롤백 준비(prepare)가 만든 purpose=rollback pending 승인도 같은
   *  결정 엔드포인트로 처리한다 — rollback_pending 작업을 함께 조회하지
   *  않으면 롤백 승인이 어느 화면에서도 결정될 수 없다. */
  opsRollbackPending(tick: number): string {
    return `/api/v1/operations?status=rollback_pending&limit=${OPS_LIMIT}&_r=${tick}`;
  },
  waitingApprovalRuns(): string {
    return `/api/v1/runs?status=waiting_approval&limit=${RUNS_LIMIT}`;
  },
  operationDetail(id: string, tick: number): string {
    return `/api/v1/operations/${encodeURIComponent(id)}?_r=${tick}`;
  },
  decision(approvalId: string): string {
    return `/api/v1/approvals/${encodeURIComponent(approvalId)}/decisions`;
  },
  approvalRequest(operationId: string): string {
    return `/api/v1/operations/${encodeURIComponent(operationId)}/approval-requests`;
  },
};
