import { useApi } from "../api/hooks";
import { Icon, LogoMark } from "./icons";

interface HeaderProps {
  demo: boolean;
  live: boolean;
  hours: number;
  section: string;
  alertCount: number;
  lang: "ko" | "en";
  setLive: (value: boolean) => void;
  setHours: (value: number) => void;
  onMode: () => void;
  onAlerts: () => void;
  onLang: (lang: "ko" | "en") => void;
}

export default function Header({ demo, live, hours, section, alertCount, lang, setLive, setHours, onMode, onAlerts, onLang }: HeaderProps) {
  const health = useApi<{ status: string }>(demo ? null : "/api/v1/health", live ? 10000 : false);
  const account = useApi<{ user: { display_name: string; email: string } }>(demo ? null : "/api/v1/me", false);
  const online = demo || (!health.error && health.data?.status === "ok");
  const healthLabel = online ? "시스템 정상 (ONLINE)" : health.loading ? "시스템 상태 확인 중" : "시스템 연결 확인 필요";

  return <header className="topbar">
    <a className="brand" href="#"><LogoMark /><span>AgentCenter</span></a>
    <div className="office">Agent Office | {section}<small>AI AGENT OPERATION CENTER</small></div>
    <div className="topbar-right">
      <span className={`online-badge ${online ? "" : "offline"}`} role="status"><i />{healthLabel}</span>
      <span className="header-chip"><Icon name="latency" size={15} />지연 {demo ? "48ms" : health.error || health.latency == null ? "–" : `${health.latency}ms`}</span>
      <button className="header-chip" type="button" role="switch" aria-label="실시간 모니터링" aria-checked={live} onClick={() => setLive(!live)}>
        <Icon name="refresh" size={16} />실시간 모니터링 <strong>{live ? "ON" : "OFF"}</strong><i className="switch-track" />
      </button>
      <label className="header-chip period"><Icon name="calendar" size={15} />
        <select aria-label="조회 기간" value={hours} onChange={(event) => setHours(Number(event.target.value))}>
          <option value={1}>최근 1시간</option><option value={24}>최근 24시간</option><option value={168}>최근 7일</option>
        </select>
      </label>
      <button
        className="header-chip"
        type="button"
        aria-label="표시 언어 전환"
        onClick={() => onLang(lang === "ko" ? "en" : "ko")}
      >
        {lang === "ko" ? "EN" : "KO"}
      </button>
      <button className="icon-btn" aria-label={`알림 ${alertCount}건`} onClick={onAlerts}><Icon name="bell" />{alertCount > 0 && <sup>{alertCount}</sup>}</button>
      <details className="profile">
        <summary className="icon-btn" aria-label="계정"><Icon name="user" /></summary>
        <div className="profile-menu">
          {account.data ? <span>{account.data.user.display_name || account.data.user.email}</span> : <a href="/api/v1/auth/oidc/login">로그인</a>}
          <button onClick={onMode}>{demo ? "운영 데이터 보기" : "목업 데이터 보기"}</button>
        </div>
      </details>
      {demo && <span className="demo-label">목업 데이터</span>}
    </div>
  </header>;
}
