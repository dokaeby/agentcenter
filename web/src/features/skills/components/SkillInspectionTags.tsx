import { t } from "../../../i18n";

/** 목록에 검사 보고서가 없으면 미제공으로 표시한다. 해시 존재는 통과가 아니다. */
export function SkillInspectionTags({ duplicates, basis, neutral = false, showLicense = true, scanResult }: {
  duplicates?: string[]; basis?: string; neutral?: boolean; showLicense?: boolean; scanResult?: Record<string, unknown>;
}) {
  const findings = Array.isArray(scanResult?.findings) ? scanResult.findings : null;
  const securityLabel = findings ? t("skills.check.securityFindings", { n: findings.length }) : t("skills.check.security");
  const className = neutral ? "pill" : "pill stale";
  return <div className="skills-card-chips">
    <span className={findings?.length ? "pill danger" : className}>{securityLabel}</span>
    {showLicense && <span className={className}>{t("skills.check.license")}</span>}
    <span className={className}>{t("skills.check.integrity")}</span>
    <span className={className} title={basis === "summary-cache-sha256" ? t("skills.duplicateBasis") : undefined}>
      {duplicates?.length ? t("radar.duplicates", { n: duplicates.length }) : t("skills.check.duplicates")}
    </span>
  </div>;
}
