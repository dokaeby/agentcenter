import type { SkillInspection, SkillIntegrity } from "../api";
import { t } from "../../../i18n";

/** 로컬 패키지에 바인딩된 검사 결과만 표시한다. 해시 존재는 통과가 아니다. */
export function SkillInspectionTags({ neutral = false, inspection, integrity }: {
  inspection?: SkillInspection; integrity?: SkillIntegrity; neutral?: boolean;
}) {
  const current = !!inspection && inspection.state !== "uninspected" && !inspection.uninspected_reason;
  const risk = inspection?.risk ?? null;
  const findingCount = inspection?.finding_count;
  const inspectedLabel = inspection?.uninspected_reason === "stale" ? t("skills.check.stale")
    : inspection?.uninspected_reason === "unavailable" ? t("skills.check.unavailable")
    : current && (inspection?.state === "partial" || inspection?.completeness === "partial") ? t("skills.check.partial")
    : current && inspection?.completeness === "complete" && risk !== null && typeof findingCount === "number" ? t("skills.check.inspected", { risk: t(`radarList.risk.${risk}`), n: findingCount })
    : t("skills.check.security");
  const securityLabel = inspection ? inspectedLabel : t("skills.check.security");
  const className = neutral ? "pill" : "pill stale";
  const integrityState = integrity?.state ?? "no_reference";
  const integrityLabel = integrityState === "matches_catalog" ? t("skills.check.integrity.matchesCatalog")
    : integrityState === "modified" ? t("skills.check.integrity.modified")
    : t("skills.check.integrity.noReference");
  const integrityClass = integrityState === "matches_catalog" ? "pill online"
    : integrityState === "modified" ? "pill danger"
    : className;
  const danger = Boolean(current && ["high", "critical"].includes(inspection?.risk ?? ""));
  return <div className="skills-card-chips">
    <span className={danger ? "pill danger" : className}>{securityLabel}</span>
    <span className={integrityClass}>{integrityLabel}</span>
  </div>;
}
