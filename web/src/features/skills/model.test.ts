import { describe, expect, it } from "vitest";
import type { SkillItem, SkillSource } from "./api";
import {
  applyFilters,
  assignSourceColors,
  cylCellKey,
  cylMatrix,
  fmtMtimeShort,
  fmtSize,
  skillEnabled,
  skillKey,
  skillKpis,
  skillTopic,
  sourceLabel,
  topicLabel,
  groupStats,
  groupAtlasCells,
  GROUP_ATLAS_CELLS,
} from "./model";

function item(overrides: Partial<SkillItem>): SkillItem {
  return {
    source_id: "claude",
    name: "review-helper",
    description: "코드 리뷰 도우미",
    ...overrides,
  };
}

function source(overrides: Partial<SkillSource>): SkillSource {
  return { id: "claude", reachable: true, ...overrides };
}

describe("skillKey / skillEnabled", () => {
  it("키는 machine+source+name 복합이다", () => {
    expect(skillKey(item({ machine_id: "m1" }))).not.toBe(skillKey(item({ machine_id: "m2" })));
    expect(skillKey(item({}))).toBe(skillKey(item({})));
  });

  it("enabled undefined는 활성으로 본다", () => {
    expect(skillEnabled(item({}))).toBe(true);
    expect(skillEnabled(item({ enabled: false }))).toBe(false);
    expect(skillEnabled(item({ enabled: true }))).toBe(true);
  });
});

describe("groupStats", () => {
  it("그룹별 total/enabled/disabled/bySource를 집계하고 other는 마지막", () => {
    const rows = groupStats([
      item({ name: "aws-deploy", source_id: "s1" }),
      item({ name: "pentest-x", source_id: "s2", enabled: false }),
      item({ name: "zzzzz", source_id: "s1" }), // other
      item({ name: "aws-cost", source_id: "s2" }),
    ]);
    expect(rows.at(-1)?.key).toBe("other");
    const cloud = rows.find((r) => r.key === "cloud");
    const trust = rows.find((r) => r.key === "trust");
    expect(cloud?.total).toBe(2);
    expect(cloud?.bySource.get("s1")).toBe(1);
    expect(trust?.disabled).toBe(1);
    // 총계 내림차순 — other 제외
    const nonOther = rows.filter((r) => r.key !== "other");
    for (let i = 1; i < nonOther.length; i++) {
      expect(nonOther[i - 1]!.total).toBeGreaterThanOrEqual(nonOther[i]!.total);
    }
  });
});

describe("topicLabel", () => {
  it("알려진 키는 ko 라벨, 미등록 키는 other 라벨", () => {
    expect(topicLabel("security")).toBe("보안");
    expect(topicLabel("nope")).toBe("기타");
  });
});

describe("skillTopic", () => {
  it("분류 결과는 topics.classifyTopic과 동일", () => {
    expect(skillTopic(item({ name: "docker-helper" }))).toBe("cloud");
    expect(skillTopic(item({ name: "random", description: "nothing" }))).toBe("other");
  });
});

describe("applyFilters", () => {
  const items = [
    item({ name: "alpha", source_id: "s1", enabled: true }),
    item({ name: "beta", source_id: "s2", enabled: false, description: "aws deploy" }),
  ];

  it("필터 없음이면 전부", () => {
    expect(applyFilters(items, {})).toHaveLength(2);
  });

  it("enabled 필터", () => {
    expect(applyFilters(items, { enabled: "true" }).map((i) => i.name)).toEqual(["alpha"]);
    expect(applyFilters(items, { enabled: "false" }).map((i) => i.name)).toEqual(["beta"]);
    expect(applyFilters(items, { enabled: "all" })).toHaveLength(2);
  });

  it("source 필터", () => {
    expect(applyFilters(items, { source: "s2" }).map((i) => i.name)).toEqual(["beta"]);
  });

  it("q는 name/description/relpath 부분일치(대소문자 무시)", () => {
    expect(applyFilters(items, { q: "AWS" }).map((i) => i.name)).toEqual(["beta"]);
    expect(applyFilters(items, { q: "  " })).toHaveLength(2);
    expect(applyFilters(items, { q: "zzz" })).toHaveLength(0);
  });
});

describe("skillKpis", () => {
  it("활성/비활성/소스/ops_pending 집계", () => {
    const k = skillKpis(
      [item({}), item({ enabled: false }), item({ source_id: "s2" })],
      [source({}), source({ id: "s2" }), source({ id: "s3", reachable: false })],
      4,
    );
    expect(k).toEqual({ total: 3, enabled: 2, disabled: 1, sources: 3, opsPending: 4 });
  });
});

