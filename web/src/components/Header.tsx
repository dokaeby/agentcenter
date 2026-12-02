import { useEffect, useState } from "react";
import { LogoMark, BellIcon } from "./icons";
import { useApi, type HealthStatus } from "../api/hooks";

function useClock(): string {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(t);
  }, []);
  return now.toLocaleTimeString("ko-KR", { hour12: false });
}

export default function Header() {
  const clock = useClock();
  // /api/v1/health는 인증 불필요 — ONLINE 배지의 실제 상태 소스.
  // 실패/비정상이면 오프라인으로 표시(목업 폴백 없음 — 상태 표시이므로).
  const health = useApi<HealthStatus>("/api/v1/health", 10000);
  const online = !health.error && health.data?.status === "ok";

  return (
    <header className="topbar">
      <div className="brand">
        <LogoMark />
        <div>
          <div className="brand-name">AgentCenter</div>
          <div className="brand-sub">AI 에이전트 관제 플랫폼</div>
        </div>
      </div>
      <nav className="nav" aria-label="주요 메뉴">
        <a className="nav-item active" href="/app/" aria-current="page">
          관제센터
        </a>
        <a className="nav-item" href="/app/">
          스킬 매니저
        </a>
      </nav>
      <div className="topbar-right">
        <span className={`online-badge${online ? "" : " offline"}`} role="status">
          <span className="online-dot" aria-hidden="true" />
          {online ? "시스템 정상 (ONLINE)" : "시스템 상태 확인 중"}
        </span>
        <span className="topbar-clock num">{clock}</span>
        <button className="icon-btn" type="button" aria-label="알림">
          <BellIcon />
          <span className="dot" aria-hidden="true" />
        </button>
      </div>
    </header>
  );
}
