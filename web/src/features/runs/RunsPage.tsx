import { useEffect, useState } from "react";
import { useApi, useCursorStack } from "../../api/hooks";
import type { Page, RunView } from "../../api/types";
import {
  dash,
  FieldTable,
  fmtTime,
  fmtTokens,
  modelOf,
  RUN_STATUSES,
  RUN_STATUS_LABELS,
  runPillClass,
} from "../../components/common";
import { t } from "../../i18n";
import { Pager } from "../../components/Pager";
import { runsApi, RUNS_POLL_MS, type RunDetail } from "./api";
import { fmtCost, payloadSummary, pick, pickTime, sortHistory } from "./model";

export default function RunsPage() {
  const [status, setStatus] = useState("");
  const { cursor, canPrev, push, pop, reset } = useCursorStack();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [goneNotice, setGoneNotice] = useState(false);

  const list = useApi<Page<RunView>>(
    runsApi.list({ status, cursor }),
    RUNS_POLL_MS,
  );

  const detail = useApi<RunDetail>(
    selectedId ? runsApi.detail(selectedId) : null,
    RUNS_POLL_MS,
  );

  // 삭제된 run을 계속 폴링하지 않도록 404면 선택을 해제하고 안내를 한 번 표시.
  useEffect(() => {
    if (detail.status === 404 && selectedId) {
      setSelectedId(null);
      setGoneNotice(true);
    }
  }, [detail.status, selectedId]);

  const denied = list.status === 401 || list.status === 403 || detail.status === 401 || detail.status === 403;
  if (denied) {
    return (
      <div className="page-head">
        <h1>{t("runs.titlePre")}<em>{t("runs.titleEm")}</em></h1>
        <p className="notice" role="status">
          {t("runs.loginPre")}<a href="/api/v1/auth/oidc/login">{t("common.login")}</a>{t("runs.loginPost")}
        </p>
      </div>
    );
  }

  const items = list.data?.items ?? [];
  const next = list.data?.next_cursor ?? null;
  const run = detail.data?.run ?? null;
  const history = sortHistory(detail.data?.history ?? []);

  return (
    <>
      <div className="page-head">
        <h1>{t("runs.titlePre")}<em>{t("runs.titleEm")}</em></h1>
        <p>{t("runs.desc")}</p>
      </div>

      <section className="panel">
        <header className="panel-head">
          <h2>{t("runs.listTitle")} <small>{t("runs.listSub")}</small></h2>
        </header>
        <div className="work-controls">
          <label>
            {t("runs.f.status")}{" "}
            <select
              value={status}
              onChange={(event) => {
                setStatus(event.target.value);
                reset();
              }}
              aria-label={t("runs.statusFilter")}
            >
              <option value="">{t("common.all")}</option>
              {RUN_STATUSES.map((key) => (
                <option key={key} value={key}>{RUN_STATUS_LABELS[key]}</option>
              ))}
            </select>
          </label>
          {(canPrev || next) && (
            <Pager
              canPrev={canPrev}
              canNext={Boolean(next)}
              loading={list.loading}
              onPrev={pop}
              onNext={() => push(next)}
            />
          )}
        </div>
        <div className="panel-body">
          {list.loading && !list.data ? (
            <p className="empty" role="status">{t("common.loading")}</p>
          ) : list.error && !list.data ? (
            <p className="empty" role="status">{t("runs.listFail")}</p>
          ) : items.length === 0 ? (
            <p className="empty">
              {status
                ? t("runs.emptyStatus", { status: RUN_STATUS_LABELS[status] ?? status })
                : t("runs.empty")}
            </p>
          ) : (
            <table className="usage-table">
              <thead>
                <tr>
                  <th>{t("runs.f.status")}</th>
                  <th>{t("runs.th.workId")}</th>
                  <th>{t("runs.f.client")}</th>
                  <th>{t("runs.f.model")}</th>
                  <th>{t("runs.th.session")}</th>
                  <th>{t("runs.f.lastObserved")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr
                    key={item.id}
                    onClick={() => { setSelectedId(item.id); setGoneNotice(false); }}
                    style={{ cursor: "pointer" }}
                    aria-selected={selectedId === item.id}
                  >
                    <td>
                      <span className={`pill ${runPillClass(item.status)}`}>
                        {RUN_STATUS_LABELS[item.status] ?? item.status}
                      </span>
                    </td>
                    <td title={item.external_run_id ?? item.id}>
                      {dash(item.external_run_id) !== "–" ? item.external_run_id : item.id}
                    </td>
                    <td>{dash(item.client_name)}</td>
                    <td title={modelOf(item)}>{modelOf(item)}</td>
                    <td title={item.session_external_id ?? ""}>{dash(item.session_external_id)}</td>
                    <td>{fmtTime(item.last_observed_at || item.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {list.error && list.data && (
            <p className="notice" role="status">{t("common.staleList")}</p>
          )}
          {goneNotice && (
            <p className="notice" role="status">{t("runs.goneNotice")}</p>
          )}
        </div>
      </section>

      {selectedId && (
        <section className="panel">
          <header className="panel-head">
            <h2>
              {t("runs.detailTitle")} <small>– {run ? (run.external_run_id || run.id) : selectedId}</small>
            </h2>
            <button className="panel-link" onClick={() => setSelectedId(null)}>{t("common.close")}</button>
          </header>
          <div className="panel-body">
            {detail.loading && !detail.data ? (
              <p className="empty" role="status">{t("runs.detailLoading")}</p>
            ) : detail.error && !detail.data ? (
              <p className="empty" role="status">{t("runs.detailFail")}</p>
            ) : run ? (
              <>
                <h3 style={{ fontSize: 14, margin: "8px 0 4px" }}>{t("runs.sectionRun")}</h3>
                <FieldTable rows={[
                  [t("runs.f.internalId"), run.id],
                  [t("runs.f.externalRunId"), dash(run.external_run_id)],
                  [t("runs.f.status"), RUN_STATUS_LABELS[run.status] ?? run.status],
                  [t("runs.f.model"), modelOf(run)],
                  [t("runs.f.requestedModel"), dash(run.requested_model)],
                  [t("runs.f.responseModel"), dash(run.response_model)],
                  [t("runs.f.modelMatch"), run.requested_model && run.response_model
                    ? t(run.requested_model === run.response_model
                      ? "runs.modelMatch.yes" : "runs.modelMatch.no")
                    : t("runs.modelMatch.unknown")],
                  [t("runs.f.modelEvidence"), dash(run.model_evidence)],
                  [t("runs.f.project"), dash(run.project_id)],
                  [t("runs.f.machine"), dash(run.machine_id)],
                  [t("runs.f.snapshot"), dash(run.snapshot_id)],
                  [t("runs.f.version"), dash(run.version)],
                  [t("runs.f.lastSource"), run.last_source_epoch || run.last_source_sequence != null
                    ? `${dash(run.last_source_epoch)}#${dash(run.last_source_sequence)}`
                    : "–"],
                  [t("runs.f.created"), fmtTime(run.created_at)],
                  [t("runs.f.updated"), fmtTime(run.updated_at)],
                  [t("runs.f.lastObserved"), fmtTime(run.last_observed_at)],
                ]} />

                <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>{t("runs.sectionSession")}</h3>
                <FieldTable rows={[
                  [t("runs.f.sessionId"), dash(run.session_id)],
                  [t("runs.f.externalSessionId"), dash(run.session_external_id)],
                  [t("runs.f.sessionProject"), pick(detail.data!.session, "project_id")],
                  [t("runs.f.sessionStart"), pickTime(detail.data!.session, "started_at")],
                  [t("runs.f.sessionEnd"), pickTime(detail.data!.session, "ended_at")],
                  [t("runs.f.agent"), pick(detail.data!.agent, "display_name") !== "–" ? pick(detail.data!.agent, "display_name") : pick(detail.data!.agent, "client_name")],
                  [t("runs.f.client"), pick(detail.data!.agent, "client_name")],
                  [t("runs.f.provider"), pick(detail.data!.agent, "provider_family")],
                  [t("runs.f.modelLabel"), pick(detail.data!.agent, "model_label")],
                  [t("runs.f.registration"), pick(detail.data!.agent, "registration_mode")],
                  [t("runs.f.lastConfirmed"), pickTime(detail.data!.agent, "last_confirmed_at")],
                ]} />

                <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>{t("runs.sectionSnapshot")}</h3>
                <FieldTable rows={[
                  [t("runs.f.snapshotId"), dash(detail.data!.configuration.snapshot_id)],
                  [t("runs.f.configHash"), dash(detail.data!.configuration.configuration_hash)],
                  [t("runs.f.machine"), dash(detail.data!.configuration.machine_id)],
                  [t("runs.f.observedAt"), fmtTime(detail.data!.configuration.observed_at)],
                ]} />

                <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>
                  {t("runs.usageTitle")} <small>{t("runs.usageSub", { n: detail.data!.usage.length })}</small>
                </h3>
                {detail.data!.usage.length === 0 ? (
                  <p className="empty">{t("runs.usageEmpty")}</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>{t("runs.th.timeUtc")}</th>
                        <th className="num">{t("runs.th.input")}</th>
                        <th className="num">{t("runs.th.output")}</th>
                        <th className="num">{t("runs.th.cache")}</th>
                        <th>{t("runs.th.cost")}</th>
                        <th>{t("runs.th.evidence")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.data!.usage.map((u) => (
                        <tr key={u.id}>
                          <td>{fmtTime(u.created_at)}</td>
                          <td className="num">{fmtTokens(u.input_tokens)}</td>
                          <td className="num">{fmtTokens(u.output_tokens)}</td>
                          <td className="num">{fmtTokens(u.cached_tokens)}</td>
                          <td>{fmtCost(u.estimated_cost, u.currency)}</td>
                          <td>{dash(u.evidence)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}

                <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>
                  {t("runs.eventsTitle")} <small>{t("runs.eventsSub", { n: history.length })}</small>
                </h3>
                {history.length === 0 ? (
                  <p className="empty">{t("runs.eventsEmpty")}</p>
                ) : (
                  <table className="usage-table">
                    <thead>
                      <tr>
                        <th>{t("runs.th.timeUtc")}</th>
                        <th>{t("runs.th.type")}</th>
                        <th>{t("runs.th.payload")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {history.map((event) => (
                        <tr key={event.id}>
                          <td style={{ whiteSpace: "nowrap" }}>{fmtTime(event.occurred_at || event.received_at)}</td>
                          <td>{dash(event.type)}</td>
                          <td title={payloadSummary(event.payload)} style={{ overflowWrap: "anywhere" }}>
                            {payloadSummary(event.payload)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                {detail.error && (
                  <p className="notice" role="status">{t("common.staleDetail")}</p>
                )}
              </>
            ) : null}
          </div>
        </section>
      )}
    </>
  );
}
