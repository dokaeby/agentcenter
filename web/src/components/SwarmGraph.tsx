import type { Run } from "../api/metrics";
import { Icon } from "./icons";

const nodes = [
  { x: 53, y: 10, w: 116, name: "Planner", detail: "계획 수립", tone: "purple", icon: "search" },
  { x: 247, y: 10, w: 110, name: "Research", detail: "정보 조사", tone: "blue", icon: "search" },
  { x: 375, y: 36, w: 98, name: "Coder", detail: "코드 생성", tone: "amber", icon: "code" },
  { x: 375, y: 119, w: 103, name: "Tester", detail: "테스트 실행", tone: "green", icon: "ring" },
  { x: 309, y: 186, w: 119, name: "Security", detail: "보안 검사", tone: "purple", icon: "shield" },
  { x: 162, y: 186, w: 113, name: "Reviewer", detail: "결과 검토", tone: "purple", icon: "check" },
  { x: 12, y: 186, w: 121, name: "Tool / MCP", detail: "외부 도구", tone: "blue", icon: "layers" },
] as const;
const edges = [
  "M105 108H145", "M193 64Q188 43 171 34", "M230 64Q233 44 247 34",
  "M277 96C340 101 319 61 371 56", "M278 113C342 110 328 140 371 139",
  "M266 136Q319 148 326 182", "M213 155V182", "M156 136Q90 145 81 181",
  "M424 80V115",
];

export default function SwarmGraph({ demo, run }: { demo: boolean; run?: Run }) {
  return <div className="swarm-wrap">
    <svg className={`swarm-svg ${demo ? "" : "topology"}`} viewBox="0 0 482 235" role="img"
      aria-label={demo ? "목업 에이전트 실행 그래프" : "워크플로 구성도"}>
      <defs><marker id="arrowhead" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto-start-reverse">
        <path d="M0 0L6 3 0 6Z" fill="#00d9ed" />
      </marker></defs>
      {edges.map((edge) => <path key={edge} className="swarm-edge" d={edge} markerEnd="url(#arrowhead)" />)}
      <g className="swarm-node green"><rect x="4" y="90" width="99" height="33" rx="9" /><text x="31" y="111">사용자 요청</text>
        <g transform="translate(11 97)"><Icon name="user" size={18} /></g></g>
      {nodes.map((node) => <g key={node.name} className={`swarm-node ${node.tone}`} transform={`translate(${node.x} ${node.y})`}>
        <rect width={node.w} height="38" rx="10" />
        <g transform="translate(11 8)"><Icon name={node.icon} size={22} /></g>
        <text x="43" y="15">{node.name}</text><text className="node-detail" x="41" y="30">{node.detail}</text>
        {demo && <circle cx={node.w - 7} cy="0" r="4.5" fill="#00e598" />}
      </g>)}
      <g className="swarm-center">
        <ellipse cx="211" cy="109" rx="64" ry="45" />
        <g transform="translate(193 73)"><Icon name="robot" size={36} /></g>
        <text x="211" y="119" textAnchor="middle">Main Agent</text><text x="211" y="135" textAnchor="middle">(Orchestrator)</text>
      </g>
    </svg>
    {!demo && <p className="graph-caption">워크플로 구성도 · {run ? `최근 실행 ${run.client_name || run.external_run_id || run.id}` : "관측된 실행 없음"}</p>}
  </div>;
}
