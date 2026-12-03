import { useState } from "react";
import { useApi } from "../api/hooks";
import type { Page } from "../api/metrics";
import { Icon } from "./icons";

const columns = ["스킬", "제공자", "버전", "라이선스", "설명"];

interface Asset {
  id: string;
  name: string;
  provider: string;
  license: string;
  description_ko: string | null;
  latest_version: { source_ref: string } | null;
}

export default function SkillManager() {
  const [search, setSearch] = useState({ query: "", cursors: [""] });
  const cursor = search.cursors.at(-1) ?? "";
  const params = new URLSearchParams({ type: "skill", query: search.query, limit: "30" });
  if (cursor) params.set("cursor", cursor);
  const { data, loading, error, status } = useApi<Page<Asset>>(`/api/v1/assets?${params}`, false);
  const next = data?.next_cursor;
  return <>
    <div className="page-head"><h1>스킬 매니저</h1></div>
    <section className="panel skills-panel">
      <header className="panel-head"><h2>스킬 카탈로그</h2></header>
      <div className="panel-body">
        <form className="work-controls" onSubmit={(event) => {
          event.preventDefault();
          setSearch({ query: String(new FormData(event.currentTarget).get("query") ?? "").trim(), cursors: [""] });
        }}>
          <label className="search"><Icon name="search" size={16} /><input name="query" aria-label="스킬 검색" placeholder="스킬 검색" /></label>
          <button type="submit">검색</button>
        </form>
        {loading ? <p className="empty" role="status">스킬을 불러오는 중입니다.</p>
          : status === 401 ? <p className="notice"><a href="/api/v1/auth/oidc/login">로그인</a>하면 스킬을 조회할 수 있습니다.</p>
          : error ? <p className="empty" role="status">스킬을 불러오지 못했습니다.</p>
          : data?.items.length ? <table role="table" aria-label="스킬 카탈로그">
            <thead><tr>{columns.map((label) => <th key={label} scope="col">{label}</th>)}</tr></thead>
            <tbody role="rowgroup">{data.items.map((asset) => <tr key={asset.id} role="row">
              {[asset.name, asset.provider || "–", asset.latest_version?.source_ref || "–", asset.license || "미확인", asset.description_ko || "–"]
                .map((value, index) => <td key={columns[index]} role="cell" data-label={columns[index]}>{value}</td>)}
            </tr>)}</tbody>
          </table> : <p className="empty">검색 결과가 없습니다.</p>}
        <div className="work-controls">
          <button disabled={loading || search.cursors.length === 1} onClick={() => setSearch({ ...search, cursors: search.cursors.slice(0, -1) })}>이전</button>
          <button disabled={loading || error || !next} onClick={() => { if (next) setSearch({ ...search, cursors: [...search.cursors, next] }); }}>다음</button>
        </div>
      </div>
    </section>
  </>;
}
