import { describe, expect, it } from "vitest";
import { successStats, type Run } from "./metrics";

function run(overrides: Partial<Run> = {}): Run {
  return {
    id: "run-1",
    external_run_id: null,
    session_id: null,
    session_external_id: null,
    client_name: null,
    agent_id: null,
    status: "running",
    created_at: "2025-01-01T00:00:00Z",
    updated_at: "2025-01-01T00:00:00Z",
    last_observed_at: null,
    ...overrides,
  };
}

describe("successStats", () => {
  it("divides only by runs that reported a result (completed+failed)", () => {
    const s = successStats([
      run({ id: "c", status: "completed" }),
      run({ id: "f", status: "failed" }),
      run({ id: "x", status: "cancelled" }),
      run({ id: "r", status: "running" }),
    ], true);
    expect(s.success).toBe(0.5);
    expect(s.reported).toBe(2);
    expect(s.total).toBe(4);
    expect(s.cancelled).toBe(1);
  });

  it("counts session-ended but non-terminal runs separately, not as success data", () => {
    const s = successStats([
      run({ id: "c", status: "completed" }),
      run({ id: "open", status: "running", session_ended_at: "2025-01-02T00:00:00Z" }),
      // terminal cancelled is session-ended by definition but not open
      run({ id: "x", status: "cancelled", session_ended_at: "2025-01-02T00:00:00Z" }),
    ], true);
    expect(s.success).toBe(1);
    expect(s.reported).toBe(1);
    expect(s.sessionEndedOpen).toBe(1);
  });

  it("returns null success when no result was reported or the page is truncated", () => {
    expect(successStats([run({ id: "x", status: "cancelled" })], true).success).toBeNull();
    expect(successStats([run({ status: "completed" })], false).success).toBeNull();
    expect(successStats([], true).success).toBeNull();
  });
});
