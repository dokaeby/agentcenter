import { MOCK_AGENTS, type AgentCardData } from "../api/mock";

const STATUS_LABEL: Record<AgentCardData["status"], string> = {
  running: "실행중",
  planning: "계획중",
  waiting: "대기중",
  idle: "대기",
};

const AVATAR_CLASS: Record<AgentCardData["status"], string> = {
  running: "",
  planning: "p",
  waiting: "a",
  idle: "g",
};

/**
 * 에이전트 실시간 상태 — 목업의 5개 에이전트 카드 (컴팩트 단일 행).
 * agentcenter에 LLM 에이전트 도메인이 없으므로 카드 데이터는 mock.ts 유지.
 */
export default function AgentStatus() {
  return (
    <div className="agent-list">
      {MOCK_AGENTS.map((a) => (
        <article className="agent-card" key={a.id} title={`${a.tasks} · ${a.session}`}>
          <span className={`agent-avatar ${AVATAR_CLASS[a.status]}`} aria-hidden="true">
            {a.name.slice(0, 1)}
          </span>
          <div className="agent-info">
            <div className="agent-name">{a.name}</div>
            <div className="agent-model">
              {a.model} · {a.session}
            </div>
          </div>
          <div className="agent-bar-wrap">
            <div className={`agent-bar ${a.status === "planning" ? "planning" : ""}`}>
              <i style={{ width: `${a.progress}%` }} />
            </div>
            <span className="agent-progress-num num">{a.progress}%</span>
          </div>
          <span className={`pill ${a.status}`}>{STATUS_LABEL[a.status]}</span>
        </article>
      ))}
      <div className="agent-more">외 19개 에이전트 정상 작동 중</div>
    </div>
  );
}
