import { t } from "../../../i18n";
import type { KoreanContentResponse } from "../../radar/api";

const STATES = new Set(["missing", "queued", "running", "failed", "stale", "original_fallback", "partial", "available_needs_review"]);
export function KoreanContent({ content, loading, error, section = "all", compactNotice = false }: {
  content?: KoreanContentResponse | null; loading: boolean; error: boolean;
  section?: "all" | "summary" | "usage"; compactNotice?: boolean;
}) {
  if (loading) return <p role="status">{t("common.loading")}</p>;
  if (error) return <p role="status">{t("skills.koreanFail")}</p>;
  const state = content?.content_state ?? "missing";
  return <section>
    <span className="pill waiting">{t(`skills.korean.${STATES.has(state) ? state : "missing"}`)}</span>
    {compactNotice ? <details className="radar-content-note"><summary>{t("radarDetail.contentNote")}</summary>
      <p className="panel-sub">{t("skills.koreanReview")}</p></details> : <p className="panel-sub">{t("skills.koreanReview")}</p>}
    {section !== "usage" && <>
      {content?.description_ko && <p>{content.description_ko}</p>}
      {!!content?.summary_ko?.length && <ul>{content.summary_ko.map((line, i) => <li key={i}>{line}</li>)}</ul>}
    </>}
    {section !== "summary" && (content?.usage_ko ? <pre className="skill-md-view">{content.usage_ko}</pre> : <p className="radar-content-empty">{t(section === "usage" ? "radarDetail.usageMissing" : "skills.detail.usageMissing")}</p>)}
  </section>;
}
