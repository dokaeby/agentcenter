import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useApi } from "../../api/hooks";
import { apiPost } from "../../api/client";
import type { SkillItem } from "./api";
import { applyFilters, skillTopicChoices } from "./model";
import SkillManager from "./SkillManager";

vi.mock("../../api/hooks", () => ({ useApi: vi.fn() }));
vi.mock("../../api/client", async (original) => ({ ...await original<typeof import("../../api/client")>(), apiPost: vi.fn() }));

const items: SkillItem[] = [
  { name: "security audit", source_id: "claude", machine_id: "one", enabled: true },
  { name: "security review", source_id: "codex", machine_id: "two", enabled: false },
  { name: "react components", source_id: "claude", machine_id: "one", enabled: true },
];
const machines = [
  { id: "one", name: "Machine One", owner_user_id: "u1" },
  { id: "two", name: "Machine Two", owner_user_id: "u2" },
];
const members = [
  { user_id: "u1", display_name: "User One", email: "one@example.com", role: "member" },
  { user_id: "u2", display_name: "User Two", email: "", role: "member" },
  { user_id: "u3", display_name: "No Machine", email: "none@example.com", role: "member" },
];
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useApi).mockImplementation((path) => ({
    data: path?.startsWith("/api/v1/machines") ? { items: machines }
      : path === "/api/v1/org/members" ? { items: members }
      : { items, sources: [], ops_pending: 0 },
    loading: false,
    error: false,
  }));
});

describe("Manager topic chips", () => {
  it("counts the current inventory scope before applying the selected topic", () => {
    expect(skillTopicChoices(items)).toEqual([{ topic: "security", count: 2 }, { topic: "frontend", count: 1 }]);
    const base = applyFilters(items, { source: "claude", enabled: "true" }).filter((item) => item.machine_id === "one");
    expect(skillTopicChoices(base)).toHaveLength(2);
    expect(applyFilters(base, { topic: "security" })).toEqual([items[0]]);
    expect(skillTopicChoices(base)).toHaveLength(2);
  });
  it("combines topic selection with search/source/enabled filters and clears only topic selection", () => {
    expect(applyFilters(items, { topic: "security", source: "claude", enabled: "true", q: "audit" })).toEqual([items[0]]);
    expect(applyFilters(items, { topic: "frontend", q: "security" })).toEqual([]);
    expect(applyFilters(items, { topic: undefined })).toEqual(items);
    expect(skillTopicChoices([])).toEqual([]);
  });
  it("places the shared chip panel below search and removes the topic-chart tab without posting", () => {
    const html = renderToStaticMarkup(<SkillManager />);
    expect(html).not.toContain("주제별 차트");
    expect(html).toContain("3D 그래프");
    expect(html).toContain('class="radar-topics-bar"');
    expect(html).toContain('aria-label="주제별 필터"');
    expect(html.indexOf('aria-label="주제별 필터"')).toBeGreaterThan(html.indexOf("</form>"));
    expect(html).toContain("# 보안");
    expect(html).toContain("# 프런트엔드");
    const chipRow = html.match(/<div class="radar-topics-preview">([\s\S]*?)<\/div>/)?.[1] || "";
    expect(chipRow).toContain(">전체</button>");
    expect(chipRow).toContain("# 보안");
    expect(chipRow).toContain("# 프런트엔드");
    expect(apiPost).not.toHaveBeenCalled();
  });

  it("offers a user filter only for members who own machines", () => {
    const html = renderToStaticMarkup(<SkillManager />);
    expect(html).toContain('aria-label="사용자 필터"');
    expect(html).toContain('style="min-width:240px"');
    expect(html).toContain(">전체</option>");
    expect(html).toContain(">one@example.com</option>");
    expect(html).toContain(">User Two</option>");
    expect(html).not.toContain("none@example.com");
  });
});
