import { terminal, type Run } from "../api/metrics";
import { Icon } from "./icons";
import { elapsed } from "./WorkTable";

const steps = [
  ["요청 수신", "입력 검증", "refresh"],
  ["계획 수립", "Planner", "check"],
  ["LLM 호출", "Claude", "check"],
  ["도구 실행", "MCP / Tool", "ring"],
  ["결과 검증", "Review", "shield"],
  ["보안 검사", "Security", "shield"],
  ["최종 출력", "Output", "spark"],
] as const;
export default function Pipeline({ demo, run }: { demo: boolean; run?: Run }) {
  const id = demo ? "#S-8F3A21" : run?.session_external_id || run?.session_id || "–";
  const time = demo ? "03:24" : run ? elapsed(run.created_at, terminal.has(run.status) ? run.last_observed_at || run.updated_at : Date.now()) : "–";
  const pct = demo ? 67 : run?.status === "completed" ? 100 : null;
  return <section className="panel pipeline">
    <header className="panel-head"><h2>실행 파이프라인 <small>(현재 세션: {id})</small></h2>
      <div className="pipeline-summary"><small>{pct != null && `진행률 ${pct}%　|　`}경과시간 {time}</small>
        {pct != null && <progress aria-label="파이프라인 진행률" value={pct} max={100} />}
      </div>
    </header>
    <ol className="pipeline-steps">
      {steps.map(([label, detail, icon], index) => {
        const state = demo ? index < 3 ? "done" : index === 3 ? "active" : ""
          : run && (index === 0 || (index === steps.length - 1 && run.status === "completed")) ? "done" : "";
        return <li className={`pipeline-step ${state}`} key={label}><Icon name={icon} size={21} />{label}<small>({detail})</small></li>;
      })}
    </ol>
  </section>;
}
