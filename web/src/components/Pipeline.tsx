import { terminal, type Run } from "../api/metrics";
import { t } from "../i18n";
import { RUN_STATUS_LABELS } from "./common";
import { Icon } from "./icons";
import { elapsed } from "./WorkTable";

/** run.status → 단계 인덱스(대기 0 / 실행 1 / 종료 2). 미지/없음은 -1.
 *  데이터에 존재하는 실제 수명주기만 사용한다 — 예전의 Planner/Claude/
 *  MCP/Review 단계는 수집 데이터가 없어 실제 상태와 어긋났다. */
export function pipelineStage(status: string | undefined): number {
  if (!status) return -1;
  if (status === "queued" || status === "idle" || status === "unknown") return 0;
  if (status === "running" || status === "waiting_input" || status === "waiting_approval") return 1;
  if (terminal.has(status)) return 2;
  return -1;
}

const stages = [
  ["pipe.stageQueued", "ring"] as const,
  ["pipe.stageRunning", "play"] as const,
  ["pipe.stageEnded", "check"] as const,
];

export default function Pipeline({ run }: { run?: Run }) {
  const id = run?.session_external_id || run?.session_id || "–";
  const time = run ? elapsed(run.created_at, terminal.has(run.status) ? run.last_observed_at || run.updated_at : Date.now()) : "–";
  const pct = run?.status === "completed" ? 100 : null;
  const current = pipelineStage(run?.status);
  const ended = run != null && terminal.has(run.status);
  return <section className="panel pipeline">
    <header className="panel-head"><h2>{t("pipe.title")} <small>{t("pipe.session", { id })}</small></h2>
      <div className="pipeline-summary"><small>{pct != null && `${t("pipe.progress", { pct })}　|　`}{t("pipe.elapsed", { time })}</small>
        {pct != null && <progress aria-label={t("pipe.progressAria")} value={pct} max={100} />}
      </div>
    </header>
    <ol className="pipeline-steps">
      {stages.map(([labelKey, icon], index) => {
        // 현재 상태만 표시한다 — 이전 단계를 실제로 거쳤는지는 데이터에
        // 없으므로 done으로 추정하지 않는다(실행 전 실패/취소 가능).
        const state = current < 0 || index !== current ? ""
          : !ended ? "active"
          : run?.status === "completed" ? "done" : "danger";
        const detail = index === current && run ? RUN_STATUS_LABELS[run.status] ?? run.status : "";
        return <li className={`pipeline-step ${state}`} key={labelKey}><Icon name={icon} size={21} />{t(labelKey)}{detail && <small>({detail})</small>}</li>;
      })}
    </ol>
  </section>;
}
