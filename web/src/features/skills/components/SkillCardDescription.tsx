import { t } from "../../../i18n";
import type { SkillItem } from "../api";

/** The server selects the basis. Never infer translation from names or source language. */
export function SkillCardDescription({ item }: {item: SkillItem}) {
  const korean = item.korean;
  const description = korean?.description_ko;
  const provided = typeof description === "string" && !!description.trim()
    && ["generated", "asset_match", "original_korean"].includes(korean?.basis ?? "");
  const reasons = ["not_generated", "package_hash_unavailable", "source_changed_since_generation",
    "generation_in_progress", "generation_failed", "description_not_generated"];
  return <div>
    {provided ? <><p className="skills-card-desc">{description}</p>
      {korean?.basis !== "original_korean" && <p className="panel-sub">{t("skills.koreanReview")}</p>}
    </> : <>
      {item.description && <p className="skills-card-desc">{t("koreanGen.original")}: {item.description}</p>}
      <p className="panel-sub">{t(`skills.cardKorean.${reasons.includes(korean?.reason ?? "") ? korean?.reason : "not_generated"}`)}</p>
    </>}
  </div>;
}