describe("fmtSize", () => {
  it("단위 변환과 폴백", () => {
    expect(fmtSize(512)).toBe("512 B");
    expect(fmtSize(2048)).toBe("2.0 KB");
    expect(fmtSize(3 * 1024 * 1024)).toBe("3.0 MB");
    expect(fmtSize(undefined)).toBe("–");
    expect(fmtSize(-1)).toBe("–");
  });
});

describe("fmtMtimeShort", () => {
  it("유효 ISO는 MM.DD HH:mm 형태, 무효/없음은 –", () => {
    expect(fmtMtimeShort("2026-12-04T13:39:32+09:00")).toMatch(/^[\d.\s:]+$/);
    expect(fmtMtimeShort("2026-12-04T13:39:32+09:00")).not.toContain("32");
    expect(fmtMtimeShort(undefined)).toBe("–");
    expect(fmtMtimeShort("not-a-date")).toBe("–");
  });
});

describe("sourceLabel", () => {
  it("machine_name이 있으면 병기", () => {
    expect(sourceLabel(source({ id: "claude", machine_name: "dev-pc" }))).toBe("claude · dev-pc");
    expect(sourceLabel(source({ id: "claude" }))).toBe("claude");
    expect(sourceLabel(source({ id: "claude", machine_name: "claude" }))).toBe("claude");
  });
});

describe("assignSourceColors", () => {
  it("정렬된 id에 순환 배정 — 결정적", () => {
    const a = assignSourceColors(["b", "a"]);
    const b = assignSourceColors(["a", "b"]);
    expect(a.get("a")).toBe(b.get("a"));
    expect(a.get("a")).not.toBe(a.get("b"));
    expect(assignSourceColors([]).size).toBe(0);
  });
});

describe("groupAtlasCells", () => {
  it("always renders the fixed 12-group grid in TOPIC_GROUPS order", () => {
    const cells = groupAtlasCells([
      item({ name: "security-hunt", description: "owasp pentest" }),
      item({ name: "cloud-deploy", description: "kubernetes terraform" }),
    ]);
    expect(cells).toHaveLength(GROUP_ATLAS_CELLS);
    expect(GROUP_ATLAS_CELLS).toBe(12);
    // 그룹 키 → 세부 주제 집계: security→trust, cloud→cloud.
    expect(cells.find((c) => c.key === "trust")?.total).toBe(1);
    expect(cells.find((c) => c.key === "cloud")?.total).toBe(1);
    expect(cells.find((c) => c.key === "testing")?.total).toBe(0); // 데이터 없는 그룹도 0
    expect(cells.at(-1)?.key).toBe("other");
  });

  it("merges same-group skills into one cell", () => {
    const cells = groupAtlasCells([
      item({ name: "security-audit", description: "security review" }),
      item({ name: "security-hunt", description: "pentest" }),
      item({ name: "misc-helper", description: "zzz" }),
    ]);
    expect(cells.find((c) => c.key === "trust")?.total).toBe(2);
    const other = cells.at(-1);
    expect(other?.key).toBe("other");
    expect(other?.total).toBe(1);
  });
});

describe("cylMatrix", () => {
  it("12개 그룹 행을 모두 포함하고 그룹×소스로 집계한다", () => {
    const mx = cylMatrix([
      item({ name: "security-audit", description: "security review", source_id: "claude" }),
      item({ name: "aws-deploy", description: "cloud deploy", source_id: "claude" }),
      item({ name: "aws-deploy-2", description: "aws helper", source_id: "omp", enabled: false }),
      item({ name: "misc-helper", description: "zzz", source_id: "omp" }),
    ]);
    expect(mx.rows).toHaveLength(12);
    expect(mx.cols.sort()).toEqual(["claude", "omp"]);
    expect(mx.cells.get(cylCellKey("trust", "claude"))?.count).toBe(1);
    expect(mx.cells.get(cylCellKey("cloud", "claude"))?.count).toBe(1);
    expect(mx.cells.get(cylCellKey("cloud", "omp"))?.enabled).toBe(0);
    expect(mx.cells.get(cylCellKey("other", "omp"))?.count).toBe(1);
    expect(mx.max).toBe(1);
  });

  it("행은 총계 내림차순, other는 마지막", () => {
    const mx = cylMatrix([
      item({ name: "misc-a", description: "zzz" }),
      item({ name: "misc-b", description: "zzz" }),
      item({ name: "security-audit", description: "security" }),
    ]);
    expect(mx.rows[mx.rows.length - 1]?.key).toBe("other");
    expect(mx.rows[mx.rows.length - 1]?.total).toBe(2);
    expect(mx.rows[0]?.key).not.toBe("other");
  });
});
