import { describe, expect, it } from "vitest";
import { swarmLayout } from "./SwarmGraph";

describe("swarmLayout", () => {
  it("returns no points for no agents", () => {
    expect(swarmLayout(0)).toEqual([]);
  });

  it("places the first node at the top and keeps every point inside the viewBox", () => {
    const points = swarmLayout(6);
    expect(points).toHaveLength(6);
    expect(points[0].x).toBeCloseTo(241, 5);
    expect(points[0].y).toBeCloseTo(25, 5);
    for (const p of points) {
      expect(p.x).toBeGreaterThan(58);
      expect(p.x).toBeLessThan(424);
      expect(p.y).toBeGreaterThan(19);
      expect(p.y).toBeLessThan(215);
    }
  });

  it("spreads nodes evenly around the center", () => {
    const points = swarmLayout(4);
    expect(points[1].x).toBeCloseTo(411, 5);
    expect(points[1].y).toBeCloseTo(117, 5);
  });
});
