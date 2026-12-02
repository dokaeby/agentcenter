import { useApi, type MachineList, type OperationList } from "./hooks";
import { MOCK_KPI } from "./mock";

/** operation.status 중 '실행 중'으로 간주하는 상태 — services/operations.py OPERATION_STATUSES 기준. */
const ACTIVE_OP_STATUSES = new Set([
  "planned",
  "scanning",
  "awaiting_approval",
  "applying",
  "verifying",
  "rollback_pending",
]);

export interface DashboardMetrics {
  /** 활성 에이전트 수 — GET /api/v1/machines 개수 (fetch 실패 시에만 목업 24) */
  agentCount: number;
  /** 실행 중 세션 수 — GET /api/v1/operations 활성 상태 개수 (동일 폴백) */
  sessionCount: number;
}

/** 대시보드 공통 지표 — KPI 카드와 섹션 헤더 카운트가 같은 값을 쓰도록 한 곳에서 계산.
 *  목업 폴백은 fetch 실패(미인증·네트워크)시에만 적용한다 — API가 정상 응답으로
 *  빈 목록을 주면 실제 0을 표시해 관제 지표가 실측처럼 위장되지 않게 한다. */
export function useDashboardMetrics(): DashboardMetrics {
  const machines = useApi<MachineList>("/api/v1/machines?limit=200", 15000);
  const operations = useApi<OperationList>("/api/v1/operations?limit=200", 15000);

  const agentCount =
    machines.error || !machines.data ? MOCK_KPI.agents : machines.data.items.length;

  const runningOps =
    operations.error || !operations.data
      ? MOCK_KPI.sessions
      : operations.data.items.filter((op) => ACTIVE_OP_STATUSES.has(op.status)).length;

  return { agentCount, sessionCount: runningOps };
}
