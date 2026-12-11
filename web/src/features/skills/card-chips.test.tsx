import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useApi } from "../../api/hooks";
import type { SkillItem } from "./api";
import SkillManager from "./SkillManager";

vi.mock("../../api/hooks", () => ({ useApi: vi.fn() }));

const items: SkillItem[] = [
  { name: "licensed", source_id: "agents", machine_id: "one", enabled: true, description: "demo",
    asset_matches: [{ asset_id: "a", version_id: "v", license_state: "BSD-3-Clause" }] },
  { name: "unlicensed", source_id: "agents", machine_id: "one", enabled: true, description: "demo",
    asset_matches: [{ asset_id: "b", version_id: "v", license_state: "unknown" }] },
  { name: "no-match", source_id: "agents", machine_id: "one", enabled: true, description: "demo" },
];
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useApi).mockReturnValue({ data: { items, sources: [], ops_pending: 0 }, loading: false, error: false });
});

describe("skill card license pill", () => {
  it("renders a shortened declared license pill before the source chip", () => {
    const html = renderToStaticMarkup(<SkillManager />);
    expect(html).toContain("BSD-3");
    expect(html).not.toContain("BSD-3-Clause");
    expect(html.indexOf("BSD-3")).toBeLessThan(html.indexOf('pill start'));
    expect(html).toContain("라이선스 검토 통과를 의미하지 않습니다");
  });
  it("renders no license pill for unknown or missing license state", () => {
    const html = renderToStaticMarkup(<SkillManager />);
    expect(html.match(/라이선스 검토 통과를 의미하지 않습니다/g)).toHaveLength(1);
    expect(html).not.toContain(">unknown</span>");
  });
  it("offers a card description language selector with ko/en/zh", () => {
    const html = renderToStaticMarkup(<SkillManager />);
    expect(html).toContain('aria-label="카드 설명 언어"');
    expect(html).toContain(">한국어</option>");
    expect(html).toContain(">English</option>");
    expect(html).toContain(">中文</option>");
  });
});
