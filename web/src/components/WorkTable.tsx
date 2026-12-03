import { useState } from "react";
import { active, terminal, type Run } from "../api/metrics";
import { Icon } from "./icons";

const columns = ["작업 ID", "작업 명세", "담당", "현재 단계", "상태", "진행률", "경과"];

const labels = { all: "전체", start: "시작", running: "진행", end: "종료" };
const statuses: Record<string, string> = {
  queued: "대기열", running: "실행 중", waiting_input: "입력 대기", waiting_approval: "승인 대기",
  completed: "완료", failed: "실패", cancelled: "취소", idle: "대기", unknown: "미확인",
};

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

export function toWorkRow(run: Run): WorkRow {
  const ended = terminal.has(run.status);
  return {
    id: run.id,
    label: run.external_run_id || run.session_external_id || run.id,
    agent: run.client_name || "–",
    stage: statuses[run.status] ?? run.status,
    status: ended ? "end" : active.has(run.status) ? "running" : "start",
    progress: run.status === "completed" ? 100 : null,
    elapsed: elapsed(run.created_at, ended ? run.last_observed_at || run.updated_at : Date.now()),
  };
}

export default function WorkTable({ rows, hasMore }: { rows: WorkRow[]; hasMore: boolean }) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<keyof typeof labels>("all");
  const visible = rows.filter((row) => (filter === "all" || filter === row.status) &&
    [row.id, row.label, row.agent, row.stage].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const count = (status: WorkRow["status"]) => rows.filter((row) => row.status === status).length;

  return <section className="panel work-panel">
    <header className="panel-head"><h2>실행 중인 작업 명세</h2><small>총 {rows.length}{hasMore ? "+" : ""} · 시작 {count("start")} · 진행 {count("running")} · 종료 {count("end")}</small></header>
    <div className="work-controls">
      <label className="search"><Icon name="search" size={16} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="작업 검색" aria-label="작업 검색" /></label>
      {(Object.keys(labels) as (keyof typeof labels)[]).map((key) => <button key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>{labels[key]}</button>)}
    </div>
    <div className="work-scroll">
      <table aria-label="작업 명세" role="table">
        <thead><tr>{columns.map((heading) => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
        <tbody role="rowgroup">{visible.map((row) => <tr key={row.id} role="row">
          {[row.id, row.label, row.agent, row.stage].map((value, index) =>
            <td key={columns[index]} role="cell" title={value} data-label={columns[index]}>{value}</td>,
          )}
          <td role="cell" data-label={columns[4]}><span className={`pill ${row.status}`}>{labels[row.status]}</span></td>
          <td role="cell" data-label={columns[5]}>{row.progress == null ? "–" : <>{row.progress}%<progress aria-label={`${row.label} 진행률`} max={100} value={row.progress} /></>}</td>
          <td role="cell" data-label={columns[6]}>{row.elapsed}</td>
        </tr>)}</tbody>
      </table>
      {visible.length === 0 && <p className="empty">표시할 작업이 없습니다.</p>}
    </div>
  </section>;
}
