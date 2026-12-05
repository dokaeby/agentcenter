import { describe, expect, it } from "vitest";
import { pipelineStage } from "./Pipeline";

describe("pipelineStage", () => {
  it("maps queued/idle/unknown to the waiting stage", () => {
    for (const s of ["queued", "idle", "unknown"]) expect(pipelineStage(s)).toBe(0);
  });
  it("maps running and waiting variants to the running stage", () => {
    for (const s of ["running", "waiting_input", "waiting_approval"]) expect(pipelineStage(s)).toBe(1);
  });
  it("maps terminal statuses to the ended stage", () => {
    for (const s of ["completed", "failed", "cancelled"]) expect(pipelineStage(s)).toBe(2);
  });
  it("returns -1 when there is no run or the status is unknown to the map", () => {
    expect(pipelineStage(undefined)).toBe(-1);
    expect(pipelineStage("")).toBe(-1);
    expect(pipelineStage("something-else")).toBe(-1);
  });
});
