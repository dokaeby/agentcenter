import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { SkillItem } from "./api";
import { SkillsBarChart } from "./barchart";

function item(overrides: Partial<SkillItem>): SkillItem {
  return { source_id: "claude", name: "skill", description: "", ...overrides };
}

describe("SkillsBarChart (5×5 atlas)", () => {
  it("renders a fixed 25-cell grid with one focusable cell per topic", () => {
    const html = renderToStaticMarkup(
      <SkillsBarChart
        items={[
          item({ name: "security-hunt", description: "owasp pentest" }),
          item({ name: "cloud-deploy", description: "kubernetes terraform" }),
        ]}
      />,
    );
    // 주제 2개 → 셀 2개, 나머지 23칸은 빈 칸.
    expect(html.match(/class="skills-atlas-cell"/g) ?? []).toHaveLength(2);
    expect(html.match(/빈 칸/g) ?? []).toHaveLength(23);
    expect(html).toContain('role="group"');
    expect(html).toContain('aria-pressed="false"');
    expect(html).toContain("5 × 5");
  });

  it("shows an empty state when there are no skills", () => {
    const html = renderToStaticMarkup(<SkillsBarChart items={[]} />);
    expect(html).toContain("empty");
    expect(html).not.toContain("skills-atlas-cell");
  });
});
