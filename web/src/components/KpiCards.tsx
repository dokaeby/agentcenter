import type { ComponentProps } from "react";
import { t } from "../i18n";
import { Icon } from "./icons";
import { useApi } from "../api/hooks";
import { usageApi, type UsageSummary } from "../features/usage/api";
import { hudApi, type HudTokensResponse } from "../features/usage/hud/api";
import { fmtTokens } from "./common";

interface Props { demo: boolean; agentCount: string | null; sessionCount: string | null; success: number | null }

const cards: { labelKey: string; icon: ComponentProps<typeof Icon>["name"]; tone: string; value: string; delta: string }[] = [
  { labelKey: "kpi.activeAgents", icon: "layers", tone: "cyan", value: "24", delta: "+6 (↑33%)" },
  { labelKey: "kpi.activeSessions", icon: "play", tone: "blue", value: "18", delta: "+4 (↑28%)" },
  { labelKey: "kpi.llmRequests", icon: "message", tone: "blue", value: "12,847", delta: "+15.2%" },
  { labelKey: "kpi.tokens", icon: "layers", tone: "cyan", value: "24.6M", delta: "+18.7%" },
  { labelKey: "kpi.cost", icon: "dollar", tone: "purple", value: "$18.42", delta: "+9.3%" },
  { labelKey: "kpi.successRate", icon: "shield", tone: "green", value: "98.7%", delta: "+0.8%" },
];

const USAGE_POLL = 60000;

function fmtUsd(costUsd: string | null | undefined): string | null {
  if (costUsd == null || costUsd === "") return null;
  const n = Number(costUsd);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : null;
}

export default function KpiCards({ demo, agentCount, sessionCount, success }: Props) {
  const usage = useApi<UsageSummary>(demo ? null : usageApi.summary(1), USAGE_POLL);
  // month30 버킷은 요청한 days 윈도우 안에서만 집계된다 — 30일 버킷을 쓰려면 days=30이 필요.
  const hudTokens = useApi<HudTokensResponse>(demo ? null : hudApi.tokens(30), USAGE_POLL * 2);
  const records = usage.data?.totals.records;
  const totalTokens = usage.data?.totals.total_tokens;
  const values = [
    agentCount,
    sessionCount,
    records == null ? null : records.toLocaleString(),
    fmtTokens(totalTokens),
    fmtUsd(hudTokens.data?.summary.month30?.cost_usd),
    success == null ? null : `${(success * 100).toFixed(1)}%`,
  ];
  return <section className="kpi-grid" aria-label={t("kpi.aria")}>
    {cards.map((card, index) => <article className={`kpi-card ${card.tone}`} key={card.labelKey}>
      <Icon name={card.icon} size={33} />
      <div><div className="kpi-label">{t(card.labelKey)}</div>
        <div className="kpi-value">{demo ? card.value : values[index] ?? "–"}</div></div>
      {demo && <><div className="delta">▲ {card.delta}</div>
        <svg className="sparkline" viewBox="0 0 82 28" aria-hidden="true">
          <path d="M1 26 11 20 17 22 26 13 32 17 41 9 52 17 62 10 70 14 81 3V28H1Z" fill="currentColor" opacity=".12" />
          <path d="M1 26 11 20 17 22 26 13 32 17 41 9 52 17 62 10 70 14 81 3" fill="none" stroke="currentColor" />
        </svg></>}
    </article>)}
  </section>;
}
