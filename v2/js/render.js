/** 패널 렌더 — DOM에 직접 쓰는 유일한 계층. 데이터 가공은 최소화한다. */
import { ACTIVE } from "./constants.js";
import { esc, label, num, pill, time } from "./format.js";

const $ = (id) => document.getElementById(id);

export function notice(text) {
  const el = $("notice");
  if (!text) { el.hidden = true; el.textContent = ""; return; }
  el.hidden = false;
  el.innerHTML = text;
}

export function renderMachines(items, details) {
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

export function providerName(agent) {
  if (agent.provider_family) return agent.provider_family;
  const hay = `${agent.client_name || ""} ${agent.model_label || ""} ${agent.response_model || ""}`;
  for (const [re, name] of PROVIDER_BY_CLIENT) if (re.test(hay)) return name;
  return "–";
}

export function renderAgents(data, runs) {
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

export function renderRuns(data) {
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

export function renderSkills(data) {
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

export function renderEvents(data, runs) {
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

export function renderKpis({ agents, runs, events, skills, stale, machines }) {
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

export function setHealth(ok) {
  const el = $("health");
  el.textContent = ok ? "시스템 정상" : "상태 확인 실패";
  el.className = `chip ${ok ? "ok" : "bad"}`;
}

export function setUpdated(text) { $("updated").textContent = text; }

export function setRefreshBusy(busy) { $("refresh").disabled = busy; }

export function setPanelHtml(id, html) { $(id).innerHTML = html; }

export function onRefresh(handler) { $("refresh").addEventListener("click", handler); }
