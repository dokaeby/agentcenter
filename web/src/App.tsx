import { useEffect, useState } from "react";
import Header from "./components/Header";
import KpiCards from "./components/KpiCards";
import SwarmGraph from "./components/SwarmGraph";
import AgentStatus from "./components/AgentStatus";
import { ThroughputPanel, ModelPanel, CostPanel } from "./components/MetricPanels";
import Pipeline from "./components/Pipeline";
import EventStream, { toEventRow } from "./components/EventStream";
import WorkTable, { toWorkRow } from "./components/WorkTable";
import StalePanel from "./features/stale/StalePanel";
import SkillManager from "./features/skills/SkillManager";
import SkillRadar from "./features/radar/SkillRadar";
import UsagePage from "./features/usage/UsagePage";
import RunsPage from "./features/runs/RunsPage";
import ApprovalsPage from "./features/approvals/ApprovalsPage";
import DevicePage from "./features/device/DevicePage";
import MonitorPage from "./features/monitor/MonitorPage";
import SessionsPage from "./features/sessions/SessionsPage";
import OperationsPage from "./features/ops/OperationsPage";
import AuditPage from "./features/audit/AuditPage";
import InfraPage from "./features/infra/InfraPage";
import { MachineDirectoryProvider, useMachineDirectory } from "./features/infra/MachineDirectory";
import { Icon } from "./components/icons";
import { active, successStats, useDashboardMetrics, type Agent, type Page, type Run } from "./api/metrics";
import { useApi, useCursorStack } from "./api/hooks";
import { Pager } from "./components/Pager";
import { Modal } from "./components/common";
import { getLang, setLang, t, type Lang } from "./i18n";
import type { ObservabilityEvent } from "./hooks/useEventStream";
import type { EventRow } from "./components/EventStream";

type View = "dashboard" | "runs" | "approvals" | "device" | "monitor" | "sessions" | "ops" | "audit" | "infra" | "skills" | "radar" | "usage";

const viewFromHash = (): View =>
  location.hash === "#radar" ? "radar"
    : location.hash === "#skills" ? "skills"
    : location.hash === "#usage" ? "usage"
    : (location.hash === "#runs" || location.hash.startsWith("#runs?run=")) ? "runs"
    : location.hash === "#approvals" ? "approvals"
    : (location.hash === "#device" || location.hash.startsWith("#device?")) ? "device"
    : location.hash === "#monitor" ? "monitor"
    : location.hash === "#sessions" ? "sessions"
    : location.hash === "#ops" ? "ops"
    : location.hash === "#audit" ? "audit"
    : location.hash === "#infra" ? "infra"
    : "dashboard";

/** 세션이 끝난 run은 run 상태가 뒤처져 있어도 진행 중이 아니다. */
export function isLiveRun(run: Run): boolean {
  return active.has(run.status) && !run.session_ended_at;
}

export default function App() {
  return (
    <MachineDirectoryProvider>
      <AppShell />
    </MachineDirectoryProvider>
  );
}

