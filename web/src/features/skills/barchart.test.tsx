import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { SkillItem } from "./api";
import { SkillsBarChart } from "./barchart";

function item(overrides: Partial<SkillItem>): SkillItem {
  return { source_id: "claude", name: "skill", description: "", ...overrides };
}

describe("SkillsBarChart (5×5 atlas)", () => {
  it("renders all 25 taxonomy cells even when most topics have no skills", () => {
    const html = renderToStaticMarkup(
      <SkillsBarChart
        items={[
          item({ name: "security-hunt", description: "owasp pentest" }),
          item({ name: "cloud-deploy", description: "kubernetes terraform" }),
        ]}
      />,
    );
    // 24개 주제 + 기타 = 25칸이 항상 채워진다(0개 주제 포함).
    expect(html.match(/class="skills-atlas-cell"/g) ?? []).toHaveLength(25);
    expect(html).not.toContain("빈 칸");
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
