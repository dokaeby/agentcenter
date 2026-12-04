import { useState } from "react";
import { useApi, useCursorStack } from "../../api/hooks";
import type { Page } from "../../api/metrics";
import { Icon } from "../../components/icons";
import { t } from "../../i18n";
import { Pager } from "../../components/Pager";
import { skillsApi, type Asset } from "./api";
import { assetRow } from "./model";

export default function SkillManager() {
  const columns = [
    t("skills.col.skill"),
    t("skills.col.provider"),
    t("skills.col.version"),
    t("skills.col.license"),
    t("skills.col.description"),
  ];
  const [query, setQuery] = useState("");
  const { cursor, canPrev, push, pop, reset } = useCursorStack();
  const { data, loading, error, status } = useApi<Page<Asset>>(
    skillsApi.assets({ query, cursor }),
    false,
  );
  const next = data?.next_cursor;
  return <>
    <div className="page-head"><h1>{t("skills.title")}</h1></div>
    <section className="panel skills-panel">
      <header className="panel-head"><h2>{t("skills.catalog")}</h2></header>
      <div className="panel-body">
        <form className="work-controls" onSubmit={(event) => {
          event.preventDefault();
          setQuery(String(new FormData(event.currentTarget).get("query") ?? "").trim());
          reset();
        }}>
          <label className="search"><Icon name="search" size={16} /><input name="query" aria-label={t("skills.search")} placeholder={t("skills.search")} /></label>
          <button type="submit">{t("skills.searchBtn")}</button>
        </form>
        {loading ? <p className="empty" role="status">{t("skills.loading")}</p>
          : status === 401 ? <p className="notice"><a href="/api/v1/auth/oidc/login">{t("common.login")}</a>{t("skills.loginPost")}</p>
          : error ? <p className="empty" role="status">{t("skills.listFail")}</p>
          : data?.items.length ? <table role="table" aria-label={t("skills.catalog")}>
            <thead><tr>{columns.map((label) => <th key={label} scope="col">{label}</th>)}</tr></thead>
            <tbody role="rowgroup">{data.items.map((asset) => <tr key={asset.id} role="row">
              {assetRow(asset).map((value, index) => <td key={columns[index]} role="cell" data-label={columns[index]}>{value}</td>)}
            </tr>)}</tbody>
          </table> : <p className="empty">{t("skills.empty")}</p>}
        <div className="work-controls">
          {/* 다음 버튼은 오류 시에도 비활성 — canNext에 error를 반영한다. */}
          <Pager
            canPrev={canPrev}
            canNext={Boolean(next) && !error}
            loading={loading}
            onPrev={pop}
            onNext={() => push(next)}
          />
        </div>
      </div>
    </section>
  </>;
}
