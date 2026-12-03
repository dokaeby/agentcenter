import { useEffect, useState, type ReactNode } from "react";
import Header from "./components/Header";
import KpiCards from "./components/KpiCards";
import SwarmGraph from "./components/SwarmGraph";
import AgentStatus from "./components/AgentStatus";
import { ThroughputPanel, ModelPanel, CostPanel } from "./components/MetricPanels";
import Pipeline from "./components/Pipeline";
import EventStream, { toEventRow } from "./components/EventStream";
import WorkTable, { toWorkRow } from "./components/WorkTable";
import SkillManager from "./features/skills/SkillManager";
import SkillRadar from "./features/radar/SkillRadar";
import UsagePage from "./features/usage/UsagePage";
import RunsPage from "./features/runs/RunsPage";
import ApprovalsPage from "./features/approvals/ApprovalsPage";
import MonitorPage from "./features/monitor/MonitorPage";
import SessionsPage from "./features/sessions/SessionsPage";
import OperationsPage from "./features/ops/OperationsPage";
import AuditPage from "./features/audit/AuditPage";
import InfraPage from "./features/infra/InfraPage";
import { Icon } from "./components/icons";
import { active, terminal, useDashboardMetrics, type Agent, type Page } from "./api/metrics";
import { useApi, useCursorStack } from "./api/hooks";
import { Pager } from "./components/Pager";
import type { ObservabilityEvent } from "./hooks/useEventStream";
import type { EventRow } from "./components/EventStream";
import { MOCK_AGENTS, MOCK_EVENTS, MOCK_WORK } from "./api/mock";

type View = "dashboard" | "runs" | "approvals" | "monitor" | "sessions" | "ops" | "audit" | "infra" | "skills" | "radar" | "usage";

const viewFromHash = (): View =>
  location.hash === "#radar" ? "radar"
    : location.hash === "#skills" ? "skills"
    : location.hash === "#usage" ? "usage"
    : location.hash === "#runs" ? "runs"
    : location.hash === "#approvals" ? "approvals"
    : location.hash === "#monitor" ? "monitor"
    : location.hash === "#sessions" ? "sessions"
    : location.hash === "#ops" ? "ops"
    : location.hash === "#audit" ? "audit"
    : location.hash === "#infra" ? "infra"
    : "dashboard";

