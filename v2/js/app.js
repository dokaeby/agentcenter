/** v2 진입점 — 폴링/인증 상태 관리와 패널 오케스트레이션만 담당한다. */
import { getJson } from "./api.js";
import { POLL_MS } from "./constants.js";
import { esc } from "./format.js";
import {
  notice, renderAgents, renderEvents, renderKpis, renderMachines, renderRuns, renderSkills,
  onRefresh, setHealth, setPanelHtml, setRefreshBusy, setUpdated,
} from "./render.js";

let timer = null;
let authFailed = false;

async function load() {
  if (authFailed) return;
  setRefreshBusy(true);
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
    setHealth(okHealth);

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
    if (failed.includes("machines")) setPanelHtml("machines", failedText);
    else renderMachines(machineList.items || [], details);
    if (failed.includes("agents")) setPanelHtml("agents", failedText);
    else renderAgents(loads.agents, loads.runs);
    if (failed.includes("runs")) setPanelHtml("runs", failedText);
    else renderRuns(loads.runs);
    if (failed.includes("skills")) setPanelHtml("skills", failedText);
    else renderSkills(loads.skills);
    if (failed.includes("events")) setPanelHtml("events", failedText);
    else renderEvents(loads.events, loads.runs);
    renderKpis(loads);
    if (failed.length) {
      notice(`일부 데이터를 불러오지 못했습니다: ${esc(failed.join(", "))}`);
      setUpdated(`일부 갱신 실패 ${new Date().toLocaleTimeString()}`);
    } else {
      notice("");
      setUpdated(`마지막 갱신 ${new Date().toLocaleTimeString()}`);
    }
  } catch (err) {
    notice(`데이터를 불러오지 못했습니다: ${esc(err.message)}`);
  } finally {
    setRefreshBusy(false);
  }
}

function start() {
  load();
  timer = setInterval(() => { if (!document.hidden) load(); }, POLL_MS);
  onRefresh(load);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
}

start();
