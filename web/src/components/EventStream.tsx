import { useApi, type AuditLogItem, type AuditLogList } from "../api/hooks";
import { MOCK_EVENTS, type StreamEvent } from "../api/mock";
import { ArrowRightIcon } from "./icons";

const LEVEL_LABEL = { INFO: "INFO", WARN: "WARN", ERROR: "ERROR" } as const;

function toStreamEvent(log: AuditLogItem): StreamEvent {
  const time = log.recorded_at
    ? new Date(log.recorded_at).toLocaleTimeString("ko-KR", { hour12: false })
    : "--:--:--";
  const decision = (log.decision || "").toLowerCase();
  const action = (log.action || "").toLowerCase();
  const level =
    decision.includes("deny") ||
    decision.includes("reject") ||
    action.includes("fail") ||
    action.includes("revok") ||
    action.includes("block")
      ? "WARN"
      : "INFO";
  const agent = log.actor_id || log.actor_type || "system";
  const message = log.reason || log.action || "audit event";
  return { id: log.id, time, level, agent, message };
}

/** 실시간 이벤트 스트림 — GET /api/v1/audit-logs 실제 데이터 우선,
 *  실패/미인증(401) 시 목업 이벤트로 폴백. */
export default function EventStream() {
  const audit = useApi<AuditLogList>("/api/v1/audit-logs?limit=30", 10000);

  const events: StreamEvent[] =
    !audit.error && audit.data && audit.data.items.length > 0
      ? audit.data.items.slice(0, 6).map(toStreamEvent)
      : MOCK_EVENTS.slice(0, 6);

  return (
    <section className="panel">
      <header className="panel-head">
        <h2 className="panel-title">실시간 이벤트 스트림</h2>
        <span className="panel-sub">Live Event Stream</span>
        <span className="spacer" />
        <a className="panel-link" href="/app/">
          전체 로그 <ArrowRightIcon size={11} />
        </a>
      </header>
      <div className="panel-body" style={{ paddingTop: 8 }}>
        <div className="stream-list" role="log" aria-live="polite">
          {events.map((e) => (
            <div className="stream-row" key={e.id}>
              <span className="stream-time num">{e.time}</span>
              <span className={`stream-level ${e.level.toLowerCase()}`}>
                {LEVEL_LABEL[e.level]}
              </span>
              <span className="stream-agent">{e.agent}</span>
              <span className="stream-msg">{e.message}</span>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
