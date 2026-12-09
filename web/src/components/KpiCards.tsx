import { t } from "../i18n";
import { useApi } from "../api/hooks";
import type { SuccessStats } from "../api/metrics";
import { usageApi, type UsageSummary } from "../features/usage/api";
import { hudApi, type HudTokensResponse } from "../features/usage/hud/api";
import { fmtTokens } from "./common";

interface Props {
  agentCount: string | null;
  sessionCount: string | null;
  success: number | null;
  /** 성공률의 분모(결과 보고 건수)와 미보고 내역 — 페이지가 잘리면 null. */
  successCoverage?: SuccessStats | null;
}

const cards: { labelKey: string; tone: string }[] = [
  { labelKey: "kpi.activeAgents", tone: "" },
  { labelKey: "kpi.activeSessions", tone: "" },
  { labelKey: "kpi.llmRequests1d", tone: "primary" },
  { labelKey: "kpi.tokens1d", tone: "" },
  { labelKey: "kpi.cost", tone: "" },
  { labelKey: "kpi.successRate", tone: "green" },
];

const USAGE_POLL = 60000;

function fmtUsd(costUsd: string | null | undefined): string | null {
  if (costUsd == null || costUsd === "") return null;
  const n = Number(costUsd);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : null;
}

export default function KpiCards({ agentCount, sessionCount, success, successCoverage }: Props) {
  const usage = useApi<UsageSummary>(usageApi.summary(1), USAGE_POLL);
  // month30 버킷은 요청한 days 윈도우 안에서만 집계된다 — 30일 버킷을 쓰려면 days=30이 필요.
  const hudTokens = useApi<HudTokensResponse>(hudApi.tokens(30), USAGE_POLL * 2);
  const records = usage.data?.totals.records;
  const totalTokens = usage.data?.totals.total_tokens;
  const hudCost = hudTokens.data?.summary.month30?.cost_usd;
  const fallbackCost = usage.data?.totals.cost_by_currency?.USD;
  const effectiveCost =
    hudCost != null && Number(hudCost) > 0 ? hudCost : fallbackCost;
  const values = [
    agentCount,
    sessionCount,
    records == null ? null : records.toLocaleString(),
    fmtTokens(totalTokens),
    fmtUsd(effectiveCost),
    success == null ? null : `${(success * 100).toFixed(1)}%`,
  ];
  return (
    <section className="kpi-grid" aria-label={t("kpi.aria")}>
      {cards.map((card, index) => {
        const label = index === 5 && successCoverage
          ? `${t(card.labelKey)} (${successCoverage.reported}/${successCoverage.total})`
          : t(card.labelKey);
        return (
          <article className={`kpi-card${card.tone ? ` ${card.tone}` : ""}`} key={card.labelKey}>
            <span className="kpi-label">{label}</span>
            <div>
              <div className="kpi-value">{values[index] ?? "–"}</div>
              {index === 5 && successCoverage && (successCoverage.cancelled > 0 || successCoverage.sessionEndedOpen > 0) ? (
                <small>
                  {[
                    successCoverage.cancelled > 0 ? t("kpi.successCancelled", { n: successCoverage.cancelled }) : "",
                    successCoverage.sessionEndedOpen > 0 ? t("kpi.successSessionEnded", { n: successCoverage.sessionEndedOpen }) : "",
                  ].filter(Boolean).join(" · ")}
                </small>
              ) : null}
            </div>
          </article>
        );
      })}
    </section>
  );
}
