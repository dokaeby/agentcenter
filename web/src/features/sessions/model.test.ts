import { describe, expect, it } from "vitest";
import type { SessionView } from "./api";
import { SESSION_STATUS_LABELS, agentLabel, currentSession, sessionLabel, sessionPillClass } from "./model";

function session(overrides: Partial<SessionView>): SessionView {
  return {
    id: "sess-1",
    agent_id: null,
    external_session_id: null,
    project_id: null,
    client_name: null,
    display_name: null,
    machine_id: null,
    status: "active",
    run_count: null,
    started_at: null,
    ended_at: null,
    created_at: "2024-01-01T00:00:00Z",
    updated_at: "2024-01-01T00:00:00Z",
    ...overrides,
  };
}

describe("SESSION_STATUS_LABELS", () => {
  it("maps known statuses to Korean labels", () => {
    expect(SESSION_STATUS_LABELS).toEqual({ active: "활성", ended: "종료" });
    expect(SESSION_STATUS_LABELS.active).toBe("활성");
    expect(SESSION_STATUS_LABELS.ended).toBe("종료");
  });
});

describe("sessionPillClass", () => {
  it("maps 'ended' to the end tone", () => {
    expect(sessionPillClass("ended")).toBe("end");
  });

  it("delegates other statuses to runPillClass", () => {
    expect(sessionPillClass("active")).toBe("start"); // unknown → start
    expect(sessionPillClass("running")).toBe("running");
    expect(sessionPillClass("waiting_input")).toBe("waiting");
    expect(sessionPillClass("completed")).toBe("end");
    expect(sessionPillClass("failed")).toBe("planning");
    expect(sessionPillClass("queued")).toBe("start");
    expect(sessionPillClass("something-else")).toBe("start");
    expect(sessionPillClass("")).toBe("start");
  });
});

describe("sessionLabel", () => {
  it("prefers external_session_id over id", () => {
    expect(sessionLabel(session({ id: "sess-1", external_session_id: "ext-9" }))).toBe("ext-9");
  });

  it("falls back to id when external_session_id is null or empty", () => {
    expect(sessionLabel(session({ id: "sess-1", external_session_id: null }))).toBe("sess-1");
    expect(sessionLabel(session({ id: "sess-1", external_session_id: "" }))).toBe("sess-1");
  });
});

describe("agentLabel", () => {
  it("prefers display_name over client_name", () => {
    const s = session({ display_name: "Worker A", client_name: "claude-code" });
    expect(agentLabel(s)).toBe("Worker A");
  });

  it("falls back to client_name when display_name is null or empty", () => {
    expect(agentLabel(session({ display_name: null, client_name: "claude-code" }))).toBe("claude-code");
    expect(agentLabel(session({ display_name: "", client_name: "claude-code" }))).toBe("claude-code");
  });

  it("returns dash when both names are null or empty", () => {
    expect(agentLabel(session({ display_name: null, client_name: null }))).toBe("–");
    expect(agentLabel(session({ display_name: "", client_name: "" }))).toBe("–");
  });
});

describe("currentSession", () => {
  const stale = session({ id: "sess-1", status: "active" });
  const fresh = session({ id: "sess-1", status: "ended" });
  const other = session({ id: "sess-2" });

  it("returns the fresh row from items when the selected session is listed", () => {
    expect(currentSession([other, fresh], stale)).toBe(fresh);
  });

  it("returns the selected snapshot when it is absent from items", () => {
    expect(currentSession([other], stale)).toBe(stale);
    expect(currentSession([], stale)).toBe(stale);
  });

  it("returns null when nothing is selected and items have no match", () => {
    expect(currentSession([other], null)).toBeNull();
    expect(currentSession([], null)).toBeNull();
  });

  it("does not match a different session id", () => {
    const selected = session({ id: "sess-3" });
    expect(currentSession([fresh, other], selected)).toBe(selected);
  });
});
