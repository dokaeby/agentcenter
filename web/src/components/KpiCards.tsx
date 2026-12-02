import { useDashboardMetrics } from "../api/metrics";
import { MOCK_KPI } from "../api/mock";

interface KpiItem {
  label: string;
  value: string;
  delta: string;
  sub: string;
}

/**
 * KPI 4카드.
 * - 활성 에이전트: GET /api/v1/machines 개수
 * - 실행 중 세션: GET /api/v1/operations 중 활성 상태 개수
 * - LLM 요청수/토큰: API 미구현 지표 → 목업 값
 * (지표 계산은 api/metrics.ts — 실패/빈 데이터 시 목업 폴백)
 */
export default function KpiCards() {
  const { agentCount, sessionCount } = useDashboardMetrics();

  const items: KpiItem[] = [
    {
      label: "활성 에이전트",
      value: String(agentCount),
      delta: MOCK_KPI.agentsDelta,
      sub: "온라인 머신/커넥터",
    },
    {
      label: "실행 중 세션",
      value: String(sessionCount),
      delta: MOCK_KPI.sessionsDelta,
      sub: "running 작업/오퍼레이션",
    },
    {
      label: "LLM 요청수",
      value: MOCK_KPI.llmRequests,
      delta: MOCK_KPI.llmRequestsDelta,
      sub: "지난 24시간",
    },
    {
      label: "토큰 사용량",
      value: MOCK_KPI.tokens,
      delta: MOCK_KPI.tokensDelta,
      sub: "입력 + 출력 합계",
    },
  ];

  return (
    <section className="kpi-grid" aria-label="핵심 지표">
      {items.map((k) => (
        <div className="kpi-card" key={k.label}>
          <div className="kpi-label">{k.label}</div>
          <div className="kpi-value num">{k.value}</div>
          <div className="kpi-foot">
            <span className="delta">▲ {k.delta}</span>
            <span>{k.sub}</span>
          </div>
        </div>
      ))}
    </section>
  );
}
