import type { Agent } from "../api/metrics";
import { MOCK_AGENTS } from "../api/mock";
import { labelMap, t } from "../i18n";
import { Icon } from "./icons";

const labels: Record<string, string> = labelMap(
  ["running", "planning", "waiting", "idle", "online", "offline", "stale", "unregistered"] as const,
  "agentStatus",
);
const icons = ["spark", "layers", "code", "infinity", "box"] as const;

export default function AgentStatus({ demo, agents }: { demo: boolean; agents: Agent[] }) {
  const rows = demo ? MOCK_AGENTS : agents.map((agent) => ({
    id: agent.id,
    name: agent.display_name || agent.client_name,
    model: agent.response_model || agent.model_label || t("agent.modelUnknown"),
    status: agent.connection_state === "online" && agent.reported_work_status && labels[agent.reported_work_status]
      ? agent.reported_work_status : agent.connection_state,
    progress: null,
  }));

  return <div className="agent-list">
    {rows.length === 0 && <p className="empty">{t("agent.empty")}</p>}
    {rows.map((agent, i) => <article className="agent-card" key={agent.id}>
      <span className={`agent-avatar avatar-${i % icons.length}`}><Icon name={icons[i % icons.length]} size={23} /></span>
      <div className="agent-info"><strong title={agent.name}>{agent.name}</strong><span title={agent.model}>{agent.model}</span></div>
      <div className="agent-state">
        <div><span className={`pill ${agent.status}`}>{labels[agent.status] ?? agent.status}</span><span>{agent.progress == null ? "–" : `${agent.progress}%`}</span></div>
        {agent.progress != null && <progress aria-label={t("agent.progressAria", { name: agent.name })} max={100} value={agent.progress} />}
      </div>
    </article>)}
  </div>;
}
