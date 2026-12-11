import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { SkillCardDescription } from "./SkillCardDescription";
import type { SkillItem } from "../api";
const item:SkillItem={name:"demo",source_id:"agents",description:"Original English text"};
it("shows server-provided generated and exact-match descriptions directly on cards",()=>{
  for(const basis of ["generated","asset_match"] as const){
    const html=renderToStaticMarkup(<SkillCardDescription item={{...item,korean:{basis,state:"partial",description_ko:"저장된 한국어 설명",review_status:"needs_review"}}}/>);
    expect(html).toContain("저장된 한국어 설명");
    expect(html).not.toContain("Original English text");
    expect(html).toContain("검토");
  }
});
it("does not label original Korean as generated translation",()=>{
  const html=renderToStaticMarkup(<SkillCardDescription item={{...item,korean:{basis:"original_korean",state:"original_korean",description_ko:"원래 한국어 설명",review_status:"not_applicable"}}}/>);
  expect(html).toContain("원래 한국어 설명");
  expect(html).not.toContain("Original English text");
  expect(html).not.toContain("검토");
});
it("labels original fallback and the reason without inventing translation",()=>{
  for(const [reason,label] of [["generation_in_progress","준비 중"],["generation_failed","생성 실패"],["source_changed_since_generation","패키지가 바뀌어"],["package_hash_unavailable","패키지 식별 불가"]]){
    const html=renderToStaticMarkup(<SkillCardDescription item={{...item,korean:{basis:"none",state:"missing",description_ko:null,reason}}}/>);
    expect(html).toContain("원문");
    expect(html).toContain("Original English text");
    expect(html).toContain(label);
  }
});
