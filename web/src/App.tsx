import Header from "./components/Header";
import KpiCards from "./components/KpiCards";
import SwarmGraph from "./components/SwarmGraph";
import AgentStatus from "./components/AgentStatus";
import { ThroughputPanel, CostPanel } from "./components/MetricPanels";
import Pipeline from "./components/Pipeline";
import EventStream from "./components/EventStream";
import { useDashboardMetrics } from "./api/metrics";

export default function App() {
  const { agentCount } = useDashboardMetrics();
  return (
    <>
      <Header />
      <main className="page">
        <div className="page-head">
          <h1 className="page-title">관제센터</h1>
          <p className="page-desc">
            AI 에이전트 실행 현황을 실시간으로 모니터링하고, 안전하게 제어합니다.
          </p>
          <p className="page-sub">
            AgentCenter Agent Office - LLM과 여러 에이전트의 실행 흐름, 성능, 비용, 보안을
            한눈에.
          </p>
        </div>

        <KpiCards />

        <div className="main-grid">
          <section className="panel">
            <header className="panel-head">
              <h2 className="panel-title">에이전트 스웜(Agent Swarm)</h2>
              <span className="panel-sub">실시간 실행 그래프</span>
              <span className="spacer" />
              <span className="pill running">LIVE</span>
            </header>
            <SwarmGraph />
          </section>
          <section className="panel">
            <header className="panel-head">
              <h2 className="panel-title">에이전트 실시간 상태</h2>
              <span className="spacer" />
              <span className="pill running num">{agentCount}</span>
            </header>
            <div className="panel-body">
              <AgentStatus />
            </div>
          </section>
        </div>

        <div className="bottom-grid">
          <ThroughputPanel />
          <CostPanel />
          <Pipeline />
          <EventStream />
        </div>
      </main>
    </>
  );
}
