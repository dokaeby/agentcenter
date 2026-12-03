import { useRef, useState, type FormEvent } from "react";
import { ApiError, apiPost } from "../api/client";
import { useApi } from "../api/hooks";
import type { Page } from "../api/metrics";

interface Machine {
  id: string;
  organization_id: string;
  name: string;
  os: string;
  os_version: string;
  device_type: string;
  project_scope: string[];
  version: number | null;
  created_at: string;
  updated_at: string;
}

interface Project {
  id: string;
  organization_id: string;
  name: string;
  status: string;
  version: number | null;
  created_at: string;
  updated_at: string;
}

/** PATCH는 client.ts에 없어 로컬에서 동일 규약으로 구현한다. */
async function apiPatch<T>(path: string, body: unknown, idempotencyKey: string): Promise<T> {
  const res = await fetch(path, {
    method: "PATCH",
    credentials: "same-origin",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      "Idempotency-Key": idempotencyKey,
    },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) throw new ApiError(res.status, `PATCH ${path} -> HTTP ${res.status}`);
  return (await res.json()) as T;
}

interface WriteMessage {
  status: number;
  text: string;
}

function writeMessage(error: unknown, fallback: string): WriteMessage {
  if (error instanceof ApiError) {
    if (error.status === 401) return { status: 401, text: "로그인이 필요합니다." };
    if (error.status === 403) return { status: 403, text: "operator 권한이 필요합니다." };
    if (error.status === 409) return { status: 409, text: "다른 곳에서 먼저 수정되었습니다. 최신 목록을 다시 불러옵니다." };
    return { status: error.status, text: `${fallback} (HTTP ${error.status})` };
  }
  return { status: 0, text: `${fallback}. 네트워크 연결을 확인하세요.` };
}

const MACHINE_LIMIT = 50;
const PROJECT_LIMIT = 200;
const POLL_MS = 30000;
/** 06_API §2 — device_type은 자유 문자열(≤128자)이지만 문서상 구분값은 이 셋. */
const DEVICE_TYPES = ["desktop", "mobile", "server"] as const;

const PROJECT_STATUS_LABELS: Record<string, string> = {
  active: "활성", suspended: "중지", archived: "보관",
};

function dash(value: string | number | null | undefined): string {
  return value == null || value === "" ? "–" : String(value);
}

function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? "–"
    : date.toLocaleString("ko-KR", { hour12: false });
}

/** 프로젝트 상태 → 기존 pill 톤. */
function projectPillClass(status: string): string {
  if (status === "active") return "running";
  if (status === "suspended") return "waiting";
  if (status === "archived") return "end";
  return "start";
}

function deviceTypeOptions(current: string): string[] {
  return current && !(DEVICE_TYPES as readonly string[]).includes(current)
    ? [...DEVICE_TYPES, current]
    : [...DEVICE_TYPES];
}

function WriteNotice({ message }: { message: WriteMessage | null }) {
  if (!message) return null;
  if (message.status === 401) {
    return (
      <p className="notice" role="status">
        로그인이 필요합니다. <a href="/api/v1/auth/oidc/login">로그인</a> 후 다시 시도하세요.
      </p>
    );
  }
  return <p className="notice" role="status">{message.text}</p>;
}