function AppShell() {
  const [view, setView] = useState<View>(viewFromHash);
  const [live, setLive] = useState(true);
  const [hours, setHours] = useState(24);
  const [machineId, setMachineId] = useState("");
  const [dialog, setDialog] = useState<"agents" | "events" | "alerts" | null>(null);
  const [lang, setLangState] = useState<Lang>(getLang);
  const { byId: machinesById, ready: machinesReady } = useMachineDirectory();

  // 디렉터리 로드 후 선택 머신이 사라졌으면 필터를 해제한다 — 삭제된
  // 머신에 고정된 machine_id가 /agents?machine_id= 404로 대시보드를
  // 깨지 않게 한다.
  useEffect(() => {
    if (machinesReady && machineId && !machinesById.has(machineId)) setMachineId("");
  }, [machinesReady, machineId, machinesById]);

  // 대시보드/다이얼로그가 보일 때만 지표 폴링·이벤트 스트림을 켠다.
  const data = useDashboardMetrics(live, hours, view === "dashboard" || dialog !== null, machineId);
  const accessError = [data.agents.status, data.runs.status, data.history.status].includes(401);
  const agents = data.agents.data?.items ?? [];
  const runs = data.recentRuns;
  const agentCount = data.agents.data ? agents.filter((agent) => agent.connection_state === "online" && agent.runtime_state === "running").length : null;
  const sessionCount = data.runs.data
    ? new Set(runs.filter((run) => isLiveRun(run) && run.session_id).map((run) => run.session_id)).size
    : null;
  const completeRuns = Boolean(data.runs.data) && !data.runs.data?.next_cursor;
  const runStats = successStats(runs, completeRuns);
  const success = runStats.success;
  const current = runs.find(isLiveRun) ?? runs[0];
  const events = data.events.map(toEventRow);
  const alerts = events.filter((event) => event.level === "WARN" || event.level === "ERROR");
  const dataError = data.agents.error || data.runs.error || data.history.error;
  const work = runs.map((run) =>
    toWorkRow(run, run.machine_id ? machinesById.get(run.machine_id)?.name : undefined),
  );
  const title = dialog === "agents" ? t("dash.modalAgents") : dialog === "alerts" ? t("dash.modalAlerts") : t("dash.modalEvents");

  useEffect(() => {
    const update = () => setView(viewFromHash());
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);

  useEffect(() => {
    const mark = () => {
      document.querySelectorAll<HTMLElement>(".panel-body:has(.usage-table)")
        .forEach((el) => { if (!el.hasAttribute("tabindex")) el.tabIndex = 0; });
    };
    mark();
    const mo = new MutationObserver(mark);
    mo.observe(document.body, { childList: true, subtree: true });
    return () => mo.disconnect();
  }, []);

  return (
    <>
      <Header {...{ live, hours, lang }}
        section={t(`section.${view === "radar" ? "radar" : view}`)}
        setLive={setLive} setHours={setHours}
        alertCount={alerts.length} onAlerts={() => setDialog("alerts")}
        onLang={(next) => { setLang(next); setLangState(next); }}
        machineId={machineId} onMachine={setMachineId} />
      <aside className="sidebar">
        <nav aria-label={t("nav.aria")}>
          <a href="#" className={view === "dashboard" ? "selected" : ""} aria-current={view === "dashboard" ? "page" : undefined}><Icon name="layers" />{t("nav.dashboard")}</a>
          <p className="nav-group">{t("nav.groupObserve")}</p>
          <a href="#runs" className={`nav-sub${view === "runs" ? " selected" : ""}`} aria-current={view === "runs" ? "page" : undefined}><Icon name="play" size={18} />{t("nav.runs")}</a>
          <a href="#sessions" className={`nav-sub${view === "sessions" ? " selected" : ""}`} aria-current={view === "sessions" ? "page" : undefined}><Icon name="message" size={18} />{t("nav.sessions")}</a>
          <a href="#monitor" className={`nav-sub${view === "monitor" ? " selected" : ""}`} aria-current={view === "monitor" ? "page" : undefined}><Icon name="latency" size={18} />{t("nav.monitor")}</a>
          <p className="nav-group">{t("nav.groupOps")}</p>
          <a href="#approvals" className={`nav-sub${view === "approvals" ? " selected" : ""}`} aria-current={view === "approvals" ? "page" : undefined}><Icon name="check" size={18} />{t("nav.approvals")}</a>
          <a href="#device" className={`nav-sub${view === "device" ? " selected" : ""}`} aria-current={view === "device" ? "page" : undefined}><Icon name="robot" size={18} />{t("nav.device")}</a>
          <a href="#ops" className={`nav-sub${view === "ops" ? " selected" : ""}`} aria-current={view === "ops" ? "page" : undefined}><Icon name="refresh" size={18} />{t("nav.ops")}</a>
          <a href="#infra" className={`nav-sub${view === "infra" ? " selected" : ""}`} aria-current={view === "infra" ? "page" : undefined}><Icon name="robot" size={18} />{t("nav.infra")}</a>
          <a href="#audit" className={`nav-sub${view === "audit" ? " selected" : ""}`} aria-current={view === "audit" ? "page" : undefined}><Icon name="code" size={18} />{t("nav.audit")}</a>
          <p className="nav-group">{t("nav.groupAssets")}</p>
          <a href="#usage" className={`nav-sub${view === "usage" ? " selected" : ""}`} aria-current={view === "usage" ? "page" : undefined}><Icon name="dollar" size={18} />{t("nav.usage")}</a>
          <a href="#skills" className={`nav-sub${view === "skills" ? " selected" : ""}`} aria-current={view === "skills" ? "page" : undefined}><Icon name="box" size={18} />{t("nav.skills")}</a>
          <a href="#radar" className={`nav-sub${view === "radar" ? " selected" : ""}`} aria-current={view === "radar" ? "page" : undefined}><Icon name="search" size={18} />{t("nav.radar")}</a>
        </nav>
      </aside>
      <main className="page">
        {view === "skills" ? <SkillManager /> : view === "radar" ? <SkillRadar /> : view === "usage" ? <UsagePage /> : view === "runs" ? <RunsPage /> : view === "approvals" ? <ApprovalsPage /> : view === "device" ? <DevicePage /> : view === "monitor" ? <MonitorPage /> : view === "sessions" ? <SessionsPage /> : view === "ops" ? <OperationsPage /> : view === "audit" ? <AuditPage /> : view === "infra" ? <InfraPage /> : <>
          <div className="page-head">
            <h1>{t("dash.titlePre")}<em>{t("dash.titleM1")}</em>{t("dash.titleMid")}<em>{t("dash.titleM2")}</em>{t("dash.titlePost")}</h1>
            <p>{t("dash.subtitle")}</p>
          </div>
          {accessError && <div className="notice" role="status">{t("dash.loginPre")}<a href="/api/v1/auth/oidc/login">{t("common.login")}</a>{t("dash.loginPost")}</div>}
          {dataError && !accessError && <p className="notice" role="status">{t("dash.loadFail")}</p>}
          <KpiCards success={success} successCoverage={completeRuns ? runStats : null}
            agentCount={agentCount == null ? null : `${agentCount}${data.agents.data?.next_cursor ? "+" : ""}`}
            sessionCount={sessionCount == null ? null : `${sessionCount}${data.runs.data?.next_cursor ? "+" : ""}`} />
          <div className="main-grid">
            <section className="panel agent-panel">
              <header className="panel-head"><h2>{t("dash.agentsTitle")} ({data.agents.data ? `${agents.length}${data.agents.data.next_cursor ? "+" : ""}` : "–"})</h2></header>
              <div className="panel-body">
                <AgentStatus agents={agents.slice(0, 5)} />
                <button className="agent-more" onClick={() => setDialog("agents")}>{t("dash.agentsMore")} <Icon name="arrow" size={16} /></button>
              </div>
            </section>
            <section className="panel swarm-panel">
              <header className="panel-head"><h2>{t("dash.swarmTitle")} (Agent Swarm) <small>{t("dash.swarmSub")}</small></h2></header>
              <SwarmGraph agents={agents} run={current} />
            </section>
            <WorkTable rows={work} hasMore={Boolean(data.runs.data?.next_cursor)} />
          </div>
          <div className="metrics-grid">
            <ThroughputPanel />
            <ModelPanel />
            <CostPanel />
          </div>
          <div className="bottom-grid">
            <Pipeline run={current} />
            <section className="panel">
              <header className="panel-head"><h2>{t("dash.eventsTitle")} <small>{t("dash.eventsSub")}</small></h2>
                <button className="panel-link" onClick={() => setDialog("events")}>{t("dash.eventsAll")} <Icon name="arrow" size={15} /></button>
              </header>
              <div className="panel-body"><EventStream events={events.slice(0, 6)} /></div>
            </section>
          </div>
          <StalePanel />
        </>}
      </main>
      {dialog && <Modal title={title} close={() => setDialog(null)}>
        {dialog === "alerts" ? <EventStream events={alerts} />
          : <DashboardDetails kind={dialog} {...{ agents, events, hours, machineId }}
              firstCursor={dialog === "agents" ? data.agents.data?.next_cursor : data.history.data?.next_cursor} />}
      </Modal>}
    </>
  );
}

function DashboardDetails({ kind, agents, events, hours, machineId, firstCursor }: {
  kind: "agents" | "events"; agents: Agent[]; events: EventRow[]; hours: number; machineId: string; firstCursor?: string | null;
}) {
  const { cursor, canPrev, push, pop } = useCursorStack();
  const mid = machineId ? `&machine_id=${encodeURIComponent(machineId)}` : "";
  const { data, loading, error } = useApi<Page<Agent | ObservabilityEvent>>(
    cursor ? `/api/v1/${kind}?limit=200${mid}&cursor=${encodeURIComponent(cursor)}` : null, false,
  );
  const next = cursor ? data?.next_cursor : firstCursor;
  const cutoff = Date.now() - hours * 3600000;
  const page = data?.items ?? [];
  const oldEvents = page.filter((item): item is ObservabilityEvent =>
    "occurred_at" in item && Date.parse(item.occurred_at || item.received_at) >= cutoff,
  );
  return <>
    {loading ? <p className="empty" role="status">{t("common.loading")}</p>
      : error ? <p className="empty" role="status">{t("common.pageLoadFail")}</p>
      : kind === "agents" ? <AgentStatus agents={cursor ? page.filter((item): item is Agent => "connection_state" in item) : agents} />
      : <EventStream events={cursor ? oldEvents.map(toEventRow) : events} />}
    {(canPrev || next) && <div className="work-controls">
      <Pager canPrev={canPrev} canNext={Boolean(next)} loading={loading} onPrev={pop} onNext={() => push(next)} />
    </div>}
  </>;
}

