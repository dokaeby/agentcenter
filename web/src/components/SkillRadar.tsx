import { useState } from "react";
import { useApi } from "../api/hooks";

const PLATFORMS = ["claude", "chatgpt", "gemini"] as const;

interface RadarItem {
  rank: number;
  repo: string;
  url: string;
  description: string;
  stars: number;
  stars_today: number;
  language: string;
  license: string;
  summary: string[];
}

interface RadarResponse {
  platform: string;
  date: string;
  status?: string;
  items: RadarItem[];
}

const fmt = (n: number) => n.toLocaleString("ko-KR");

/** Skill Radar — /api/v1/radar/trending 실데이터. 플랫폼 탭으로 전환. */
export default function SkillRadar() {
  const [platform, setPlatform] = useState<string>("claude");
  const { data, loading, error, status } = useApi<RadarResponse>(
    `/api/v1/radar/trending?platform=${platform}&lang=ko`,
    false,
  );
  const items = data?.items ?? [];

  return (
    <>
      <div className="page-head"><h1>Skill Radar</h1></div>
      <section className="panel skills-panel">
        <header className="panel-head">
          <h2>트렌딩 스킬/리포지토리</h2>
          {data?.date && <span className="panel-sub">{data.date}</span>}
          <span className="spacer" />
          <div className="work-controls">
            {PLATFORMS.map((p) => (
              <button key={p} aria-pressed={platform === p} onClick={() => setPlatform(p)}>
                {p}
              </button>
            ))}
          </div>
        </header>
        <div className="panel-body">
          {loading ? (
            <p className="empty" role="status">레이다 데이터를 불러오는 중입니다.</p>
          ) : status === 401 || status === 403 ? (
            <p className="notice"><a href="/api/v1/auth/oidc/login">로그인</a>하면 Skill Radar를 조회할 수 있습니다.</p>
          ) : error ? (
            <p className="empty" role="status">레이다 데이터를 불러오지 못했습니다.</p>
          ) : data?.status === "no_snapshot" || items.length === 0 ? (
            <p className="empty">이 플랫폼의 수집 데이터가 아직 없습니다.</p>
          ) : (
            <table role="table" aria-label="Skill Radar 트렌딩">
              <thead>
                <tr>
                  <th scope="col">#</th>
                  <th scope="col">리포지토리</th>
                  <th scope="col">설명</th>
                  <th scope="col">언어</th>
                  <th scope="col">Stars</th>
                  <th scope="col">오늘</th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                {items.map((item) => (
                  <tr key={item.repo} role="row">
                    <td role="cell" data-label="#">{item.rank}</td>
                    <td role="cell" data-label="리포지토리">
                      {/^https?:\/\//.test(item.url) ? (
                        <a href={item.url} target="_blank" rel="noreferrer">{item.repo}</a>
                      ) : (
                        item.repo
                      )}
                    </td>
                    <td role="cell" data-label="설명">{item.description || "–"}</td>
                    <td role="cell" data-label="언어">{item.language || "–"}</td>
                    <td role="cell" data-label="Stars" className="num">{fmt(item.stars)}</td>
                    <td role="cell" data-label="오늘" className="num">+{fmt(item.stars_today)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </>
  );
}
