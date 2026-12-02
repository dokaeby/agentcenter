import { MOCK_SWARM_NODES, type SwarmNodeData } from "../api/mock";
import { ArrowRightIcon } from "./icons";

/**
 * 에이전트 스웜 — 실시간 실행 그래프.
 * 중앙 Main Agent(Orchestrator) 노드에서 Planner→Research→Coder→Tester→
 * Reviewer→Security→Tool/MCP 노드로 SVG 엣지+노드 카드로 연결.
 * LLM 모델명·역할은 agentcenter 도메인에 없는 목업 개념 — mock.ts 값 유지.
 * 목업(1671×941) 한 화면에 맞추기 위해 컴팩트 viewBox 사용.
 */

const VB_W = 900;
const VB_H = 180;
const CX = 450;
const CY = 94;

interface NodePos {
  x: number; // 중심 x
  y: number; // 중심 y
  w: number;
  h: number;
}

const NODE_W = 108;
const NODE_H = 40;
const CENTER_W = 148;
const CENTER_H = 56;

const STATUS_LABEL: Record<SwarmNodeData["status"], string> = {
  running: "실행중",
  planning: "계획중",
  waiting: "대기중",
};

// 목업 배치 — 시계 방향 위쪽부터 (컴팩트)
const POSITIONS: Record<string, NodePos> = {
  planner: { x: 185, y: 34, w: NODE_W, h: NODE_H },
  research: { x: 715, y: 34, w: NODE_W, h: NODE_H },
  coder: { x: 815, y: 94, w: NODE_W, h: NODE_H },
  tester: { x: 715, y: 150, w: NODE_W, h: NODE_H },
  reviewer: { x: 185, y: 150, w: NODE_W, h: NODE_H },
  security: { x: 85, y: 94, w: NODE_W, h: NODE_H },
  tool: { x: 450, y: 160, w: NODE_W, h: NODE_H },
};

function edgePath(from: NodePos, to: NodePos, bend: number): string {
  const fx = from.x;
  const fy = from.y;
  const tx = to.x;
  const ty = to.y;
  const dx = tx - fx;
  const dy = ty - fy;
  const len = Math.hypot(dx, dy) || 1;
  const sx = fx + (dx / len) * (from.w / 2 + 6);
  const sy = fy + (dy / len) * (from.h / 2 + 6);
  const ex = tx - (dx / len) * (to.w / 2 + 8);
  const ey = ty - (dy / len) * (to.h / 2 + 8);
  const mx = (sx + ex) / 2;
  const my = (sy + ey) / 2;
  const px = -(dy / len) * bend;
  const py = (dx / len) * bend;
  return `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${(mx + px).toFixed(1)} ${(my + py).toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`;
}

function SwarmNode({ node, pos }: { node: SwarmNodeData; pos: NodePos }) {
  const left = pos.x - pos.w / 2;
  const top = pos.y - pos.h / 2;
  const barW = pos.w - 26;
  return (
    <g className={`node-card ${node.status}`}>
      <rect className="node-rect" x={left} y={top} width={pos.w} height={pos.h} rx={8} />
      <text className="node-name" x={left + 10} y={top + 16}>
        {node.name}
      </text>
      <text
        className={`status-badge status-${node.status}`}
        x={left + pos.w - 9}
        y={top + 15}
        textAnchor="end"
      >
        {STATUS_LABEL[node.status]}
      </text>
      <text className="node-model" x={left + 10} y={top + 27}>
        {node.model}
      </text>
      <rect
        className="node-progress-track"
        x={left + 10}
        y={top + 31}
        width={barW}
        height={4}
        rx={2}
      />
      <rect
        className="node-progress-fill"
        x={left + 10}
        y={top + 31}
        width={(barW * node.progress) / 100}
        height={4}
        rx={2}
      />
      <text
        className="node-progress-text"
        x={left + pos.w - 9}
        y={top + 35}
        textAnchor="end"
      >
        {node.progress}%
      </text>
    </g>
  );
}

export default function SwarmGraph() {
  const center: NodePos = { x: CX, y: CY, w: CENTER_W, h: CENTER_H };
  return (
    <div className="swarm-wrap">
      <svg
        className="swarm-svg"
        viewBox={`0 0 ${VB_W} ${VB_H}`}
        role="img"
        aria-label="에이전트 스웜 실시간 실행 그래프"
      >
        <defs>
          <linearGradient id="edgeGrad" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#0080a0" stopOpacity="0.9" />
            <stop offset="100%" stopColor="#00e5ff" stopOpacity="0.9" />
          </linearGradient>
          <radialGradient id="centerGlow" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#00e5ff" stopOpacity="0.25" />
            <stop offset="100%" stopColor="#00e5ff" stopOpacity="0" />
          </radialGradient>
        </defs>

        <circle cx={CX} cy={CY} r={92} fill="url(#centerGlow)" />

        {MOCK_SWARM_NODES.map((n, i) => {
          const pos = POSITIONS[n.id];
          if (!pos) return null;
          const d = edgePath(center, pos, i % 2 === 0 ? 20 : -20);
          return (
            <g key={n.id}>
              <path className="swarm-edge" d={d} />
              <path
                className="swarm-edge-flow"
                d={d}
                style={{ animationDelay: `${i * 0.18}s` }}
              />
            </g>
          );
        })}

        {MOCK_SWARM_NODES.map((n) => {
          const pos = POSITIONS[n.id];
          return pos ? <SwarmNode key={n.id} node={n} pos={pos} /> : null;
        })}

        {/* 중앙 Main Agent 노드 */}
        <g className="node-card running">
          <rect
            className="node-rect"
            x={CX - CENTER_W / 2}
            y={CY - CENTER_H / 2}
            width={CENTER_W}
            height={CENTER_H}
            rx={12}
            stroke="rgba(0,229,255,0.7)"
          />
          <text className="node-name" x={CX} y={CY - 12} textAnchor="middle" fontSize={13}>
            Main Agent
          </text>
          <text
            className="node-model"
            x={CX}
            y={CY + 1}
            textAnchor="middle"
            fontSize={9.5}
            fill="#9db4c8"
          >
            Orchestrator
          </text>
          <text
            className="status-badge status-running"
            x={CX}
            y={CY + 19}
            textAnchor="middle"
            fontSize={9.5}
          >
            실행중 · 7개 에이전트
          </text>
        </g>
      </svg>
      <div className="swarm-footer">
        <a className="panel-link" href="/app/">
          전체 에이전트 보기 <ArrowRightIcon size={11} />
        </a>
      </div>
    </div>
  );
}
