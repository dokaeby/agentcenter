import { useState } from "react";
import { useApi, useCursorStack } from "../api/hooks";
import type { Page } from "../api/metrics";
import { Icon } from "./icons";
import { Pager } from "./Pager";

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
  const [query, setQuery] = useState("");
  const { cursor, canPrev, push, pop, reset } = useCursorStack();
  const params = new URLSearchParams({ type: "skill", query, limit: "30" });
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
          setQuery(String(new FormData(event.currentTarget).get("query") ?? "").trim());
          reset();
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
