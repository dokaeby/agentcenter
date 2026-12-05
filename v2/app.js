// AgentCenter v2 — local-collector-fed dashboard. Vanilla JS, no build step.
const POLL_MS = 15000;
const ACTIVE = new Set(["running", "waiting_input", "waiting_approval"]);
let timer = null;
let authFailed = false;

const $ = (id) => document.getElementById(id);
const STATUS_KO = {
  unknown: "미확인", idle: "대기", queued: "큐", running: "실행 중",
  waiting_input: "입력 대기", waiting_approval: "승인 대기",
  completed: "완료", failed: "실패", cancelled: "취소",
  online: "온라인", offline: "오프라인", stale: "지연", unregistered: "미등록",
  fresh: "정상", none: "미보고",
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}
function label(status) { return STATUS_KO[status] ?? status ?? "–"; }
function pill(status) {
  const tone = esc(status || "unknown");
  return `<span class="pill ${tone}">${esc(label(status))}</span>`;
}
function time(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "–" : d.toLocaleString();
}
function num(value) { return value == null ? "–" : Number(value).toLocaleString(); }

async function getJson(path) {
  const res = await fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" } });
  if (res.status === 401 || res.status === 403) {
    const err = new Error("unauthorized");
    err.status = res.status;
    throw err;
  }
  if (!res.ok) throw new Error(`${path} -> HTTP ${res.status}`);
  return res.json();
}

function notice(text) {
  const el = $("notice");
  if (!text) { el.hidden = true; el.textContent = ""; return; }
  el.hidden = false;
  el.innerHTML = text;
}

function renderMachines(items, details) {
  if (!items.length) { $("machines").innerHTML = `<p class="empty">등록된 머신이 없습니다.</p>`; return; }
  const rows = items.map((m) => {
    const detail = details[m.id] || {};
    const status = detail.collector_status || null;
    const sources = status?.sources || {};
    const chips = Object.entries(sources)
      .map(([id, s]) => `${esc(id)}:${esc(s?.state || "?")}`)
      .join(" · ") || "–";
    const pending = status?.skill_actions?.pending;
    return `<tr>
      <td>${esc(m.name)}</td>
      <td>${esc(m.os || "–")}</td>
      <td><span class="dot ${esc(m.staleness || "none")}"></span>${esc(label(m.staleness || "none"))}</td>
      <td>${esc(status?.agent_version || "–")}</td>
      <td class="wrap">${chips}</td>
      <td>${pending == null ? "–" : num(pending)}</td>
      <td>${time(m.collector_status_at)}</td>
    </tr>`;
  }).join("");
  $("machines").innerHTML = `<table><thead><tr>
    <th>머신</th><th>OS</th><th>수집기</th><th>버전</th><th>소스</th><th>스킬 큐</th><th>마지막 보고</th>
  </tr></thead><tbody>${rows}</tbody></table>`;
}

const PROVIDER_BY_CLIENT = [
  [/claude|anthropic/i, "Anthropic"],
  [/codex|openai|gpt/i, "OpenAI"],
  [/opencode/i, "OpenCode"],
  [/gemini|google/i, "Google"],
  [/grok|xai/i, "xAI"],
  [/cursor/i, "Cursor"],
  [/devin/i, "Devin"],
];
function providerName(agent) {
  if (agent.provider_family) return agent.provider_family;
  const hay = `${agent.client_name || ""} ${agent.model_label || ""} ${agent.response_model || ""}`;
  for (const [re, name] of PROVIDER_BY_CLIENT) if (re.test(hay)) return name;
  return "–";
}

function renderAgents(data, runs) {
  const items = data.items || [];
  const runByAgent = new Map();
  for (const run of runs?.items || []) {
    if (run.agent_id && !runByAgent.has(run.agent_id)) runByAgent.set(run.agent_id, run);
  }
  $("agents-sub").textContent = `${items.length}건`;
  if (!items.length) { $("agents").innerHTML = `<p class="empty">관측된 에이전트가 없습니다.</p>`; return; }
  const rows = items.map((a) => `<tr>
    <td>${esc(a.display_name || a.client_name || a.id)}</td>
    <td>${esc(a.client_name || "–")}</td>
    <td>${esc(providerName(a))}</td>
    <td>${esc(a.response_model || a.model_label || runByAgent.get(a.id)?.response_model || runByAgent.get(a.id)?.requested_model || "–")}</td>
    <td>${pill(a.connection_state)}</td>
    <td>${esc(label(a.reported_work_status || a.connection_state))}</td>
    <td>${time(a.last_seen_at)}</td>
  </tr>`).join("");
  $("agents").innerHTML = `<table><thead><tr>
    <th>이름</th><th>클라이언트</th><th>프로바이더</th><th>모델</th><th>연결</th><th>작업 상태</th><th>마지막 확인</th>
  </tr></thead><tbody>${rows}</tbody></table>`;
}

