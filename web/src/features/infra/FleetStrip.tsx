import { useApi } from "../../api/hooks";
import type { Agent, Page } from "../../api/metrics";
import { fmtTime } from "../../components/common";
import { t } from "../../i18n";
import type { Machine } from "./api";
import { osKey, osLabel } from "./MachineDirectory";
import { STALENESS_LABELS, stalenessPillClass } from "./model";

/** 머신별 헬스 카드 스트립 — 상태 pill·에이전트 수·마지막 수집 보고 시각. */
export default function FleetStrip({ machines }: { machines: Machine[] }) {
  const agents = useApi<Page<Agent>>("/api/v1/agents?limit=200", 30000);
  if (machines.length === 0) return null;
  const counts = new Map<string, number>();
  for (const agent of agents.data?.items ?? []) {
    if (agent.machine_id) counts.set(agent.machine_id, (counts.get(agent.machine_id) ?? 0) + 1);
  }
  return (
    <div className="fleet-strip">
      {machines.map((machine) => (
        <div className="fleet-card" key={machine.id}>
          <div className="fleet-card-head">
            <strong title={machine.name}>{machine.name}</strong>
            {machine.os ? <i className={`os-badge ${osKey(machine.os)}`}>{osLabel(machine.os)}</i> : null}
          </div>
          <div className="fleet-card-meta">
            {machine.collector_status_at ? (
              <span
                className={`pill ${stalenessPillClass(machine.staleness)}`}
                title={fmtTime(machine.collector_status_at)}
              >
                {STALENESS_LABELS[machine.staleness ?? ""] ?? machine.staleness}
              </span>
            ) : (
              <span className="pill">–</span>
            )}
            <span>{t("infra.fleet.agents", { n: counts.get(machine.id) ?? 0 })}</span>
          </div>
          <small>{t("infra.fleet.lastReport")} {fmtTime(machine.collector_status_at)}</small>
        </div>
      ))}
    </div>
  );
}
