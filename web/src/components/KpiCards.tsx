import type { ComponentProps } from "react";
import { Icon } from "./icons";

interface Props { demo: boolean; agentCount: string | null; sessionCount: string | null; success: number | null }

const cards: { label: string; icon: ComponentProps<typeof Icon>["name"]; tone: string; value: string; delta: string }[] = [
  { label: "활성 에이전트", icon: "layers", tone: "cyan", value: "24", delta: "+6 (↑33%)" },
  { label: "실행 중 세션", icon: "play", tone: "blue", value: "18", delta: "+4 (↑28%)" },
  { label: "LLM 요청수", icon: "message", tone: "blue", value: "12,847", delta: "+15.2%" },
  { label: "토큰 사용량", icon: "layers", tone: "cyan", value: "24.6M", delta: "+18.7%" },
  { label: "총 비용(예상)", icon: "dollar", tone: "purple", value: "$18.42", delta: "+9.3%" },
  { label: "성공률", icon: "shield", tone: "green", value: "98.7%", delta: "+0.8%" },
];

export default function KpiCards({ demo, agentCount, sessionCount, success }: Props) {
  const values = [agentCount, sessionCount, null, null, null, success == null ? null : `${(success * 100).toFixed(1)}%`];
  return <section className="kpi-grid" aria-label="핵심 지표">
    {cards.map((card, index) => <article className={`kpi-card ${card.tone}`} key={card.label}>
      <Icon name={card.icon} size={33} />
      <div><div className="kpi-label">{card.label}</div>
        <div className="kpi-value">{demo ? card.value : values[index] ?? "–"}</div></div>
      {demo && <><div className="delta">▲ {card.delta}</div>
        <svg className="sparkline" viewBox="0 0 82 28" aria-hidden="true">
          <path d="M1 26 11 20 17 22 26 13 32 17 41 9 52 17 62 10 70 14 81 3V28H1Z" fill="currentColor" opacity=".12" />
          <path d="M1 26 11 20 17 22 26 13 32 17 41 9 52 17 62 10 70 14 81 3" fill="none" stroke="currentColor" />
        </svg></>}
    </article>)}
  </section>;
}