function renderRuns(data) {
  const items = data.items || [];
  $("runs-sub").textContent = `${items.length}건`;
  if (!items.length) { $("runs").innerHTML = `<p class="empty">실행이 없습니다.</p>`; return; }
  const rows = items.map((r) => `<tr>
    <td title="${esc(r.id)}">${esc(r.external_run_id || r.id)}</td>
    <td>${esc(r.client_name || "–")}</td>
    <td>${pill(r.status)}</td>
    <td>${esc(r.response_model || r.requested_model || "–")}</td>
    <td>${time(r.last_observed_at || r.updated_at)}</td>
    <td>${r.session_ended_at ? "종료" : "–"}</td>
  </tr>`).join("");
  $("runs").innerHTML = `<table><thead><tr>
    <th>작업</th><th>에이전트</th><th>상태</th><th>모델</th><th>마지막 관측</th><th>세션</th>
  </tr></thead><tbody>${rows}</tbody></table>`;
}

function renderSkills(data) {
  const sources = data.sources || [];
  const items = data.items || [];
  $("skills-sub").textContent = `${items.length}개 · 소스 ${sources.length}`;
  if (!sources.length) { $("skills").innerHTML = `<p class="empty">동기화된 스킬 소스가 없습니다.</p>`; return; }
  const rows = sources.map((s) => `<tr>
    <td>${esc(s.id)}</td>
    <td class="wrap" title="${esc(s.path || "")}">${esc(s.path || "–")}</td>
    <td>${s.reachable ? "도달" : "미도달"}</td>
    <td>${num(s.skill_count)}</td>
    <td>${time(s.synced_at)}</td>
  </tr>`).join("");
  $("skills").innerHTML = `<table><thead><tr>
    <th>소스</th><th>경로</th><th>상태</th><th>스킬</th><th>동기화</th>
  </tr></thead><tbody>${rows}</tbody></table>`
    + (data.ops_pending ? `<p class="empty">대기 중인 스킬 op: ${num(data.ops_pending)}</p>` : "");
}

function renderEvents(data, runs) {
  const items = data.items || [];
  const runLabel = new Map((runs?.items || []).map((r) => [r.id, r.external_run_id || r.id]));
  const sessionLabel = new Map((runs?.items || [])
    .filter((r) => r.session_id && r.session_external_id)
    .map((r) => [r.session_id, r.session_external_id]));
  $("events-sub").textContent = `${items.length}건`;
  if (!items.length) { $("events").innerHTML = `<p class="empty">이벤트가 없습니다.</p>`; return; }
  const rows = items.map((e) => `<tr>
    <td>${time(e.occurred_at)}</td>
    <td>${esc(e.type)}</td>
    <td>${esc(
      runLabel.get(e.resolved_run_id) || e.run_id ||
      sessionLabel.get(e.resolved_session_id) || e.session_external_id || e.session_id || "–",
    )}</td>
    <td>${esc(e.payload?.status || "–")}</td>
  </tr>`).join("");
  $("events").innerHTML = `<table><thead><tr>
    <th>시각</th><th>타입</th><th>실행/세션</th><th>상태</th>
  </tr></thead><tbody>${rows}</tbody></table>`;
}

function renderKpis({ agents, runs, events, skills, stale, machines }) {
  const agentItems = agents?.items || [];
  const online = agentItems.filter((a) => a.connection_state === "online").length;
  $("kpi-agents").textContent = `${online}/${agentItems.length}`;
  $("kpi-agents-sub").textContent = "온라인 / 전체";

  const runItems = runs?.items || [];
  $("kpi-runs").textContent = String(runItems.filter((r) => ACTIVE.has(r.status)).length);
  $("kpi-runs-sub").textContent = `${runItems.length}건 수집`;

  const cutoff = Date.now() - 3600_000;
  const recent = (events?.items || []).filter((e) => {
    const t = Date.parse(e.occurred_at || "");
    return Number.isFinite(t) && t >= cutoff;
  }).length;
  $("kpi-events").textContent = String(recent);

  const skillCount = (skills?.items || []).length;
  $("kpi-skills").textContent = String(skillCount);
  $("kpi-skills-sub").textContent = `${(skills?.sources || []).length}개 소스`;

  $("kpi-stale").textContent = stale == null ? "–" : String(stale);

  const fresh = (machines?.items || []).filter((m) => m.staleness === "fresh").length;
  $("foot-note").textContent = `수집기 정상 ${fresh}대 · 로컬 수집기 → /api/v1 → 이 화면`;
}

