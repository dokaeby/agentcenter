import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { SkillInspectionTags } from "./SkillInspectionTags";
import type { SkillInspection } from "../api";
const inspection:SkillInspection={state:"no_findings",uninspected_reason:null,risk:"low",completeness:"complete",finding_count:0};
it("uses total findings and shows the declared license exactly once",()=>{
 const html=renderToStaticMarkup(<SkillInspectionTags hasAssetMatch inspection={{...inspection,state:"risk",risk:"high",finding_count:23}} licenseState="MIT" duplicate={{basis:"package-sha256-exact",group_id:"hash",size:2}}/>);
 expect(html).toContain("발견 23건");expect(html).toContain("pill danger");expect(html).toContain("동일 패키지 2개");expect(html.match(/라이선스 선언/g)).toHaveLength(1);
});
it.each(["stale","unavailable"] as const)("never turns %s into zero findings",reason=>{
 const html=renderToStaticMarkup(<SkillInspectionTags hasAssetMatch inspection={{...inspection,state:"uninspected",uninspected_reason:reason}}/>);
 expect(html).not.toContain("발견 0건");
});
it("keeps partial inspection and unmatched assets from appearing complete",()=>{
 const partial=renderToStaticMarkup(<SkillInspectionTags hasAssetMatch inspection={{...inspection,state:"partial",completeness:"partial"}}/>);
 expect(partial).toContain("부분 검사");expect(partial).not.toContain("발견 0건");
 const unmatched=renderToStaticMarkup(<SkillInspectionTags hasAssetMatch={false} inspection={inspection} licenseState="MIT"/>);
 expect(unmatched).toContain("보안: 검사 결과 미제공");expect(unmatched).not.toContain("MIT");expect(unmatched).not.toContain("발견 0건");
});
