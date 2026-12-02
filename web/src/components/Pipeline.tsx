import { MOCK_PIPELINE, type PipelineStep } from "../api/mock";
import { CheckIcon } from "./icons";

const STEP_ICON: Record<PipelineStep["state"], "check" | "dot" | "ring"> = {
  done: "check",
  active: "dot",
  pending: "ring",
};

/** 실행 파이프라인 — 현재 세션의 단계 진행 표시. 목업 값 유지. */
export default function Pipeline() {
  const p = MOCK_PIPELINE;
  const doneCount = p.steps.filter((s) => s.state === "done").length;
  const pct = Math.round(((doneCount + 0.5) / p.steps.length) * 100);

  return (
    <section className="panel">
      <header className="panel-head">
        <h2 className="panel-title">실행 파이프라인</h2>
        <span className="spacer" />
        <span className="pipeline-session">
          현재 세션 <strong style={{ color: "var(--cyan)" }}>{p.session}</strong>
        </span>
      </header>
      <div className="panel-body">
        <div className="pipeline-steps">
          {p.steps.map((s) => (
            <div className={`pipeline-step ${s.state}`} key={s.id}>
              <span className="step-dot">
                {STEP_ICON[s.state] === "check" ? <CheckIcon /> : null}
                {STEP_ICON[s.state] === "dot" ? (
                  <i
                    style={{
                      width: 8,
                      height: 8,
                      borderRadius: "50%",
                      background: "var(--purple-bright)",
                      display: "block",
                    }}
                  />
                ) : null}
                {STEP_ICON[s.state] === "ring" ? (
                  <i
                    style={{
                      width: 8,
                      height: 8,
                      borderRadius: "50%",
                      border: "1.5px solid var(--text-muted)",
                      display: "block",
                    }}
                  />
                ) : null}
              </span>
              <span className="step-label">{s.label}</span>
            </div>
          ))}
        </div>
        <div className="pipeline-progress" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
          <i style={{ width: `${pct}%` }} />
        </div>
        <div className="pipeline-progress-label">
          <span>단계 {doneCount}/{p.steps.length} 완료</span>
          <span className="num">{pct}%</span>
        </div>
      </div>
    </section>
  );
}
