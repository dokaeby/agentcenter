import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { SkillInspectionTags } from "./SkillInspectionTags";
import type { SkillInspection } from "../api";

const inspection: SkillInspection = { state: "no_findings", uninspected_reason: null, risk: "low", completeness: "complete", finding_count: 0 };

it("uses local inspection even when no catalog reference exists", () => {
  const html = renderToStaticMarkup(<SkillInspectionTags
    inspection={{ ...inspection, state: "risk", risk: "high", finding_count: 23 }}
    integrity={{ state: "no_reference", basis: "none" }}
  />);
  expect(html).toContain("발견 23건");
  expect(html).toContain("pill danger");
  expect(html).toContain("무결성: 원본 불명");
  expect(html).not.toContain("보안: 검사 결과 미제공");
});

it.each(["stale", "unavailable"] as const)("never turns %s into zero findings", (reason) => {
  const html = renderToStaticMarkup(<SkillInspectionTags inspection={{ ...inspection, state: "uninspected", uninspected_reason: reason }} />);
  expect(html).not.toContain("발견 0건");
});

it("keeps partial inspection from appearing complete", () => {
  const partial = renderToStaticMarkup(<SkillInspectionTags inspection={{ ...inspection, state: "partial", completeness: "partial" }} />);
  expect(partial).toContain("부분 검사");
  expect(partial).not.toContain("발견 0건");
});

it.each([
  ["matches_catalog", "무결성: 원본 일치", "pill online"],
  ["modified", "무결성: 변형됨", "pill danger"],
  ["no_reference", "무결성: 원본 불명", "pill"],
] as const)("renders %s integrity from server data", (state, label, className) => {
  const html = renderToStaticMarkup(<SkillInspectionTags neutral integrity={{ state, basis: "test" }} />);
  expect(html).toContain(label);
  expect(html).toContain(`class="${className}"`);
});

it("renders only security and integrity chips", () => {
  const html = renderToStaticMarkup(<SkillInspectionTags inspection={inspection} integrity={{ state: "matches_catalog", basis: "skill-package-content-v1-exact" }} />);
  expect(html.match(/<span/g)).toHaveLength(2);
  expect(html).not.toContain("중복:");
});