export default function InfraPage() {
  const [machineCursors, setMachineCursors] = useState<string[]>([""]);
  const [editing, setEditing] = useState<Machine | null>(null);
  const [draft, setDraft] = useState({ name: "", os: "", os_version: "", device_type: "desktop", project_ids: [] as string[] });
  const [busy, setBusy] = useState(false);
  const [createMsg, setCreateMsg] = useState<WriteMessage | null>(null);
  const [editMsg, setEditMsg] = useState<WriteMessage | null>(null);
  const [projectMsg, setProjectMsg] = useState<WriteMessage | null>(null);
  const [projectName, setProjectName] = useState("");
  const [projectBusy, setProjectBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  // 같은 본문의 재시도는 같은 Idempotency-Key를 재사용해 응답 유실 시
  // 중복 생성을 막는다. 본문이 바뀌거나 성공하면 새 키를 발급한다.
  const idemKeys = useRef(new Map<string, { body: string; key: string }>());
  const idemKeyFor = (slot: string, body: unknown): string => {
    const json = JSON.stringify(body);
    const cur = idemKeys.current.get(slot);
    if (cur && cur.body === json) return cur.key;
    const next = { body: json, key: crypto.randomUUID() };
    idemKeys.current.set(slot, next);
    return next.key;
  };

  const machineQuery = new URLSearchParams({ limit: String(MACHINE_LIMIT) });
  const cursor = machineCursors.at(-1) ?? "";
  if (cursor) machineQuery.set("cursor", cursor);
  machineQuery.set("r", String(refresh));
  const machines = useApi<Page<Machine>>(`/api/v1/machines?${machineQuery.toString()}`, POLL_MS);

  const projectQuery = new URLSearchParams({ limit: String(PROJECT_LIMIT) });
  projectQuery.set("r", String(refresh));
  const projects = useApi<Page<Project>>(`/api/v1/projects?${projectQuery.toString()}`, POLL_MS);

  const denied = machines.status === 401 || machines.status === 403
    || projects.status === 401 || projects.status === 403;
  if (denied) {
    return (
      <div className="page-head">
        <h1>인프라 <em>관리</em></h1>
        <p className="notice" role="status">
          인프라 정보를 보려면 <a href="/api/v1/auth/oidc/login">로그인</a>하세요.
        </p>
      </div>
    );
  }

  const machineItems = machines.data?.items ?? [];
  const machineNext = machines.data?.next_cursor ?? null;
  const projectItems = projects.data?.items ?? [];
  const projectNames = new Map(projectItems.map((p) => [p.id, p.name]));

  function scopeLabel(machine: Machine): string {
    if (!machine.project_scope.length) return "–";
    return machine.project_scope.map((id) => projectNames.get(id) ?? id).join(", ");
  }

  function startEdit(machine: Machine) {
    setEditing(machine);
    setDraft({
      name: machine.name,
      os: machine.os,
      os_version: machine.os_version,
      device_type: machine.device_type || "desktop",
      project_ids: [...machine.project_scope],
    });
    setEditMsg(null);
    setCreateMsg(null);
  }

  async function saveMachine() {
    if (!editing) return;
    if (!draft.name.trim()) {
      setEditMsg({ status: 422, text: "이름은 필수입니다." });
      return;
    }
    if (editing.version == null) {
      setEditMsg({ status: 0, text: "버전 정보가 없어 저장할 수 없습니다. 목록을 새로 불러온 뒤 다시 시도하세요." });
      return;
    }
    setBusy(true);
    setEditMsg(null);
    try {
      const patchBody = {
        expected_version: editing.version,
        name: draft.name.trim(),
        os: draft.os.trim(),
        os_version: draft.os_version.trim(),
        device_type: draft.device_type,
        project_ids: draft.project_ids,
      };
      await apiPatch<Machine>(
        `/api/v1/machines/${encodeURIComponent(editing.id)}`,
        patchBody,
        idemKeyFor(`machine-patch-${editing.id}`, patchBody),
      );
      idemKeys.current.delete(`machine-patch-${editing.id}`);
      setEditing(null);
      setCreateMsg({ status: 200, text: "머신 정보를 저장했습니다." });
      setRefresh((n) => n + 1);
    } catch (error) {
      const message = writeMessage(error, "머신 저장에 실패했습니다");
      setEditMsg(message);
      if (message.status === 409) {
        setEditing(null);
        setRefresh((n) => n + 1);
      }
    } finally {
      setBusy(false);
    }
  }

  async function createMachine(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const name = String(data.get("name") ?? "").trim();
    if (!name) {
      setCreateMsg({ status: 422, text: "이름은 필수입니다." });
      return;
    }
    const projectIds = data.getAll("project_ids").filter((v): v is string => typeof v === "string" && v !== "");
    const body = {
      name,
      os: String(data.get("os") ?? "").trim(),
      os_version: String(data.get("os_version") ?? "").trim(),
      device_type: String(data.get("device_type") ?? "desktop") || "desktop",
      project_ids: projectIds,
    };
    setBusy(true);
    setCreateMsg(null);
    try {
      await apiPost<Machine>("/api/v1/machines", body, {
        idempotencyKey: idemKeyFor("machine-create", body),
      });
      idemKeys.current.delete("machine-create");
      form.reset();
      setCreateMsg({ status: 201, text: "머신을 등록했습니다." });
      setRefresh((n) => n + 1);
    } catch (error) {
      setCreateMsg(writeMessage(error, "머신 등록에 실패했습니다"));
    } finally {
      setBusy(false);
    }
  }

  async function createProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = projectName.trim();
    if (!name) {
      setProjectMsg({ status: 422, text: "이름은 필수입니다." });
      return;
    }
    setProjectBusy(true);
    setProjectMsg(null);
    try {
      const body = { name };
      await apiPost<Project>("/api/v1/projects", body, {
        idempotencyKey: idemKeyFor("project-create", body),
      });
      idemKeys.current.delete("project-create");
      setProjectName("");
      setProjectMsg({ status: 201, text: "프로젝트를 등록했습니다." });
      setRefresh((n) => n + 1);
    } catch (error) {
      setProjectMsg(writeMessage(error, "프로젝트 등록에 실패했습니다"));
    } finally {
      setProjectBusy(false);
    }
  }

  return (
    <>
      <div className="page-head">
        <h1>인프라 <em>관리</em></h1>
        <p>등록 머신과 프로젝트를 조회·관리합니다. 30초마다 자동 갱신됩니다.</p>
      </div>

      <section className="panel">
        <header className="panel-head">
          <h2>머신 목록 <small>– 등록된 실행 머신</small></h2>
        </header>
        <div className="work-controls">
          {(machineCursors.length > 1 || machineNext) && (
            <>
              <button
                disabled={machineCursors.length < 2 || machines.loading}
                onClick={() => setMachineCursors(machineCursors.slice(0, -1))}
              >
                이전
              </button>
              <button
                disabled={!machineNext || machines.loading}
                onClick={() => { if (machineNext) setMachineCursors([...machineCursors, machineNext]); }}
              >
                다음
              </button>
            </>
          )}
        </div>
        <div className="panel-body">
          {machines.loading && !machines.data ? (
            <p className="empty" role="status">불러오는 중입니다.</p>
          ) : machines.error && !machines.data ? (
            <p className="empty" role="status">머신 목록을 불러오지 못했습니다.</p>
          ) : machineItems.length === 0 ? (
            <p className="empty">등록된 머신이 없습니다.</p>
          ) : (
            <table className="usage-table">
              <thead>
                <tr>
                  <th>이름</th>
                  <th>OS</th>
                  <th>유형</th>
                  <th>프로젝트</th>
                  <th>생성</th>
                  <th>수정</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {machineItems.map((machine) => (
                  <tr key={machine.id} aria-selected={editing?.id === machine.id}>
                    <td>{dash(machine.name)}</td>
                    <td>{[machine.os, machine.os_version].filter(Boolean).join(" ") || "–"}</td>
                    <td>{dash(machine.device_type)}</td>
                    <td title={scopeLabel(machine)} style={{ overflowWrap: "anywhere" }}>
                      {machine.project_scope.length ? `${machine.project_scope.length}개` : "–"}
                    </td>
                    <td style={{ whiteSpace: "nowrap" }}>{fmtTime(machine.created_at)}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{fmtTime(machine.updated_at)}</td>
                    <td>
                      <button onClick={() => startEdit(machine)}>수정</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {machines.error && machines.data && (
            <p className="notice" role="status">최신 갱신에 실패했습니다. 마지막으로 불러온 목록이 표시됩니다.</p>
          )}

          <form className="work-controls" onSubmit={createMachine} aria-label="머신 등록">
            <label>
              이름 <input name="name" required maxLength={200} placeholder="필수" aria-label="머신 이름" />
            </label>
            <label>
              OS <input name="os" maxLength={128} placeholder="예: macOS" aria-label="운영체제" />
            </label>
            <label>
              버전 <input name="os_version" maxLength={128} placeholder="예: 15.1" aria-label="OS 버전" />
            </label>
            <label>
              유형{" "}
              <select name="device_type" defaultValue="desktop" aria-label="기기 유형">
                {DEVICE_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            </label>
            <label>
              프로젝트{" "}
              <select name="project_ids" multiple size={3} aria-label="프로젝트 범위" style={{ minWidth: 140 }}>
                {projectItems.map((p) => (
                  <option key={p.id} value={p.id}>{p.name}</option>
                ))}
              </select>
            </label>
            <button type="submit" disabled={busy}>등록</button>
          </form>
          <WriteNotice message={createMsg} />
        </div>
      </section>

      {editing && (
        <section className="panel">
          <header className="panel-head">
            <h2>
              머신 수정 <small>– {editing.name} (버전 {dash(editing.version)})</small>
            </h2>
            <button className="panel-link" onClick={() => setEditing(null)}>닫기</button>
          </header>
          <div className="panel-body">
            <form
              className="work-controls"
              onSubmit={(event) => { event.preventDefault(); void saveMachine(); }}
              aria-label="머신 수정"
            >
              <label>
                이름 <input value={draft.name} maxLength={200} onChange={(e) => setDraft({ ...draft, name: e.target.value })} aria-label="머신 이름" />
              </label>
              <label>
                OS <input value={draft.os} maxLength={128} onChange={(e) => setDraft({ ...draft, os: e.target.value })} aria-label="운영체제" />
              </label>
              <label>
                버전 <input value={draft.os_version} maxLength={128} onChange={(e) => setDraft({ ...draft, os_version: e.target.value })} aria-label="OS 버전" />
              </label>
              <label>
                유형{" "}
                <select
                  value={draft.device_type}
                  onChange={(e) => setDraft({ ...draft, device_type: e.target.value })}
                  aria-label="기기 유형"
                >
                  {deviceTypeOptions(editing.device_type || draft.device_type).map((t) => (
                    <option key={t} value={t}>{t}</option>
                  ))}
                </select>
              </label>
              <label>
                프로젝트{" "}
                <select
                  multiple
                  size={3}
                  value={draft.project_ids}
                  onChange={(e) =>
                    setDraft({ ...draft, project_ids: [...e.target.selectedOptions].map((o) => o.value) })
                  }
                  aria-label="프로젝트 범위"
                  style={{ minWidth: 140 }}
                >
                  {projectItems.map((p) => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </select>
              </label>
              <button type="submit" disabled={busy}>저장</button>
            </form>
            <WriteNotice message={editMsg} />
          </div>
        </section>
      )}

      <section className="panel">
        <header className="panel-head">
          <h2>프로젝트 목록 <small>– 최대 {PROJECT_LIMIT}개 표시</small></h2>
        </header>
        <div className="panel-body">
          {projects.loading && !projects.data ? (
            <p className="empty" role="status">불러오는 중입니다.</p>
          ) : projects.error && !projects.data ? (
            <p className="empty" role="status">프로젝트 목록을 불러오지 못했습니다.</p>
          ) : projectItems.length === 0 ? (
            <p className="empty">등록된 프로젝트가 없습니다.</p>
          ) : (
            <table className="usage-table">
              <thead>
                <tr>
                  <th>이름</th>
                  <th>상태</th>
                  <th>생성</th>
                  <th>수정</th>
                </tr>
              </thead>
              <tbody>
                {projectItems.map((project) => (
                  <tr key={project.id}>
                    <td>{dash(project.name)}</td>
                    <td>
                      <span className={`pill ${projectPillClass(project.status)}`}>
                        {PROJECT_STATUS_LABELS[project.status] ?? project.status}
                      </span>
                    </td>
                    <td style={{ whiteSpace: "nowrap" }}>{fmtTime(project.created_at)}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{fmtTime(project.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {projects.error && projects.data && (
            <p className="notice" role="status">최신 갱신에 실패했습니다. 마지막으로 불러온 목록이 표시됩니다.</p>
          )}

          <form className="work-controls" onSubmit={createProject} aria-label="프로젝트 등록">
            <label>
              이름 <input value={projectName} maxLength={200} onChange={(e) => setProjectName(e.target.value)} placeholder="필수" aria-label="프로젝트 이름" />
            </label>
            <button type="submit" disabled={projectBusy}>등록</button>
          </form>
          <WriteNotice message={projectMsg} />
        </div>
      </section>
    </>
  );
}