export default function App() {
  const [view, setView] = useState<View>(viewFromHash);
  const [mode, setMode] = useState(() => new URLSearchParams(location.search).get("demo"));
  const [live, setLive] = useState(true);
  const [hours, setHours] = useState(24);
  const [dialog, setDialog] = useState<"agents" | "events" | "alerts" | null>(null);
  // 대시보드/다이얼로그가 보일 때만 지표 폴링·이벤트 스트림을 켠다.
  const data = useDashboardMetrics(mode === "1", live, hours, view === "dashboard" || dialog !== null);
  const accessError = [data.agents.status, data.runs.status, data.history.status].includes(401);
  const demo = mode === "1" || (mode === null && accessError);
  const agents = data.agents.data?.items ?? [];
  const runs = data.recentRuns;
  const agentCount = data.agents.data ? agents.filter((agent) => agent.connection_state === "online").length : null;
  const sessionCount = data.runs.data
    ? new Set(runs.filter((run) => active.has(run.status) && run.session_id).map((run) => run.session_id)).size
    : null;
  const ended = runs.filter((run) => terminal.has(run.status));
  const success = data.runs.data && !data.runs.data.next_cursor && ended.length
    ? ended.filter((run) => run.status === "completed").length / ended.length
    : null;
  const current = runs.find((run) => active.has(run.status)) ?? runs[0];
  const events = demo ? MOCK_EVENTS : data.events.map(toEventRow);
  const alerts = events.filter((event) => event.level === "WARN" || event.level === "ERROR");
  const dataError = data.agents.error || data.runs.error || data.history.error;
  const work = demo ? MOCK_WORK : runs.map(toWorkRow);
  const title = dialog === "agents" ? "전체 에이전트" : dialog === "alerts" ? "알림" : "전체 로그";

  useEffect(() => {
    const update = () => setView(viewFromHash());
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);

  function changeMode() {
    const url = new URL(location.href);
    const next = demo ? "0" : "1";
    url.searchParams.set("demo", next);
    history.replaceState(null, "", url);
    setMode(next);
  }

  return (
    <>
      <Header {...{ demo, live, hours }}
        section={view === "radar" ? "Skill Radar" : view === "skills" ? "스킬 매니저" : view === "usage" ? "토큰 사용량" : view === "runs" ? "실행 내역" : view === "approvals" ? "승인 센터" : view === "monitor" ? "실행 분석" : view === "sessions" ? "세션" : view === "ops" ? "변경 운영" : view === "audit" ? "활동 로그" : view === "infra" ? "인프라" : "관제센터"}
        setLive={setLive} setHours={setHours} onMode={changeMode}
        alertCount={alerts.length} onAlerts={() => setDialog("alerts")} />
      <aside className="sidebar">
        <nav aria-label="주요 메뉴">
          <a href="#" className={view === "dashboard" ? "selected" : ""} aria-current={view === "dashboard" ? "page" : undefined}><Icon name="layers" />관제센터</a>
          <p className="nav-group">실행 관측</p>
          <a href="#runs" className={`nav-sub${view === "runs" ? " selected" : ""}`} aria-current={view === "runs" ? "page" : undefined}><Icon name="play" size={18} />실행 내역</a>
          <a href="#sessions" className={`nav-sub${view === "sessions" ? " selected" : ""}`} aria-current={view === "sessions" ? "page" : undefined}><Icon name="message" size={18} />세션</a>
          <a href="#monitor" className={`nav-sub${view === "monitor" ? " selected" : ""}`} aria-current={view === "monitor" ? "page" : undefined}><Icon name="latency" size={18} />실행 분석</a>
          <p className="nav-group">운영 관리</p>
          <a href="#approvals" className={`nav-sub${view === "approvals" ? " selected" : ""}`} aria-current={view === "approvals" ? "page" : undefined}><Icon name="check" size={18} />승인 센터</a>
          <a href="#ops" className={`nav-sub${view === "ops" ? " selected" : ""}`} aria-current={view === "ops" ? "page" : undefined}><Icon name="refresh" size={18} />변경 운영</a>
          <a href="#infra" className={`nav-sub${view === "infra" ? " selected" : ""}`} aria-current={view === "infra" ? "page" : undefined}><Icon name="robot" size={18} />인프라</a>
          <a href="#audit" className={`nav-sub${view === "audit" ? " selected" : ""}`} aria-current={view === "audit" ? "page" : undefined}><Icon name="code" size={18} />활동 로그</a>
          <p className="nav-group">자산 · 분석</p>
          <a href="#usage" className={`nav-sub${view === "usage" ? " selected" : ""}`} aria-current={view === "usage" ? "page" : undefined}><Icon name="dollar" size={18} />토큰 사용량</a>
          <a href="#skills" className={`nav-sub${view === "skills" ? " selected" : ""}`} aria-current={view === "skills" ? "page" : undefined}><Icon name="box" size={18} />스킬 매니저</a>
          <a href="#radar" className={`nav-sub${view === "radar" ? " selected" : ""}`} aria-current={view === "radar" ? "page" : undefined}><Icon name="search" size={18} />Skill Radar</a>
        </nav>
      </aside>
      <main className="page">
        {view === "skills" ? <SkillManager /> : view === "radar" ? <SkillRadar /> : view === "usage" ? <UsagePage /> : view === "runs" ? <RunsPage /> : view === "approvals" ? <ApprovalsPage /> : view === "monitor" ? <MonitorPage /> : view === "sessions" ? <SessionsPage /> : view === "ops" ? <OperationsPage /> : view === "audit" ? <AuditPage /> : view === "infra" ? <InfraPage /> : <>
          <div className="page-head">
            <h1>AI 에이전트 실행 현황을 <em>실시간으로 모니터링</em>하고, <em>안전하게 제어</em>합니다.</h1>
            <p>LLM과 여러 에이전트의 실행 흐름, 성능, 비용, 보안을 한눈에.</p>
          </div>
          {accessError && !demo && <div className="notice" role="status">관제 데이터를 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요. <button onClick={changeMode}>목업 데이터 보기</button></div>}
          {dataError && !accessError && !demo && <p className="notice" role="status">관제 데이터를 불러오지 못했습니다. 마지막으로 불러온 데이터가 표시될 수 있습니다.</p>}
          <KpiCards {...{ demo, success }}
            agentCount={agentCount == null ? null : `${agentCount}${data.agents.data?.next_cursor ? "+" : ""}`}
            sessionCount={sessionCount == null ? null : `${sessionCount}${data.runs.data?.next_cursor ? "+" : ""}`} />
          <div className="main-grid">
            <section className="panel agent-panel">
              <header className="panel-head"><h2>에이전트 실시간 상태 ({demo ? 24 : data.agents.data ? `${agents.length}${data.agents.data.next_cursor ? "+" : ""}` : "–"})</h2></header>
              <div className="panel-body">
                <AgentStatus demo={demo} agents={agents.slice(0, 5)} />
                <button className="agent-more" onClick={() => setDialog("agents")}>전체 에이전트 보기 <Icon name="arrow" size={16} /></button>
              </div>
            </section>
            <section className="panel swarm-panel">
              <header className="panel-head"><h2>에이전트 스웜 (Agent Swarm) <small>– 실시간 실행 그래프</small></h2></header>
              <SwarmGraph demo={demo} run={current} />
            </section>
            <WorkTable rows={work} hasMore={!demo && Boolean(data.runs.data?.next_cursor)} />
          </div>
          <div className="metrics-grid">
            <ThroughputPanel demo={demo} />
            <ModelPanel demo={demo} />
            <CostPanel demo={demo} />
          </div>
          <div className="bottom-grid">
            <Pipeline demo={demo} run={current} />
            <section className="panel">
              <header className="panel-head"><h2>실시간 이벤트 스트림 <small>(Live Event Stream)</small></h2>
                <button className="panel-link" onClick={() => setDialog("events")}>전체 로그 <Icon name="arrow" size={15} /></button>
              </header>
              <div className="panel-body"><EventStream events={events.slice(0, 6)} /></div>
            </section>
          </div>
        </>}
      </main>
      {dialog && <Modal title={title} close={() => setDialog(null)}>
        {dialog === "alerts" ? <EventStream events={alerts} />
          : <DashboardDetails kind={dialog} {...{ demo, agents, events, hours }}
              firstCursor={dialog === "agents" ? data.agents.data?.next_cursor : data.history.data?.next_cursor} />}
      </Modal>}
    </>
  );
}

function DashboardDetails({ kind, demo, agents, events, hours, firstCursor }: {
  kind: "agents" | "events"; demo: boolean; agents: Agent[]; events: EventRow[]; hours: number; firstCursor?: string | null;
}) {
  const { cursor, canPrev, push, pop } = useCursorStack();
  const { data, loading, error } = useApi<Page<Agent | ObservabilityEvent>>(
    cursor ? `/api/v1/${kind}?limit=200&cursor=${encodeURIComponent(cursor)}` : null, false,
  );
  const next = cursor ? data?.next_cursor : firstCursor;
  const cutoff = Date.now() - hours * 3600000;
  const page = data?.items ?? [];
  const oldEvents = page.filter((item): item is ObservabilityEvent =>
    "occurred_at" in item && Date.parse(item.occurred_at || item.received_at) >= cutoff,
  );
  return <>
    {loading ? <p className="empty" role="status">불러오는 중입니다.</p>
      : error ? <p className="empty" role="status">이 페이지를 불러오지 못했습니다.</p>
      : kind === "agents" ? <AgentStatus demo={demo} agents={cursor ? page.filter((item): item is Agent => "connection_state" in item) : agents} />
      : <EventStream events={cursor ? oldEvents.map(toEventRow) : events} />}
    {demo && kind === "agents" && <p className="empty">목업에 포함된 에이전트 {MOCK_AGENTS.length}개</p>}
    {!demo && (canPrev || next) && <div className="work-controls">
      <Pager canPrev={canPrev} canNext={Boolean(next)} loading={loading} onPrev={pop} onNext={() => push(next)} />
    </div>}
  </>;
}

function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  return <dialog aria-label={title} ref={(element) => { if (element && !element.open) element.showModal(); }}
    onCancel={(event) => { event.preventDefault(); close(); }} onClick={(event) => { if (event.target === event.currentTarget) close(); }}>
    <div className="dialog-content">
      <header className="panel-head"><h2>{title}</h2><button className="panel-link" onClick={close}>닫기</button></header>
      <div className="panel-body">{children}</div>
    </div>
  </dialog>;
}
