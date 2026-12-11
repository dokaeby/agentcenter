import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useApi } from "../../api/hooks";
import { apiPost } from "../../api/client";
import { RadarTopics } from "./RadarTopics";
import SkillRadar from "./SkillRadar";
import { SkillActionButtons } from "./SkillActions";
import { SkillInspectionTags } from "../skills/components/SkillInspectionTags";

vi.mock("../../api/hooks", () => ({ useApi: vi.fn() }));
vi.mock("../../api/client", async (original) => ({ ...await original<typeof import("../../api/client")>(), apiPost: vi.fn() }));

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useApi).mockReturnValue({ data: null, loading: false, error: false });
});

describe("compact Radar topics", () => {
  const topics = Array.from({ length: 15 }, (_, index) => ({ topic: `topic-${index + 1}`, count: index + 1 }));
  it("keeps all topics reachable while initially showing exactly five", () => {
    const select = vi.fn();
    const html = renderToStaticMarkup(<RadarTopics topics={topics} selected={null} loading={false} error={false} onSelect={select} />);
    expect(html.split("<details")[0].match(/class="topic-item/g)).toHaveLength(5);
    expect(html.match(/class="topic-item/g)).toHaveLength(15);
    expect(html).toContain("# topic-15");
    expect(html).not.toContain("<details open");
    expect(html).toContain('class="radar-topics-expand">펼치기');
    expect(html).toContain('class="radar-topics-collapse">접기');
    expect(html).toContain('aria-label="관심 주제 펼치기 또는 접기"');
    expect(select).not.toHaveBeenCalled();
    expect(apiPost).not.toHaveBeenCalled();
  });
  it("identifies a selected remaining topic while keeping exactly five preview chips", () => {
    const html = renderToStaticMarkup(<RadarTopics topics={topics} selected="topic-15" loading={false} error={false} onSelect={() => {}} />);
    expect(html.split("<details")[0].match(/class="topic-item/g)).toHaveLength(5);
    expect(html.split("<details")[0]).toContain("# topic-15");
    expect(html.match(/class="topic-item/g)).toHaveLength(15);
    expect(html).toContain('aria-pressed="true"');
  });
  it("places All and five topics in one row, leaving all remaining topics reachable", () => {
    const html = renderToStaticMarkup(<RadarTopics topics={topics} selected={null} loading={false} error={false} onSelect={() => {}} onClear={() => {}} />);
    const preview = html.match(/<div class="radar-topics-preview">([\s\S]*?)<\/div>/)?.[1] || "";
    expect(preview).toContain(">전체</button>");
    expect(preview.match(/class="topic-item/g)).toHaveLength(6);
    expect(preview).toContain("# topic-5");
    expect(preview).not.toContain("# topic-6");
    expect(html).toContain("# topic-15");
    expect(apiPost).not.toHaveBeenCalled();
  });
  it("keeps All available when a selected topic has no reported matches", () => {
    const html = renderToStaticMarkup(<RadarTopics topics={[]} selected="security" loading={false} error={false} onSelect={() => {}} onClear={() => {}} />);
    expect(html).toContain(">전체</button>");
    expect(html).not.toContain('class="radar-topics-more"');
  });
});

describe("Radar card and action hierarchy", () => {
  it("keeps short card summaries and neutral unknown inspections without the removed global installation banner", () => {
    vi.mocked(useApi).mockImplementation((path) => ({ loading: false, error: false,
      data: path?.includes("/trending?") ? { items: [{ repo: "org/demo", stars: 100, license: "MIT",
        description: "Original full description", summary: ["요약 첫째", "요약 둘째", "나머지 상세 요약"] }] }
        : path?.includes("/status") ? { platforms: ["claude"] } : null,
    }));
    const html = renderToStaticMarkup(<SkillRadar />);
    const card = html.match(/<article\b[\s\S]*?<\/article>/)?.[0] || "";
    expect(card).toContain("요약 첫째 요약 둘째");
    expect(card).not.toContain("나머지 상세 요약");
    expect(card).toMatch(/title="저장소에 선언된 라이선스이며, 라이선스 검토 통과를 의미하지 않습니다\.">MIT<\/span>/);
    expect(card).not.toContain("선언: MIT");
    expect(card).not.toContain("라이선스: 검사 결과 미제공");
    expect(card).toContain("보안: 검사 결과 미제공");
    expect(card).not.toContain('class="pill stale"');
    expect(card).toContain("상세보기");
    expect(card).toContain('class="work-controls skill-actions"');
    expect(card).toMatch(/<button[^>]*disabled=""[^>]*>설치<\/button>/);
    expect(html).not.toContain('class="radar-install-note"');
    expect(html).not.toContain('href="#skills?section=catalog"');
    expect(html).not.toContain('href="#skills?section=review"');
    expect(html).toContain("총 0개 · 기본 5개 · 빈도순 표시");
    expect(html.indexOf('class="radar-target-status"')).toBeLessThan(html.indexOf('class="radar-filters"'));
    expect(apiPost).not.toHaveBeenCalled();
  });
  it("retains machine actions in details with a clear target and a disabled install button", () => {
    const html = renderToStaticMarkup(<SkillActionButtons repo="org/demo" machineId="pc-1" />);
    expect(html).toContain("pc-1");
    expect(html).toContain("선택 머신에서 삭제");
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>설치<\/button>/);
    expect(apiPost).not.toHaveBeenCalled();
  });
  it("keeps a single explicit missing-license label when repository metadata has no license", () => {
    vi.mocked(useApi).mockImplementation((path) => ({ loading: false, error: false,
      data: path?.includes("/trending?") ? { items: [{ repo: "org/no-license" }] }
        : path?.includes("/status") ? { platforms: ["claude"] } : null,
    }));
    const html = renderToStaticMarkup(<SkillRadar />);
    const card = html.match(/<article\b[\s\S]*?<\/article>/)?.[0] || "";
    expect(card.match(/라이선스 없음/g)).toHaveLength(1);
    expect(card).not.toContain("라이선스: 검사 결과 미제공");
    expect(card).toContain("보안: 검사 결과 미제공");
    expect(card).toContain("무결성: 검사 결과 미제공");
    expect(card).toContain("중복: 검사 결과 미제공");
    expect(apiPost).not.toHaveBeenCalled();
  });
  it("keeps Manager inspection styling unchanged unless neutral presentation is requested", () => {
    expect(renderToStaticMarkup(<SkillInspectionTags />)).toContain('class="pill stale"');
    const neutral = renderToStaticMarkup(<SkillInspectionTags neutral />);
    expect(neutral).not.toContain('class="pill stale"');
    expect(neutral).toContain("검사 결과 미제공");
    expect(neutral).toContain("라이선스: 검사 결과 미제공");
  });
});
