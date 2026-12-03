import type { WorkRow } from "../components/WorkTable";
import type { EventRow } from "../components/EventStream";

export const MOCK_AGENTS = [
  { id: "claude-code", name: "Claude Code", model: "claude-sonnet-4.5", progress: 82, status: "running" },
  { id: "codex", name: "Codex", model: "gpt-5-codex", progress: 67, status: "running" },
  { id: "opencode", name: "OpenCode", model: "opencode-1.1", progress: null, status: "planning" },
  { id: "devin", name: "Devin", model: "devin-2", progress: 91, status: "running" },
  { id: "local-qwen", name: "Local Qwen", model: "qwen3.8-27b", progress: null, status: "waiting" },
];

export const MOCK_WORK: WorkRow[] = [
  { id: "TASK-1042", label: "MCP 서버 연결 설정", agent: "Coder", stage: "설정 파일 적용", status: "running", progress: 72, elapsed: "00:18:49" },
  { id: "TASK-1043", label: "Skill 중복·충돌 검사", agent: "Research", stage: "의존성 분석", status: "running", progress: 58, elapsed: "00:12:17" },
  { id: "TASK-1044", label: "README 한국어 요약", agent: "Planner", stage: "요약 완료", status: "end", progress: 100, elapsed: "00:09:32" },
  { id: "TASK-1045", label: "통합 테스트 실행", agent: "Tester", stage: "테스트 준비", status: "start", progress: 20, elapsed: "00:06:14" },
  { id: "TASK-1046", label: "설치 계획 승인 검증", agent: "Reviewer", stage: "승인 해시 대조", status: "running", progress: 44, elapsed: "00:05:08" },
];

export const MOCK_EVENTS: EventRow[] = [
  { id: "1", time: "12:27:14", level: "INFO", agent: "Main", message: "세션 #S-8F3A21 실행 시작" },
  { id: "2", time: "12:27:16", level: "PLAN", agent: "Planner", message: "작업 계획 수립 완료 (6개 단계)" },
  { id: "3", time: "12:27:20", level: "LLM", agent: "Claude", message: "LLM 호출 전송 (model: claude-sonnet-4.5, 8.2K tokens)" },
  { id: "4", time: "12:27:33", level: "TOOL", agent: "MCP", message: "도구 실행 file.read (path: /project/README.md)" },
  { id: "5", time: "12:27:36", level: "WARN", agent: "Security", message: "민감 정보 접근 시도 감지 (정책: 읽기 허용)" },
  { id: "6", time: "12:27:41", level: "OK", agent: "Coder", message: "코드 생성 완료 (3개 파일, 412 lines)" },
];
