import type { SkillInspection, SkillDuplicate } from "../api";
import { t } from "../../../i18n";

/** 목록에 검사 보고서가 없으면 미제공으로 표시한다. 해시 존재는 통과가 아니다. */
export function SkillInspectionTags({ duplicates, basis, neutral = false, showLicense = true, scanResult, inspection, duplicate, hasAssetMatch, licenseState }: {
  inspection?: SkillInspection; duplicate?: SkillDuplicate | null; hasAssetMatch?: boolean; licenseState?: string | null;
  duplicates?: string[]; basis?: string; neutral?: boolean; showLicense?: boolean; scanResult?: Record<string, unknown>;
}) {
  const findings = Array.isArray(scanResult?.findings) ? scanResult.findings : null;
  const matched=hasAssetMatch!==false;
  const current=matched && inspection && inspection.state!=="uninspected" && !inspection.uninspected_reason;
  const inspectedLabel=!matched?t("skills.check.security"):inspection?.uninspected_reason==="stale"?t("skills.check.stale")
    :inspection?.uninspected_reason==="unavailable"?t("skills.check.unavailable")
    :current && (inspection.state==="partial" || inspection.completeness==="partial")?t("skills.check.partial")
    :current && inspection.completeness==="complete" && inspection.risk!==null && typeof inspection.finding_count==="number"?t("skills.check.inspected",{risk:t(`radarList.risk.${inspection.risk??"low"}`),n:inspection.finding_count}):t("skills.check.security");
  const securityLabel = inspection || hasAssetMatch!==undefined ? inspectedLabel : findings ? t("skills.check.securityFindings", { n: findings.length }) : t("skills.check.security");
  const className = neutral ? "pill" : "pill stale";
  return <div className="skills-card-chips">
    <span className={(current && ["high","critical"].includes(inspection?.risk??"")) || findings?.length ? "pill danger" : className}>{securityLabel}</span>
    {showLicense && <span className={className}>{matched && licenseState && licenseState!=="unknown"?t("skills.check.declaredLicense",{license:licenseState}):t("skills.check.license")}</span>}
    <span className={className}>{t("skills.check.integrity")}</span>
    <span className={className} title={basis === "summary-cache-sha256" ? t("skills.duplicateBasis") : undefined}>
      {matched && duplicate && duplicate.basis==="package-sha256-exact" && duplicate.size>=2?t("skills.check.exactDuplicates",{n:duplicate.size}):duplicates?.length ? t("radar.duplicates", { n: duplicates.length }) : t("skills.check.duplicates")}
    </span>
  </div>;
}
