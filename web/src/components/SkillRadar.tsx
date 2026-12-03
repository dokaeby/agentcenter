import { useEffect, useMemo, useState } from "react";
import { apiPost, ApiError } from "../api/client";
import { useApi } from "../api/hooks";

/** Skill Radar — workmateboard v2/features/radar 포팅.
 *  agentcenter 백엔드(/api/v1/radar/*) 계약 기준: 플랫폼/기간/날짜/언어/분류/최소스타
 *  필터 + 주제 탐색 + 저장소 상세. dev_review 실행은 agentcenter에 해당 API가 없어 제외. */

const FALLBACK_PLATFORMS = ["claude", "chatgpt", "gemini"];
const TAXONOMIES = ["all", "agents", "mcp", "skills", "plugins", "devtools", "automation", "data", "other"];
const LANGS = [
  { value: "ko", label: "한국어" },
  { value: "en", label: "English" },
  { value: "zh", label: "中文" },
] as const;
type Lang = (typeof LANGS)[number]["value"];
type Period = "daily" | "week" | "month";

interface RadarItem {
  rank?: number;
  repo?: string;
  repo_full_name?: string;
  url?: string;
  repo_url?: string;
  appearances?: number;
  description?: string;
  stars?: number;
  stars_today?: number | null;
  language?: string;
  license?: string;
  topics?: string[];
  taxonomy?: string;
  platform?: string;
  summary?: string[];
}
interface RadarRepoDetail extends RadarItem {
  readme_excerpt?: string;
  summaries?: Record<string, string[]>;
  related_topics?: string[];
  collected_date?: string;
  snapshot_platform?: string;
}
interface Topic { topic: string; count: number }
interface Related { topic: string; score: number }
interface ItemList { items?: RadarItem[]; status?: string; date?: string }
interface TopicsResponse { topics?: Topic[] }
interface DatesResponse { dates?: string[] }
interface RelatedResponse { related?: Related[] }
interface RepoResponse { item?: RadarRepoDetail }
interface StatusResponse { platforms?: string[] }
interface RunResponse { job_ids?: string[]; platforms?: string[] }

