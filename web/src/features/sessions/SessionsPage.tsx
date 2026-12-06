import { useState } from "react";
import { useApi, useCursorStack } from "../../api/hooks";
import type { Page, RunView } from "../../api/types";
import {
  dash,
  FieldTable,
  fmtTime,
  modelOf,
  RUN_STATUS_LABELS,
  runPillClass,
} from "../../components/common";
import { t } from "../../i18n";
import { Pager } from "../../components/Pager";
import { MachineField } from "../infra/MachineDirectory";
import { sessionsApi, SESSIONS_LIMIT, SESSIONS_POLL_MS, type SessionView } from "./api";
import {
  agentLabel,
  currentSession,
  SESSION_STATUS_LABELS,
  sessionLabel,
  sessionPillClass,
} from "./model";

const SESSION_STATUS_KEYS = ["", "active", "ended"] as const;

export default function SessionsPage() {
  const [status, setStatus] = useState("");
  const [clientDraft, setClientDraft] = useState("");
  const [clientName, setClientName] = useState("");
  const { cursor, canPrev, push, pop, reset } = useCursorStack();
  const [selected, setSelected] = useState<SessionView | null>(null);

  const list = useApi<Page<SessionView>>(
    sessionsApi.list({ status, clientName, cursor }),
    SESSIONS_POLL_MS,
  );

  // runs의 session_id 필터는 외부/내부 id 모두 허용 — 외부 id 우선.
  const sessionKey = selected ? selected.external_session_id || selected.id : "";
  const runs = useApi<Page<RunView>>(
    selected ? sessionsApi.runsForSession(sessionKey) : null,
    SESSIONS_POLL_MS,
  );

  const denied = list.status === 401 || list.status === 403 || runs.status === 401 || runs.status === 403;
  if (denied) {
    return (
      <div className="page-head">
        <h1>{t("sessions.titlePre")}<em>{t("sessions.titleEm")}</em></h1>
        <p className="notice" role="status">
          {t("sessions.loginPre")}<a href="/api/v1/auth/oidc/login">{t("common.login")}</a>{t("sessions.loginPost")}
        </p>
      </div>
    );
  }

  const items = list.data?.items ?? [];
  const next = list.data?.next_cursor ?? null;
  const runItems = runs.data?.items ?? [];
  const current = currentSession(items, selected);

  return (
    <>
      <div className="page-head">
        <h1>{t("sessions.titlePre")}<em>{t("sessions.titleEm")}</em></h1>
        <p>{t("sessions.desc")}</p>
      </div>

      <section className="panel">
        <header className="panel-head">
          <h2>{t("sessions.listTitle")} <small>{t("sessions.listSub")}</small></h2>
        </header>
        <div className="work-controls">
          <label>
            {t("sessions.statusLabel")}{" "}
            <select
              value={status}
              onChange={(event) => {
                setStatus(event.target.value);
                reset();
              }}
              aria-label={t("sessions.statusFilter")}
            >
              {SESSION_STATUS_KEYS.map((value) => (
                <option key={value} value={value}>
                  {value === "" ? t("common.all") : SESSION_STATUS_LABELS[value] ?? value}
                </option>
              ))}
            </select>
          </label>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              setClientName(clientDraft.trim());
              reset();
            }}
          >
            <label>
              {t("sessions.client")}{" "}
              <input
                type="search"
                value={clientDraft}
                onChange={(event) => setClientDraft(event.target.value)}
                placeholder="client_name"
                aria-label={t("sessions.clientAria")}
              />
            </label>
            <button type="submit">{t("common.apply")}</button>
          </form>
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
            <p className="empty" role="status">{t("sessions.listFail")}</p>
          ) : items.length === 0 ? (
            <p className="empty">
              {status || clientName
                ? t("sessions.emptyFiltered")
                : t("sessions.empty")}
            </p>
          ) : (
            <table className="usage-table">
              <thead>
                <tr>
                  <th>{t("sessions.th.session")}</th>
                  <th>{t("sessions.th.agent")}</th>
                  <th>{t("sessions.th.project")}</th>
                  <th>{t("sessions.th.status")}</th>
                  <th className="num">{t("sessions.th.runCount")}</th>
                  <th>{t("sessions.th.started")}</th>
                  <th>{t("sessions.th.lastActivity")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr
                    key={item.id}
                    onClick={() => setSelected(item)}
                    style={{ cursor: "pointer" }}
                    aria-selected={selected?.id === item.id}
                  >
                    <td title={item.id}>{sessionLabel(item)}</td>
                    <td title={item.client_name ?? ""}>{agentLabel(item)}</td>
                    <td>{dash(item.project_id)}</td>
                    <td>
                      <span className={`pill ${sessionPillClass(item.status)}`}>
                        {SESSION_STATUS_LABELS[item.status] ?? item.status}
                      </span>
                    </td>
                    <td className="num">{dash(item.run_count)}</td>
                    <td>{fmtTime(item.started_at)}</td>
                    <td>{fmtTime(item.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {list.error && list.data && (
            <p className="notice" role="status">{t("common.staleList")}</p>
          )}
        </div>
      </section>

      {current && (
        <section className="panel">
          <header className="panel-head">
            <h2>
              {t("sessions.detailTitle")} <small>– {sessionLabel(current)}</small>
            </h2>
            <button className="panel-link" onClick={() => setSelected(null)}>{t("common.close")}</button>
          </header>
          <div className="panel-body">
            <h3 style={{ fontSize: 14, margin: "8px 0 4px" }}>{t("sessions.sectionInfo")}</h3>
            <FieldTable rows={[
              [t("sessions.f.internalId"), current.id],
              [t("sessions.f.externalSessionId"), dash(current.external_session_id)],
              [t("sessions.f.agent"), agentLabel(current)],
              [t("sessions.f.client"), dash(current.client_name)],
              [t("sessions.f.machine"), <MachineField key="m" id={current.machine_id} />],
              [t("sessions.f.project"), dash(current.project_id)],
              [t("sessions.f.status"), SESSION_STATUS_LABELS[current.status] ?? current.status],
              [t("sessions.f.runCount"), dash(current.run_count)],
              [t("sessions.f.started"), fmtTime(current.started_at)],
              [t("sessions.f.ended"), fmtTime(current.ended_at)],
              [t("sessions.f.created"), fmtTime(current.created_at)],
              [t("sessions.f.updated"), fmtTime(current.updated_at)],
            ]} />

            <h3 style={{ fontSize: 14, margin: "12px 0 4px" }}>
              {t("sessions.runsTitle")} <small>{t("sessions.runsSub", { n: SESSIONS_LIMIT })}</small>
            </h3>
            {runs.loading && !runs.data ? (
              <p className="empty" role="status">{t("sessions.runsLoading")}</p>
            ) : runs.error && !runs.data ? (
              <p className="empty" role="status">{t("sessions.runsFail")}</p>
            ) : runItems.length === 0 ? (
              <p className="empty">{t("sessions.runsEmpty")}</p>
            ) : (
              <table className="usage-table">
                <thead>
                  <tr>
                    <th>{t("sessions.th.status")}</th>
                    <th>{t("sessions.th.workId")}</th>
                    <th>{t("sessions.th.model")}</th>
                    <th>{t("sessions.th.lastSeen")}</th>
                  </tr>
                </thead>
                <tbody>
                  {runItems.map((run) => (
                    <tr key={run.id}>
                      <td>
                        <span className={`pill ${runPillClass(run.status)}`}>
                          {RUN_STATUS_LABELS[run.status] ?? run.status}
                        </span>
                      </td>
                      <td title={run.external_run_id ?? run.id}>
                        {run.external_run_id || run.id}
                      </td>
                      <td title={modelOf(run)}>{modelOf(run)}</td>
                      <td>{fmtTime(run.last_observed_at || run.updated_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {runs.error && runs.data && (
              <p className="notice" role="status">{t("sessions.runsStale")}</p>
            )}
          </div>
        </section>
      )}
    </>
  );
}
