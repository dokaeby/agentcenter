/**
 * 목업 폴백 데이터 — API 미구현 지표(LLM 요청수/토큰/비용/모델 비중/RPS·TPS,
 * 에이전트 스웜·실시간 상태 카드, 실행 파이프라인)는 docs/관제센터3.png
 * 목업 값을 그대로 사용한다. API가 실패하거나 목록이 비어 있을 때도
 * 이 값으로 폴백해 목업과 동일한 화면을 유지한다.
 */

export interface KpiData {
  agents: number;
  agentsDelta: string;
  sessions: number;
  sessionsDelta: string;
  llmRequests: string;
  llmRequestsDelta: string;
  tokens: string;
  tokensDelta: string;
}

export interface SwarmNodeData {
  id: string;
  name: string;
  model: string;
  progress: number; // 0-100
  status: "running" | "planning" | "waiting";
}

export interface AgentCardData {
  id: string;
  name: string;
  model: string;
  session: string;
  progress: number;
  status: "running" | "planning" | "waiting" | "idle";
  tasks: string;
}

export interface ThroughputSeries {
  labels: string[];
  rps: number[];
  tps: number[];
  max: number;
}

export interface ModelShare {
  name: string;
  pct: number;
  color: string;
}

export interface CostSeries {
  labels: string[];
  values: number[]; // USD
  current: string;
}

export interface PipelineStep {
  id: string;
  label: string;
  state: "done" | "active" | "pending";
}

export interface StreamEvent {
  id: string;
  time: string;
  level: "INFO" | "WARN" | "ERROR";
  agent: string;
  message: string;
}

export const MOCK_KPI: KpiData = {
  agents: 24,
  agentsDelta: "+12.5%",
  sessions: 18,
  sessionsDelta: "+8.3%",
  llmRequests: "12,847",
  llmRequestsDelta: "+15.2%",
  tokens: "24.6M",
  tokensDelta: "+18.7%",
};

export const MOCK_SWARM_NODES: SwarmNodeData[] = [
  { id: "planner", name: "Planner", model: "claude-sonnet-4.5", progress: 82, status: "running" },
  { id: "research", name: "Research", model: "gpt-5-codex", progress: 67, status: "running" },
  { id: "coder", name: "Coder", model: "devin-2", progress: 91, status: "running" },
  { id: "tester", name: "Tester", model: "opencode-1.1", progress: 45, status: "planning" },
  { id: "reviewer", name: "Reviewer", model: "claude-sonnet-4.5", progress: 73, status: "running" },
  { id: "security", name: "Security", model: "qwen3.8-27b", progress: 58, status: "planning" },
  { id: "tool", name: "Tool/MCP", model: "gpt-5-codex", progress: 34, status: "waiting" },
];

export const MOCK_AGENTS: AgentCardData[] = [
  {
    id: "claude-code",
    name: "Claude Code",
    model: "claude-sonnet-4.5",
    session: "#S-8F3A21",
    progress: 82,
    status: "running",
    tasks: "리팩터링 · 코드 리뷰",
  },
  {
    id: "codex",
    name: "Codex",
    model: "gpt-5-codex",
    session: "#S-8F3A19",
    progress: 67,
    status: "running",
    tasks: "테스트 생성 · 디버깅",
  },
  {
    id: "opencode",
    name: "OpenCode",
    model: "opencode-1.1",
    session: "#S-8F3A0C",
    progress: 45,
    status: "planning",
    tasks: "계획 수립 · 스펙 분석",
  },
  {
    id: "devin",
    name: "Devin",
    model: "devin-2",
    session: "#S-8F39F7",
    progress: 91,
    status: "running",
    tasks: "PR 생성 · CI 모니터링",
  },
  {
    id: "local-owen",
    name: "Local Owen",
    model: "qwen3.8-27b",
    session: "#S-8F39E2",
    progress: 58,
    status: "planning",
    tasks: "보안 스캔 · 정적 분석",
  },
];

// LLM 요청수/토큰/비용/RPS·TPS·모델 비중 — API 미구현 지표, 목업 값.
export const MOCK_THROUGHPUT: ThroughputSeries = {
  labels: ["00", "02", "04", "06", "08", "10", "12", "14", "16", "18", "20", "22"],
  rps: [42, 38, 30, 26, 24, 30, 48, 72, 96, 88, 74, 58],
  tps: [1.8, 1.6, 1.3, 1.1, 1.0, 1.4, 2.2, 3.4, 4.6, 4.2, 3.5, 2.7],
  max: 120,
};

export const MOCK_MODEL_SHARE: ModelShare[] = [
  { name: "Claude", pct: 41.2, color: "#00e5ff" },
  { name: "GPT", pct: 28.6, color: "#7b5cff" },
  { name: "Qwen", pct: 18.4, color: "#8a5cf6" },
  { name: "Gemini", pct: 7.1, color: "#00d68f" },
  { name: "기타", pct: 4.7, color: "#3d5a73" },
];

// 비용 추이 — API 미구현 지표, 목업 값 (11/22~11/28).
export const MOCK_COST: CostSeries = {
  labels: ["11/22", "11/23", "11/24", "11/25", "11/26", "11/27", "11/28"],
  values: [12.4, 14.1, 11.8, 15.6, 17.2, 16.4, 18.42],
  current: "$18.42",
};

export const MOCK_PIPELINE: { session: string; steps: PipelineStep[] } = {
  session: "#S-8F3A21",
  steps: [
    { id: "receive", label: "요청 수신", state: "done" },
    { id: "plan", label: "계획 수립", state: "done" },
    { id: "llm", label: "LLM 호출", state: "done" },
    { id: "tool", label: "도구 실행", state: "active" },
    { id: "verify", label: "결과 검증", state: "pending" },
    { id: "security", label: "보안 검사", state: "pending" },
    { id: "output", label: "최종 출력", state: "pending" },
  ],
};

// 실시간 이벤트 스트림 — API 미구현 시 목업 값. 실제 데이터는
// GET /api/v1/audit-logs가 있으면 hooks에서 우선 사용한다.
export const MOCK_EVENTS: StreamEvent[] = [
  { id: "e1", time: "14:32:07", level: "INFO", agent: "Coder", message: "파일 생성 완료: src/api/client.ts" },
  { id: "e2", time: "14:31:58", level: "INFO", agent: "Planner", message: "작업 분해 완료 — 7개 단계 계획 수립" },
  { id: "e3", time: "14:31:41", level: "WARN", agent: "Security", message: "외부 네트워크 호출 감지 — 검토 필요" },
  { id: "e4", time: "14:31:22", level: "INFO", agent: "Tester", message: "테스트 42개 실행 — 41 통과 / 1 실패" },
  { id: "e5", time: "14:30:57", level: "INFO", agent: "Reviewer", message: "코드 리뷰 코멘트 3건 등록" },
  { id: "e6", time: "14:30:31", level: "INFO", agent: "Tool/MCP", message: "MCP 서버 연결 완료 — 12개 도구 사용 가능" },
  { id: "e7", time: "14:30:08", level: "WARN", agent: "Research", message: "레이트 리밋 접근 — 재시도 예약 (30s)" },
  { id: "e8", time: "14:29:44", level: "INFO", agent: "Main Agent", message: "세션 #S-8F3A21 워크플로 시작" },
];
