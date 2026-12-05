import type { Agent, Run } from "../api/metrics";
import { labelMap, t } from "../i18n";
import { Icon } from "./icons";

// [x, y, w, 고유명, 라벨 키, 톤, 아이콘] — 실제 에이전트가 있으면 이 슬롯에
// 이름·상태를 채우고, 없으면 단계 자리로 남긴다(레이아웃 원복).
const nodes = [
  { x: 53, y: 10, w: 116, name: "Planner", detailKey: "swarm.node1", tone: "purple", icon: "search" },
  { x: 247, y: 10, w: 110, name: "Research", detailKey: "swarm.node2", tone: "blue", icon: "search" },
  { x: 375, y: 36, w: 98, name: "Coder", detailKey: "swarm.node3", tone: "amber", icon: "code" },
  { x: 375, y: 119, w: 103, name: "Tester", detailKey: "swarm.node4", tone: "green", icon: "ring" },
  { x: 309, y: 186, w: 119, name: "Security", detailKey: "swarm.node5", tone: "purple", icon: "shield" },
  { x: 162, y: 186, w: 113, name: "Reviewer", detailKey: "swarm.node6", tone: "purple", icon: "check" },
  { x: 12, y: 186, w: 121, name: "Tool / MCP", detailKey: "swarm.node7", tone: "blue", icon: "layers" },
] as const;
const edges = [
  "M105 108H145", "M193 64Q188 43 171 34", "M230 64Q233 44 247 34",
  "M277 96C340 101 319 61 371 56", "M278 113C342 110 328 140 371 139",
  "M266 136Q319 148 326 182", "M213 155V182", "M156 136Q90 145 81 181",
  "M424 80V115",
];

const statusLabels: Record<string, string> = labelMap(
  ["running", "planning", "waiting", "idle", "online", "offline", "stale", "unregistered"] as const,
  "agentStatus",
);

function slotLabel(agent: Agent): string {
  const name = agent.display_name || agent.client_name || agent.id;
  return name.length > 12 ? `${name.slice(0, 11)}…` : name;
}

export default function SwarmGraph({ agents, run }: { agents: Agent[]; run?: Run }) {
  return <div className="swarm-wrap">
    <svg className="swarm-svg topology" viewBox="0 0 482 235" role="img"
      aria-label={t("swarm.ariaReal")}>
      <defs><marker id="arrowhead" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto-start-reverse">
        <path d="M0 0L6 3 0 6Z" fill="#00d9ed" />
      </marker></defs>
      {edges.map((edge) => <path key={edge} className="swarm-edge" d={edge} markerEnd="url(#arrowhead)" />)}
      <g className="swarm-node green"><rect x="4" y="90" width="99" height="33" rx="9" /><text x="31" y="111">{t("swarm.userRequest")}</text>
        <g transform="translate(11 97)"><Icon name="user" size={18} /></g></g>
      {nodes.map((node, index) => {
        const agent = agents[index];
        const tone = agent ? (agent.connection_state === "online" ? "green" : "") : node.tone;
        const name = agent ? slotLabel(agent) : node.name;
        const detail = agent
          ? statusLabels[agent.reported_work_status ?? agent.connection_state] ?? agent.connection_state
          : t("swarm.unobserved");
        return <g key={node.name} className={`swarm-node ${tone}`} transform={`translate(${node.x} ${node.y})`}>
          <rect width={node.w} height="38" rx="10" />
          <g transform="translate(11 8)"><Icon name={node.icon} size={22} /></g>
          <text x="43" y="15">{name}</text><text className="node-detail" x="41" y="30">{detail}</text>
        </g>;
      })}
      <g className="swarm-center">
        <ellipse cx="211" cy="109" rx="64" ry="45" />
        <g transform="translate(193 73)"><Icon name="robot" size={36} /></g>
        <text x="211" y="119" textAnchor="middle">Main Agent</text><text x="211" y="135" textAnchor="middle">(Orchestrator)</text>
      </g>
    </svg>
    <p className="graph-caption">{t("swarm.caption")}{run ? t("swarm.recentRun", { id: run.client_name || run.external_run_id || run.id }) : t("swarm.noRun")}</p>
  </div>;
}
