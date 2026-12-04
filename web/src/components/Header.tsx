import { useApi } from "../api/hooks";
import { t } from "../i18n";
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
  const healthLabel = online
    ? t("header.online")
    : health.loading
      ? t("header.checking")
      : t("header.offline");

  return <header className="topbar">
    <a className="brand" href="#"><LogoMark /><span>AgentCenter</span></a>
    <div className="office">Agent Office | {section}<small>AI AGENT OPERATION CENTER</small></div>
    <div className="topbar-right">
      <span className={`online-badge ${online ? "" : "offline"}`} role="status"><i />{healthLabel}</span>
      <span className="header-chip"><Icon name="latency" size={15} />{t("header.latency")} {demo ? "48ms" : health.error || health.latency == null ? "–" : `${health.latency}ms`}</span>
      <button className="header-chip" type="button" role="switch" aria-label={t("header.live")} aria-checked={live} onClick={() => setLive(!live)}>
        <Icon name="refresh" size={16} />{t("header.live")} <strong>{live ? "ON" : "OFF"}</strong><i className="switch-track" />
      </button>
      <label className="header-chip period"><Icon name="calendar" size={15} />
        <select aria-label={t("header.period")} value={hours} onChange={(event) => setHours(Number(event.target.value))}>
          <option value={1}>{t("header.period1h")}</option><option value={24}>{t("header.period24h")}</option><option value={168}>{t("header.period7d")}</option>
        </select>
      </label>
      <button
        className="header-chip"
        type="button"
        aria-label={t("header.langToggle")}
        onClick={() => onLang(lang === "ko" ? "en" : "ko")}
      >
        {lang === "ko" ? "EN" : "KO"}
      </button>
      <button className="icon-btn" aria-label={t("header.alerts", { n: alertCount })} onClick={onAlerts}><Icon name="bell" />{alertCount > 0 && <sup>{alertCount}</sup>}</button>
      <details className="profile">
        <summary className="icon-btn" aria-label={t("header.account")}><Icon name="user" /></summary>
        <div className="profile-menu">
          {account.data ? <span>{account.data.user.display_name || account.data.user.email}</span> : <a href="/api/v1/auth/oidc/login">{t("common.login")}</a>}
          <button onClick={onMode}>{demo ? t("header.liveData") : t("header.mockData")}</button>
        </div>
      </details>
      {demo && <span className="demo-label">{t("header.mockBadge")}</span>}
    </div>
  </header>;
}
