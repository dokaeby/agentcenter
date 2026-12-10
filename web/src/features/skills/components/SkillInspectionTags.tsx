import { t } from "../../../i18n";

/** 목록에 검사 보고서가 없으면 미제공으로 표시한다. 해시 존재는 통과가 아니다. */
export function SkillInspectionTags({ duplicates, basis }: { duplicates?: string[]; basis?: string }) {
  return <div className="skills-card-chips">
    <span className="pill stale">{t("skills.check.security")}</span>
    <span className="pill stale">{t("skills.check.license")}</span>
    <span className="pill stale">{t("skills.check.integrity")}</span>
    <span className="pill stale" title={basis === "summary-cache-sha256" ? t("skills.duplicateBasis") : undefined}>
      {duplicates?.length ? t("radar.duplicates", { n: duplicates.length }) : t("skills.check.duplicates")}
    </span>
  </div>;
}
