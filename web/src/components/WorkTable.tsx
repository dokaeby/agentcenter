import { useState } from "react";
import { active, terminal, type Run } from "../api/metrics";
import { labelMap, t } from "../i18n";
import { Icon } from "./icons";

const columnKeys = ["work.col.id", "work.col.label", "work.col.agent", "work.col.stage", "work.col.status", "work.col.progress", "work.col.elapsed"] as const;

const filterKeys = ["all", "start", "running", "end"] as const;
const filterLabels: Record<string, string> = labelMap(filterKeys, "work.filter");

const statusKeys = ["queued", "running", "waiting_input", "waiting_approval", "completed", "failed", "cancelled", "idle", "unknown"] as const;
const statuses: Record<string, string> = labelMap(statusKeys, "work.status");

export interface WorkRow {
  id: string;
  label: string;
  agent: string;
  stage: string;
  status: "start" | "running" | "end";
  progress: number | null;
  elapsed: string;
}

export function elapsed(from: string, to: string | number): string {
  const seconds = Math.floor(((typeof to === "number" ? to : Date.parse(to)) - Date.parse(from)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return "–";
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((part) => String(part).padStart(2, "0")).join(":");
}

export function toWorkRow(run: Run, machine?: string): WorkRow {
  const ended = terminal.has(run.status);
  const client = run.client_name === "codex-desktop" ? `Codex · ${t("agent.desktop")}`
    : run.client_name === "codex-unknown" ? `Codex · ${t("agent.surfaceUnknown")}`
    : run.client_name;
  const agent = [client, machine].filter(Boolean).join(" · ") || "–";
  return {
    id: run.id,
    label: run.external_run_id || run.session_external_id || run.id,
    agent,
    stage: statuses[run.status] ?? run.status,
    status: ended ? "end" : active.has(run.status) ? "running" : "start",
    progress: run.status === "completed" ? 100 : null,
    elapsed: elapsed(run.created_at, ended ? run.last_observed_at || run.updated_at : Date.now()),
  };
}

export default function WorkTable({ rows, hasMore }: { rows: WorkRow[]; hasMore: boolean }) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<(typeof filterKeys)[number]>("all");
  const visible = rows.filter((row) => (filter === "all" || filter === row.status) &&
    [row.id, row.label, row.agent, row.stage].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const count = (status: WorkRow["status"]) => rows.filter((row) => row.status === status).length;
  const columns = columnKeys.map((key) => t(key));
  const statusFilterLabels = filterKeys.map((key) => ({ key, label: filterLabels[key] }));
  const rowStatusLabels: Record<string, string> = labelMap(["start", "running", "end"] as const, "work.filter");

  return <section className="panel work-panel">
    <header className="panel-head"><h2>{t("work.title")}</h2><small>{t("work.summary", { total: `${rows.length}${hasMore ? "+" : ""}`, start: count("start"), run: count("running"), end: count("end") })}</small></header>
    <div className="work-controls">
      <label className="search"><Icon name="search" size={16} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t("work.search")} aria-label={t("work.search")} /></label>
      {statusFilterLabels.map(({ key, label }) => <button key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>{label}</button>)}
    </div>
    <div className="work-scroll">
      <table aria-label={t("work.tableAria")} role="table">
        <thead><tr>{columns.map((heading) => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
        <tbody role="rowgroup">{visible.map((row) => <tr key={row.id} role="row">
          {[row.id, row.label, row.agent, row.stage].map((value, index) =>
            <td key={columns[index]} role="cell" title={value} data-label={columns[index]}>{value}</td>,
          )}
          <td role="cell" data-label={columns[4]}><span className={`pill ${row.status}`}>{rowStatusLabels[row.status]}</span></td>
          <td role="cell" data-label={columns[5]}>{row.progress == null ? "–" : <>{row.progress}%<progress aria-label={t("work.progressAria", { label: row.label })} max={100} value={row.progress} /></>}</td>
          <td role="cell" data-label={columns[6]}>{row.elapsed}</td>
        </tr>)}</tbody>
      </table>
      {visible.length === 0 && <p className="empty">{t("work.empty")}</p>}
    </div>
  </section>;
}
