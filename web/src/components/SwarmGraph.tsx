import type { Agent, Run } from "../api/metrics";
import { labelMap, t } from "../i18n";
import { Icon } from "./icons";

/** 한 화면에 그릴 최대 노드 수 — 나머지는 캡션에 +N으로 표시. */
export const SWARM_MAX_NODES = 6;
const CENTER = { x: 241, y: 117 };
const RADIUS = { x: 170, y: 92 };

/** n개 노드를 중심 둘레에 고르게 배치 — 순수 계산(테스트 대상). */
export function swarmLayout(count: number): { x: number; y: number }[] {
  return Array.from({ length: Math.max(0, count) }, (_, i) => {
    const angle = -Math.PI / 2 + (i * 2 * Math.PI) / count;
    return {
      x: CENTER.x + RADIUS.x * Math.cos(angle),
      y: CENTER.y + RADIUS.y * Math.sin(angle),
    };
  });
}

const statusLabels: Record<string, string> = labelMap(
  ["running", "planning", "waiting", "idle", "online", "offline", "stale", "unregistered"] as const,
  "agentStatus",
);

function agentName(agent: Agent): string {
  const name = agent.display_name || agent.client_name || agent.id;
  return name.length > 10 ? `${name.slice(0, 9)}…` : name;
}

function agentTone(agent: Agent): string {
  if (agent.connection_state !== "online") return "";
  if (agent.reported_work_status === "waiting" || agent.reported_work_status === "planning") return "amber";
  return "green";
}

/** 에이전트 스웜 — 실제 관측된 에이전트만 노드로 그린다.
 *  예전의 Planner/Research/Coder/Tester/Security 고정 토폴로지는 실제
 *  실행 데이터가 아니어서 제거했다. 엣지는 "에이전트 → 관제센터" 연결
 *  상태(connection_state)를 나타낸다. */
export default function SwarmGraph({ agents, run, hasMore = false }: { agents: Agent[]; run?: Run; hasMore?: boolean }) {
  const nodes = agents.slice(0, SWARM_MAX_NODES);
  const points = swarmLayout(nodes.length);
  // 첫 페이지만 받았으면 전체 수를 단정하지 않고 "N+"로 표시한다.
  const extra = hasMore ? 0 : agents.length - nodes.length;
  return <div className="swarm-wrap">
    <svg className="swarm-svg topology" viewBox="0 0 482 235" role="img"
      aria-label={t("swarm.ariaReal")}>
      {points.map((p, i) => nodes[i].connection_state === "online"
        ? <line key={`e${i}`} className="swarm-edge" x1={CENTER.x} y1={CENTER.y} x2={p.x} y2={p.y} />
        : null)}
      <g className="swarm-center">
        <ellipse cx={CENTER.x} cy={CENTER.y} rx="64" ry="45" />
        <g transform={`translate(${CENTER.x - 18} ${CENTER.y - 36})`}><Icon name="robot" size={36} /></g>
        <text x={CENTER.x} y={CENTER.y + 10} textAnchor="middle">{t("swarm.center")}</text>
        <text x={CENTER.x} y={CENTER.y + 26} textAnchor="middle">{t("swarm.agentCount", { n: hasMore ? `${agents.length}+` : agents.length })}</text>
      </g>
      {nodes.length === 0
        ? <text x={CENTER.x} y={CENTER.y + 70} textAnchor="middle" className="node-detail">{t("swarm.noAgents")}</text>
        : nodes.map((agent, i) => {
          const p = points[i];
          const status = agent.connection_state === "online" && agent.reported_work_status
            ? agent.reported_work_status : agent.connection_state;
          return <g key={agent.id} className={`swarm-node ${agentTone(agent)}`} transform={`translate(${p.x - 55} ${p.y - 19})`}>
            <rect width="110" height="38" rx="10" />
            <g transform="translate(9 8)"><Icon name="robot" size={22} /></g>
            <text className="node-name" x="33" y="15">{agentName(agent)}</text>
            <text className="node-detail" x="35" y="30">{statusLabels[status] ?? status}</text>
          </g>;
        })}
    </svg>
    <p className="graph-caption">
      {t("swarm.caption")}{run ? t("swarm.recentRun", { id: run.client_name || run.external_run_id || run.id }) : t("swarm.noRun")}
      {extra > 0 ? ` · ${t("swarm.moreAgents", { n: extra })}` : ""}
    </p>
  </div>;
}