async function load() {
  if (authFailed) return;
  const button = $("refresh");
  button.disabled = true;
  try {
    const [health, machines, agents, runs, events, skills, stale] = await Promise.allSettled([
      getJson("/api/v1/health"),
      getJson("/api/v1/machines?limit=20"),
      getJson("/api/v1/agents?limit=200"),
      getJson("/api/v1/runs?limit=50"),
      getJson("/api/v1/events?limit=50"),
      getJson("/api/v1/skills"),
      getJson("/api/v1/runs?stale=1&limit=1"),
    ]);

    const unauthorized = [machines, agents, runs, events, skills].some(
      (r) => r.status === "rejected" && [401, 403].includes(r.reason?.status),
    );
    if (unauthorized) {
      authFailed = true;
      if (timer) clearInterval(timer);
      notice(`로그인이 필요합니다. <a href="/api/v1/auth/oidc/login">로그인</a>`);
      return;
    }
    notice("");

    const okHealth = health.status === "fulfilled" && health.value?.status === "ok";
    $("health").textContent = okHealth ? "시스템 정상" : "상태 확인 실패";
    $("health").className = `chip ${okHealth ? "ok" : "bad"}`;

    const failed = [];
    const noteFailure = (name, result) => {
      if (result.status === "rejected" && ![401, 403].includes(result.reason?.status)) failed.push(name);
    };
    noteFailure("machines", machines);
    noteFailure("agents", agents);
    noteFailure("runs", runs);
    noteFailure("events", events);
    noteFailure("skills", skills);

    const machineList = machines.status === "fulfilled" ? machines.value : { items: [] };
    const detailEntries = await Promise.allSettled(
      (machineList.items || []).slice(0, 8).map((m) => getJson(`/api/v1/machines/${encodeURIComponent(m.id)}`)),
    );
    const details = {};
    detailEntries.forEach((entry) => {
      if (entry.status !== "fulfilled") return;
      const m = entry.value;
      if (m?.id) details[m.id] = m;
    });

    const loads = {
      agents: agents.status === "fulfilled" ? agents.value : { items: [] },
      runs: runs.status === "fulfilled" ? runs.value : { items: [] },
      events: events.status === "fulfilled" ? events.value : { items: [] },
      skills: skills.status === "fulfilled" ? skills.value : { sources: [], items: [] },
      stale: stale.status === "fulfilled" ? (stale.value?.meta?.total ?? 0) : null,
      machines: machineList,
    };

    const failedText = `<p class="empty">불러오지 못했습니다.</p>`;
    if (failed.includes("machines")) $("machines").innerHTML = failedText;
    else renderMachines(machineList.items || [], details);
    if (failed.includes("agents")) $("agents").innerHTML = failedText;
    else renderAgents(loads.agents, loads.runs);
    if (failed.includes("runs")) $("runs").innerHTML = failedText;
    else renderRuns(loads.runs);
    if (failed.includes("skills")) $("skills").innerHTML = failedText;
    else renderSkills(loads.skills);
    if (failed.includes("events")) $("events").innerHTML = failedText;
    else renderEvents(loads.events, loads.runs);
    renderKpis(loads);
    if (failed.length) {
      notice(`일부 데이터를 불러오지 못했습니다: ${esc(failed.join(", "))}`);
      $("updated").textContent = `일부 갱신 실패 ${new Date().toLocaleTimeString()}`;
    } else {
      notice("");
      $("updated").textContent = `마지막 갱신 ${new Date().toLocaleTimeString()}`;
    }
  } catch (err) {
    notice(`데이터를 불러오지 못했습니다: ${esc(err.message)}`);
  } finally {
    button.disabled = false;
  }
}

function start() {
  load();
  timer = setInterval(() => { if (!document.hidden) load(); }, POLL_MS);
  $("refresh").addEventListener("click", load);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
}

start();
