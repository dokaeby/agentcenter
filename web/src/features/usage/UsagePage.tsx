import { useApi } from "../../api/hooks";
import { useState } from "react";
import { fmtTokens } from "../../components/common";
import { LineChart, Donut, StackedBars } from "../../components/charts";
import { Icon } from "../../components/icons";
import { t } from "../../i18n";
import { usageApi, USAGE_POLL_MS, type UsageSummary } from "./api";
import HudPage from "./hud/HudPage";
import {
  dailyChart,
  donutSegments,
  fmtCost,
  providerColorMap,
  stackSeries,
  tokenTotal,
} from "./model";

const DAY_OPTIONS = [7, 30, 90] as const;

export default function UsagePage() {
  const [tab, setTab] = useState<"aggregate" | "hud">("aggregate");
  const [days, setDays] = useState<number>(30);
  const { data, loading, error, status } = useApi<UsageSummary>(
    tab === "aggregate" ? usageApi.summary(days) : null,
    USAGE_POLL_MS,
  );

  if (status === 401 || status === 403) {
    return (
      <div className="page-head">
        <h1>{t("usage.titlePre")}<em>{t("usage.titleEm")}</em>{t("usage.titlePost")}</h1>
        <p className="notice" role="status">
          {t("usage.loginPre")}<a href="/api/v1/auth/oidc/login">{t("common.login")}</a>{t("usage.loginPost")}
        </p>
      </div>
    );
  }

  const totals = data?.totals;
  const daily = data?.daily ?? [];
  const { labels, inputSeries, outputSeries, maxTokens } = dailyChart(daily);
  const totalTokens = totals ? tokenTotal(totals) : 0;
  const donutSegs = totals ? donutSegments(totals) : [];

  const byProvider = data?.by_provider ?? [];
  const byModel = data?.by_model ?? [];
  const providerDaily = data?.providers_daily ?? [];
  const trend = data?.trend;
  const provColor = providerColorMap(byProvider);
  const { labels: stackLabels, series: stackSeriesList } = stackSeries(byProvider, providerDaily);

  return (
    <>
      <div className="page-head">
        <h1>{t("usage.titlePre")}<em>{t("usage.titleEm")}</em>{t("usage.titlePost")}</h1>
        <p>{t("usage.desc")}</p>
      </div>

      <div className="skills-tabs usage-tabs" role="group" aria-label={t("usage.tabAria")}>
        <button
          aria-pressed={tab === "aggregate"}
          onClick={() => setTab("aggregate")}
        >
          {t("usage.tabAggregate")}
        </button>
        <button
          aria-pressed={tab === "hud"}
          onClick={() => setTab("hud")}
        >
          {t("usage.tabHud")}
        </button>
      </div>

      {tab === "hud" ? (
        <HudPage />
      ) : (
      <>
      <div className="usage-controls">
        <div className="work-controls" role="tablist" aria-label={t("usage.periodAria")}>
          {DAY_OPTIONS.map((d) => (
            <button
              key={d}
              className={days === d ? "selected" : ""}
              onClick={() => setDays(d)}
              aria-pressed={days === d}
            >
              {t("usage.days", { d })}
            </button>
          ))}
        </div>
        {data && <small className="usage-since">{t("usage.since", { since: data.since })}</small>}
      </div>

      {loading && !data ? (
        <p className="empty" role="status">{t("common.loading")}</p>
      ) : error && !data ? (
        <p className="empty" role="status">{t("usage.listFail")}</p>
      ) : !totals || totals.records === 0 ? (
        <section className="panel">
          <div className="panel-body">
            <p className="empty">
              {t("usage.emptyDays", { days })}
            </p>
          </div>
        </section>
      ) : (
        <>
          <section className="kpi-grid" aria-label={t("usage.kpiAria")}>
            <KpiCard icon="message" tone="blue" label={t("usage.inputTokens")} value={fmtTokens(totals.input_tokens)} />
            <KpiCard icon="spark" tone="purple" label={t("usage.outputTokens")} value={fmtTokens(totals.output_tokens)} />
            <KpiCard icon="refresh" tone="green" label={t("usage.cacheTokens")} value={fmtTokens(totals.cached_tokens)} />
            <KpiCard icon="dollar" tone="purple" label={t("usage.estCost")} value={fmtCost(totals.cost_by_currency)} />
            <KpiCard icon="layers" tone="cyan" label={t("usage.records")} value={String(totals.records)} />
            <KpiCard
              icon="calendar"
              tone="blue"
              label={t("usage.period")}
              value={t("usage.days", { d: data!.days })}
            />
          </section>

          {trend && trend.observed_days > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h2>{t("usage.paceTitle")} <small>{t("usage.paceSub", { last: trend.last_days, prev: trend.prev_days })}</small></h2>
              </header>
              <div className="panel-body">
                <div className="usage-pace">
                  <div><span>{t("usage.dailyAvg")}</span><strong>{trend.daily_avg != null ? fmtTokens(Math.round(trend.daily_avg)) : "–"}</strong></div>
                  <div>
                    <span>{t("usage.vsPrev")}</span>
                    <strong>
                      {trend.delta_pct != null
                        ? `${trend.delta_pct > 0 ? "+" : ""}${trend.delta_pct}%`
                        : "–"}
                    </strong>
                  </div>
                  <div><span>{t("usage.monthProj")}</span><strong>{trend.month_projection != null ? fmtTokens(trend.month_projection) : "–"}</strong></div>
                  <div><span>{t("usage.observedDays")}</span><strong>{t("usage.daysCount", { n: trend.observed_days })}</strong></div>
                </div>
              </div>
            </section>
          )}

          <div className="usage-grid">
            <section className="panel">
              <header className="panel-head">
                <h2>{t("usage.dailyFlow")} <small>{t("usage.dailyFlowSub")}</small></h2>
              </header>
              <div className="panel-body">
                <LineChart
                  labels={labels}
                  max={maxTokens}
                  formatY={fmtTokens}
                  series={[
                    { name: t("usage.legendIn"), color: "#099fff", values: inputSeries },
                    { name: t("usage.legendOut"), color: "#ce7ff3", values: outputSeries },
                  ]}
                />
              </div>
            </section>
            <section className="panel">
              <header className="panel-head"><h2>{t("usage.donutTitle")}</h2></header>
              <div className="panel-body usage-donut-wrap">
                <Donut
                  segments={donutSegs}
                  centerTop={totalTokens ? fmtTokens(totalTokens) : "–"}
                  centerBottom={t("usage.donutCenter")}
                />
                <ul className="usage-legend">
                  <li><i className="usage-swatch" style={{ background: "#099fff" }} />{t("usage.legendIn")} {fmtTokens(totals.input_tokens)}</li>
                  <li><i className="usage-swatch" style={{ background: "#ce7ff3" }} />{t("usage.legendOut")} {fmtTokens(totals.output_tokens)}</li>
                  <li><i className="usage-swatch" style={{ background: "#00dd9c" }} />{t("usage.legendCache")} {fmtTokens(totals.cached_tokens)}</li>
                </ul>
              </div>
            </section>
          </div>

          {byProvider.length > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h2>{t("usage.providerTitle")} <small>{t("usage.providerSub", { n: byProvider.length })}</small></h2>
              </header>
              <div className="panel-body">
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>{t("usage.th.aiService")}</th>
                      <th>{t("usage.th.totalTokens")}</th>
                      <th>{t("usage.th.input")}</th>
                      <th>{t("usage.th.output")}</th>
                      <th>{t("usage.th.cache")}</th>
                      <th>{t("usage.th.cost")}</th>
                      <th className="num">{t("usage.th.share")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {byProvider.map((p) => (
                      <tr key={p.key}>
                        <td>
                          <span className="usage-provider">
                            <i className="usage-swatch" style={{ background: provColor.get(p.key) }} />
                            {p.label}
                            {p.family && p.family !== p.key ? <small>{p.family}</small> : null}
                          </span>
                        </td>
                        <td>{fmtTokens(p.total_tokens ?? null)}</td>
                        <td>{fmtTokens(p.input_tokens)}</td>
                        <td>{fmtTokens(p.output_tokens)}</td>
                        <td>{fmtTokens(p.cached_tokens)}</td>
                        <td>{fmtCost(p.cost_by_currency)}</td>
                        <td className="num">
                          {p.share != null ? (
                            <span className="usage-share">
                              <span className="usage-share-track">
                                <i style={{ width: `${Math.min(100, p.share * 100)}%` }} />
                              </span>
                              {(p.share * 100).toFixed(1)}%
                            </span>
                          ) : "–"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {byModel.length > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h2>{t("usage.modelTitle")} <small>{t("usage.modelSub", { n: byModel.length })}</small></h2>
              </header>
              <div className="panel-body">
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>{t("runs.f.model")}</th>
                      <th>{t("usage.th.totalTokens")}</th>
                      <th>{t("usage.th.input")}</th>
                      <th>{t("usage.th.output")}</th>
                      <th>{t("usage.th.cache")}</th>
                      <th>{t("usage.th.cost")}</th>
                      <th className="num">{t("usage.th.share")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {byModel.map((m) => (
                      <tr key={m.key}>
                        <td>{m.key ? m.key : t("common.unknown")}</td>
                        <td>{fmtTokens(m.total_tokens ?? null)}</td>
                        <td>{fmtTokens(m.input_tokens)}</td>
                        <td>{fmtTokens(m.output_tokens)}</td>
                        <td>{fmtTokens(m.cached_tokens)}</td>
                        <td>{fmtCost(m.cost_by_currency)}</td>
                        <td className="num">
                          {m.share != null ? `${(m.share * 100).toFixed(1)}%` : "–"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {stackSeriesList.length > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h2>{t("usage.dailyProvider")} <small>{t("usage.dailyProviderSub", { n: Math.min(5, byProvider.length) })}</small></h2>
              </header>
              <div className="panel-body">
                <StackedBars
                  labels={stackLabels}
                  series={stackSeriesList}
                  formatY={fmtTokens}
                />
                <ul className="usage-legend usage-stack-legend">
                  {stackSeriesList.map((s) => (
                    <li key={s.id}>
                      <i className="usage-swatch" style={{ background: s.color }} />
                      {s.name}
                    </li>
                  ))}
                </ul>
              </div>
            </section>
          )}

          <section className="panel">
            <header className="panel-head">
              <h2>{t("usage.detailTitle")} <small>{t("usage.detailSub", { n: daily.length })}</small></h2>
            </header>
            <div className="panel-body">
              <table className="usage-table">
                <thead>
                  <tr>
                    <th>{t("usage.th.dateUtc")}</th>
                    <th>{t("usage.th.records")}</th>
                    <th>{t("usage.th.input")}</th>
                    <th>{t("usage.th.output")}</th>
                    <th>{t("usage.th.cache")}</th>
                    <th>{t("usage.th.cost")}</th>
                  </tr>
                </thead>
                <tbody>
                  {[...daily].reverse().map((d) => (
                    <tr key={d.date}>
                      <td>{d.date}</td>
                      <td>{d.records}</td>
                      <td>{fmtTokens(d.input_tokens)}</td>
                      <td>{fmtTokens(d.output_tokens)}</td>
                      <td>{fmtTokens(d.cached_tokens)}</td>
                      <td>{fmtCost(d.cost_by_currency)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
      </>
      )}
    </>
  );
}

function KpiCard({
  icon,
  tone,
  label,
  value,
}: {
  icon: "message" | "spark" | "refresh" | "dollar" | "layers" | "calendar";
  tone: string;
  label: string;
  value: string;
}) {
  return (
    <article className={`kpi-card ${tone}`}>
      <Icon name={icon} size={33} />
      <div>
        <div className="kpi-label">{label}</div>
        <div className="kpi-value">{value}</div>
      </div>
    </article>
  );
}