const name = (it: RadarItem) => it.repo_full_name || it.repo || "";
const link = (it: RadarItem) => it.repo_url || it.url || "";
const safeHttp = (u: string) => (/^https?:\/\//.test(u) ? u : "");
const fmtStars = (n?: number | null) => {
  const v = n || 0;
  return v >= 1000 ? `${(v / 1000).toFixed(1).replace(/\.0$/, "")}k` : String(v);
};
const LICENSE_SHORT: Record<string, string> = {
  "Apache-2.0": "Apache-2.0", MIT: "MIT", "BSD-2-Clause": "BSD-2", "BSD-3-Clause": "BSD-3",
  "GPL-3.0": "GPL-3", "GPL-2.0": "GPL-2", "AGPL-3.0": "AGPL-3", "MPL-2.0": "MPL-2.0",
  ISC: "ISC", Unlicense: "Unlicense", "CC0-1.0": "CC0", "0BSD": "0BSD",
};
const licenseShort = (l?: string) => {
  if (!l) return "";
  if (LICENSE_SHORT[l]) return LICENSE_SHORT[l];
  const g = l.match(/^GPL-(\d+\.0)/);
  if (g) return `GPL-${g[1]}`;
  const b = l.match(/^BSD-(\d)-Clause/);
  if (b) return `BSD-${b[1]}`;
  return l.length > 12 ? l.slice(0, 12) : l;
};
const qs = (p: Record<string, string>) => new URLSearchParams(p).toString();

export default function SkillRadar() {
  const [platform, setPlatform] = useState("claude");
  const [period, setPeriod] = useState<Period>("daily");
  const [date, setDate] = useState("");
  const [lang, setLang] = useState<Lang>("ko");
  const [taxFilter, setTaxFilter] = useState("all");
  const [minStars, setMinStars] = useState(0);
  const [topic, setTopic] = useState<string | null>(null);
  const [topicPlatform, setTopicPlatform] = useState("all");
  const [repoName, setRepoName] = useState<string | null>(null);
  const [refreshMsg, setRefreshMsg] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);

  const statusQ = useApi<StatusResponse>("/api/v1/radar/status", false);
  const platforms = statusQ.data?.platforms?.length ? statusQ.data.platforms : FALLBACK_PLATFORMS;
  useEffect(() => {
    if (platforms.length && !platforms.includes(platform)) setPlatform(platforms[0]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [statusQ.data]);

  const datesQ = useApi<DatesResponse>(`/api/v1/radar/dates?platform=${platform}&_r=${refreshTick}`, false);
  const dates = datesQ.data?.dates ?? [];
  useEffect(() => {
    if (dates.length && (!date || !dates.includes(date))) setDate(dates[0]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datesQ.data]);

  const topicsQ = useApi<TopicsResponse>("/api/v1/radar/topics", false);
  const allTopics = topicsQ.data?.topics ?? [];

  const inList = !topic && !repoName;
  const trendingQ = useApi<ItemList>(
    inList && period === "daily"
      ? `/api/v1/radar/trending?${qs({ platform, lang, ...(date ? { date } : {}), _r: String(refreshTick) })}`
      : null,
    false,
  );
  const rankingQ = useApi<ItemList>(
    inList && period !== "daily"
      ? `/api/v1/radar/ranking?${qs({ period: period === "week" ? "week" : "month", platform, lang, _r: String(refreshTick) })}`
      : null,
    false,
  );
  const topicReposQ = useApi<ItemList>(
    topic && !repoName
      ? `/api/v1/radar/topic-repos?${qs({ topic, platform: topicPlatform, lang, limit: "20", _r: String(refreshTick) })}`
      : null,
    false,
  );
  const relatedQ = useApi<RelatedResponse>(
    topic ? `/api/v1/radar/related-topics?${qs({ topic })}` : null,
    false,
  );
  const repoQ = useApi<RepoResponse>(
    repoName ? `/api/v1/radar/repo/${encodeURIComponent(repoName)}?${qs({ lang })}` : null,
    false,
  );

  const rawItems = useMemo(() => {
    if (repoName) return [];
    if (topic) return topicReposQ.data?.items ?? [];
    return period === "daily" ? (trendingQ.data?.items ?? []) : (rankingQ.data?.items ?? []);
  }, [repoName, topic, period, topicReposQ.data, trendingQ.data, rankingQ.data]);

  const items = useMemo(
    () => rawItems.filter((it) => (taxFilter === "all" || it.taxonomy === taxFilter) && (it.stars || 0) >= minStars),
    [rawItems, taxFilter, minStars],
  );

  const listLoading = topic ? topicReposQ.loading : period === "daily" ? trendingQ.loading : rankingQ.loading;
  const listError = topic ? topicReposQ.error : period === "daily" ? trendingQ.error : rankingQ.error;
  const topicCount = topic ? (allTopics.find((x) => x.topic === topic)?.count ?? 0) : 0;
  const related = (relatedQ.data?.related ?? []).filter((r) => r.topic !== topic).slice(0, 8);

  const selectTopic = (tp: string) => { setTopic(tp); setTopicPlatform("all"); setRepoName(null); };
  const clearTopic = () => { setTopic(null); setRepoName(null); };

  const refresh = async () => {
    setRefreshing(true);
    setRefreshMsg("수집 run 등록 중…");
    try {
      const r = await apiPost<RunResponse>(
        "/api/v1/radar/run",
        { platforms },
        { idempotencyKey: crypto.randomUUID() },
      );
      setRefreshMsg(`수집 작업 등록됨 — job ${(r.job_ids ?? []).join(", ") || "-"}`);
      setRefreshTick((t) => t + 1);
    } catch (e) {
      setRefreshMsg(e instanceof ApiError ? `수집 실패 (HTTP ${e.status})` : "수집 실패");
    } finally {
      setRefreshing(false);
    }
  };

  const authNeeded = [statusQ, topicsQ, datesQ, trendingQ, rankingQ, topicReposQ, relatedQ, repoQ]
    .some((q) => q.status === 401 || q.status === 403);

  return (
    <>
      <div className="page-head">
        <h1>Skill Radar</h1>
        <p>AI skill · plugin trending — GitHub Search · 일일 Top · LLM 요약</p>
      </div>
      {refreshMsg && <p className="notice" role="status">{refreshMsg}</p>}
      {authNeeded ? (
        <section className="panel"><div className="panel-body">
          <p className="notice"><a href="/api/v1/auth/oidc/login">로그인</a>하면 Skill Radar를 조회할 수 있습니다.</p>
        </div></section>
      ) : (
        <>
          <div className="work-controls radar-controls">
            <div className="work-controls">
              {platforms.map((p) => (
                <button key={p} aria-pressed={platform === p} onClick={() => setPlatform(p)}>{p}</button>
              ))}
            </div>
            <div className="work-controls">
              {(["daily", "week", "month"] as Period[]).map((p) => (
                <button key={p} aria-pressed={period === p} onClick={() => setPeriod(p)}>
                  {p === "daily" ? "일간" : p === "week" ? "주간" : "월간"}
                </button>
              ))}
            </div>
            {period === "daily" && (
              <label className="search">
                기준일
                <select value={date} onChange={(e) => setDate(e.target.value)} aria-label="기준일">
                  {!dates.length && <option value="">—</option>}
                  {dates.map((d) => <option key={d} value={d}>{d}</option>)}
                </select>
              </label>
            )}
            <label className="search">
              언어
              <select value={lang} onChange={(e) => setLang(e.target.value as Lang)} aria-label="요약 언어">
                {LANGS.map((l) => <option key={l.value} value={l.value}>{l.label}</option>)}
              </select>
            </label>
            <button onClick={refresh} disabled={refreshing}>수집</button>
          </div>

          <div className="work-controls">
            <label className="search">
              분류
              <select value={taxFilter} onChange={(e) => setTaxFilter(e.target.value)} aria-label="분류 필터">
                {TAXONOMIES.map((x) => <option key={x} value={x}>{x === "all" ? "전체" : x}</option>)}
              </select>
            </label>
            <label className="search">
              최소 스타 <span className="num">{fmtStars(minStars)}</span>
              <input type="range" min={0} max={50000} step={500} value={minStars}
                onChange={(e) => setMinStars(Number(e.target.value))} aria-label="최소 스타" />
            </label>
          </div>

          <div className="radar-layout">
            <section className="panel radar-topics">
              <header className="panel-head"><h2>관심 주제</h2><span className="panel-sub">최근 30일</span></header>
              <div className="panel-body">
                {topicsQ.loading ? <p className="empty">불러오는 중…</p>
                  : topicsQ.error ? <p className="empty">주제를 불러오지 못했습니다.</p>
                  : allTopics.length === 0 ? <p className="empty">주제 데이터가 없습니다</p>
                  : allTopics.map((tp) => (
                    <button key={tp.topic} className={`topic-item${topic === tp.topic ? " selected" : ""}`}
                      onClick={() => selectTopic(tp.topic)}>
                      <span className="topic-name"># {tp.topic}</span>
                      <span className="topic-count num">{tp.count}</span>
                    </button>
                  ))}
              </div>
            </section>

            <div className="radar-main">
              {topic && !repoName && (
                <div className="work-controls">
                  <button onClick={clearTopic}>← 트렌딩으로</button>
                  <strong>#{topic}</strong>
                  <span className="panel-sub">최근 30일 {topicCount}개 저장소</span>
                  <div className="work-controls">
                    {["all", ...platforms].map((p) => (
                      <button key={p} aria-pressed={topicPlatform === p} onClick={() => setTopicPlatform(p)}>{p}</button>
                    ))}
                  </div>
                </div>
              )}
              {related.length > 0 && topic && !repoName && (
                <div className="work-controls">
                  <span className="panel-sub">관련 주제</span>
                  {related.map((r) => (
                    <button key={r.topic} className="topic-chip" onClick={() => selectTopic(r.topic)}>#{r.topic}</button>
                  ))}
                </div>
              )}

              {repoName ? (
                repoQ.loading ? <section className="panel"><div className="panel-body"><p className="empty">불러오는 중…</p></div></section>
                  : repoQ.error || !repoQ.data?.item ? (
                    <section className="panel"><div className="panel-body">
                      <p className="empty">수집된 저장소가 아닙니다.</p>
                      <button onClick={() => setRepoName(null)}>← 트렌딩으로</button>
                    </div></section>
                  ) : (
                    <RepoDetail key={`${repoName}:${lang}`} item={repoQ.data.item} lang={lang}
                      onBack={() => setRepoName(null)} onTopic={selectTopic} />
                  )
              ) : listLoading ? (
                <section className="panel"><div className="panel-body"><p className="empty">불러오는 중…</p></div></section>
              ) : listError ? (
                <section className="panel"><div className="panel-body"><p className="empty">데이터를 불러오지 못했습니다.</p></div></section>
              ) : rawItems.length === 0 || items.length === 0 ? (
                <section className="panel"><div className="panel-body">
                  <p className="empty">
                    {rawItems.length > 0
                      ? "현재 필터(분류/최소 스타) 조건에 맞는 저장소가 없습니다."
                      : topic
                        ? "이 주제의 저장소가 없습니다."
                        : "아직 수집된 데이터가 없습니다. 매일 KST 06:00 자동 수집되거나 수집 버튼으로 시작하세요."}
                  </p>
                </div></section>
              ) : (
                <div className="radar-cards">
                  {items.map((it, i) => {
                    const n = name(it);
                    const u = safeHttp(link(it));
                    return (
                      <article className="panel radar-card" key={`${n}:${i}`}>
                        <div className="radar-card-head">
                          <span className="radar-rank num">{it.rank ?? ""}</span>
                          <button className="radar-repo" onClick={() => n && setRepoName(n)}>{n || "(unknown)"}</button>
                        </div>
                        {it.description && <p className="radar-desc">{it.description}</p>}
                        <div className="work-controls">
                          {it.platform && <span className="pill online">{it.platform}</span>}
                          {it.taxonomy && <span className="pill stale">{it.taxonomy}</span>}
                          {(it.appearances ?? 1) > 1 && <span className="pill stale">{it.appearances}회</span>}
                        </div>
                        <div className="work-controls">
                          {it.license
                            ? <span className="pill stale" title={`License: ${it.license}`}>{licenseShort(it.license)}</span>
                            : <span className="pill stale">라이선스 없음</span>}
                          {it.language && <span className="pill stale">{it.language}</span>}
                          <span className="num">★ {fmtStars(it.stars)}</span>
                          {it.stars_today == null ? <span className="num">—</span>
                            : it.stars_today > 0 ? <span className="num" style={{ color: "var(--green)" }}>▲ +{fmtStars(it.stars_today)}</span>
                            : <span className="num">±0</span>}
                        </div>
                        {(it.summary ?? []).length > 0 && (
                          <ul className="radar-summary">
                            {(it.summary ?? []).map((l, j) => <li key={j}>· {l}</li>)}
                          </ul>
                        )}
                        {(it.topics ?? []).length > 0 && (
                          <div className="work-controls">
                            {(it.topics ?? []).slice(0, 4).map((tp) => (
                              <button key={tp} className="topic-chip" onClick={() => selectTopic(tp)}>#{tp}</button>
                            ))}
                          </div>
                        )}
                        {u && <a className="panel-link" href={u} target="_blank" rel="noopener noreferrer">GitHub ↗</a>}
                      </article>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </>
  );
}

function RepoDetail({ item, lang, onBack, onTopic }: {
  item: RadarRepoDetail; lang: Lang;
  onBack: () => void; onTopic: (tp: string) => void;
}) {
  const summaries = item.summaries ?? {};
  const langs = Object.keys(summaries);
  const [pane, setPane] = useState<Lang>(langs.includes(lang) ? lang : (langs[0] as Lang) || "ko");
  const repoName_ = name(item);
  const repoUrl = safeHttp(link(item));
  return (
    <section className="panel">
      <header className="panel-head">
        <button className="panel-link" onClick={onBack}>← 트렌딩으로</button>
        <h2>{repoName_}</h2>
        <span className="spacer" />
        {repoUrl && <a className="panel-link" href={repoUrl} target="_blank" rel="noopener noreferrer">GitHub ↗</a>}
      </header>
      <div className="panel-body">
        {item.description && <p>{item.description}</p>}
        <div className="work-controls">
          {item.snapshot_platform && <span className="pill online">{item.snapshot_platform}</span>}
          {item.collected_date && <span className="panel-sub">수집일 {item.collected_date}</span>}
          {item.taxonomy && <span className="pill stale">{item.taxonomy}</span>}
          {item.language && <span className="pill stale">{item.language}</span>}
          <span className="num">★ {fmtStars(item.stars)}</span>
          {item.license
            ? <span className="pill stale" title={`License: ${item.license}`}>{licenseShort(item.license)}</span>
            : <span className="pill stale">라이선스 없음</span>}
          {(item.appearances ?? 1) > 1 && <span className="pill stale">{item.appearances}회</span>}
        </div>

        <h3 className="radar-h">요약</h3>
        {langs.length > 1 && (
          <div className="work-controls">
            {langs.map((lg) => (
              <button key={lg} aria-pressed={pane === lg} onClick={() => setPane(lg as Lang)}>
                {lg === "ko" ? "한국어" : lg === "en" ? "English" : "中文"}
              </button>
            ))}
          </div>
        )}
        <ul className="radar-summary">
          {(summaries[pane] ?? []).map((l, i) => <li key={i}>· {l}</li>)}
          {langs.length === 0 && <li>–</li>}
        </ul>

        {item.readme_excerpt && (
          <details className="radar-readme">
            <summary>README</summary>
            <pre>{item.readme_excerpt}</pre>
          </details>
        )}

        {(item.related_topics ?? []).length > 0 && (
          <>
            <h3 className="radar-h">관련 주제</h3>
            <div className="work-controls">
              {(item.related_topics ?? []).map((tp) => (
                <button key={tp} className="topic-chip" onClick={() => onTopic(tp)}>#{tp}</button>
              ))}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
