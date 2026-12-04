import { terminal, type Run } from "../api/metrics";
import { t } from "../i18n";
import { Icon } from "./icons";
import { elapsed } from "./WorkTable";

// [라벨 키, 상세(키 또는 고유명), 아이콘] — 상세는 "pipe." 접두사면 t() 조회.
const stepDefs = [
  ["pipe.step1", "pipe.detail1", "refresh"],
  ["pipe.step2", "Planner", "check"],
  ["pipe.step3", "Claude", "check"],
  ["pipe.step4", "MCP / Tool", "ring"],
  ["pipe.step5", "Review", "shield"],
  ["pipe.step6", "Security", "shield"],
  ["pipe.step7", "Output", "spark"],
] as const;

export default function Pipeline({ demo, run }: { demo: boolean; run?: Run }) {
  const id = demo ? "#S-8F3A21" : run?.session_external_id || run?.session_id || "–";
  const time = demo ? "03:24" : run ? elapsed(run.created_at, terminal.has(run.status) ? run.last_observed_at || run.updated_at : Date.now()) : "–";
  const pct = demo ? 67 : run?.status === "completed" ? 100 : null;
  return <section className="panel pipeline">
    <header className="panel-head"><h2>{t("pipe.title")} <small>{t("pipe.session", { id })}</small></h2>
      <div className="pipeline-summary"><small>{pct != null && `${t("pipe.progress", { pct })}　|　`}{t("pipe.elapsed", { time })}</small>
        {pct != null && <progress aria-label={t("pipe.progressAria")} value={pct} max={100} />}
      </div>
    </header>
    <ol className="pipeline-steps">
      {stepDefs.map(([labelKey, detail, icon], index) => {
        const state = demo ? index < 3 ? "done" : index === 3 ? "active" : ""
          : run && (index === 0 || (index === stepDefs.length - 1 && run.status === "completed")) ? "done" : "";
        return <li className={`pipeline-step ${state}`} key={labelKey}><Icon name={icon} size={21} />{t(labelKey)}<small>({detail.startsWith("pipe.") ? t(detail) : detail})</small></li>;
      })}
    </ol>
  </section>;
}
