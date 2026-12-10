/** Skill Manager — 로컬 스킬 인벤토리 목록/주제 차트/3D 그래프 + 관리 ops.
 *  spec 010 US2+US3 — workmateboard v2/features/skills/index.tsx 이식.
 *  모든 변경은 POST /api/v1/skills/ops로 op를 큐잉하고 수집기가 비동기
 *  적용한다. ops_pending>0이면 10초 간격으로 목록을 다시 조회한다. */
import { Suspense, lazy, useEffect, useMemo, useState } from "react";
import { ApiError } from "../../api/client";
import { useApi } from "../../api/hooks";
import { t } from "../../i18n";
import {
  createSkillOp,
  skillsApi,
  type SkillOpRecord,
  type SkillsResponse,
} from "./api";
import { SkillsBarChart } from "./barchart";
// three.js는 무거우므로 3D 탭을 열 때만 로드한다.
const SkillsGraph3D = lazy(() =>
  import("./graph3d").then((m) => ({ default: m.SkillsGraph3D })),
);
const SkillsCylMatrix = lazy(() =>
  import("./cylmatrix").then((m) => ({ default: m.SkillsCylMatrix })),
);
import {
  applyFilters,
  fmtMtimeShort,
  fmtSize,
  skillEnabled,
  skillKey,
  skillKpis,
  skillTopic,
  topicLabel,
} from "./model";
import { EnabledSwitch } from "./components/EnabledSwitch";
import { InstallDialog } from "./components/InstallDialog";
import { SkillDetail } from "./components/SkillDetail";
import { SourceSelect } from "./components/SourceSelect";
import { UploadDialog } from "./components/UploadDialog";

const ENABLED_FILTERS = ["all", "true", "false"] as const;
type EnabledFilter = (typeof ENABLED_FILTERS)[number];
type Tab = "list" | "chart" | "graph" | "cyl";
type DialogKind = "install" | "upload" | null;

export default function SkillManager() {
  const [tab, setTab] = useState<Tab>("list");
  const [qDraft, setQDraft] = useState("");
  const [q, setQ] = useState("");
  const [source, setSource] = useState("");
  const [enabledFilter, setEnabledFilter] = useState<EnabledFilter>("all");
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [visibleCount, setVisibleCount] = useState(100);
  const [notice, setNotice] = useState("");
  const [dialog, setDialog] = useState<DialogKind>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  const listPath = skillsApi.list({ q, source, enabled: enabledFilter, refreshTick });
  const { data, loading, error, status } = useApi<SkillsResponse>(listPath, false);

  const sources = data?.sources ?? [];
  const rawItems = data?.items ?? [];
  const opsPending = data?.ops_pending ?? 0;

  // ops_pending>0이면 10초 간격으로 재조회 — 수집기 적용 결과를 반영.
  useEffect(() => {
    if (!opsPending) return;
    const id = setInterval(() => setRefreshTick((v) => v + 1), 10_000);
    return () => clearInterval(id);
  }, [opsPending]);

  // 서버 필터 결과에 동일 규칙을 한 번 더 적용(방어적 이중 필터).
  const items = useMemo(
    () => applyFilters(rawItems, { q, source, enabled: enabledFilter }),
    [rawItems, q, source, enabledFilter],
  );
  const kpis = useMemo(() => skillKpis(items, sources, opsPending), [items, sources, opsPending]);
  const selected = items.find((i) => skillKey(i) === selectedKey) ?? null;

  // 필터가 바뀌면 표시 개수를 초기화한다.
  useEffect(() => { setVisibleCount(100); }, [q, source, enabledFilter]);
  const visibleItems = items.slice(0, visibleCount);

  // 좁은 화면(≤1100px)에서는 상세 컬럼이 목록 아래에 쌓이므로 선택 시
  // 화면으로 스크롤한다 — 데스크톱 2단 레이아웃에서는 옆에 보여 스크롤 불필요.
  const selectSkill = (key: string | null) => {
    setSelectedKey(key);
    if (key && window.matchMedia("(max-width: 1100px)").matches) {
      // React 커밋 후 DOM에 detail-col이 생기므로 한 틱 뒤에 스크롤.
      setTimeout(
        () => document.querySelector(".skills-detail-col")?.scrollIntoView({ block: "start" }),
        60,
      );
    }
  };

  const bump = () => setRefreshTick((v) => v + 1);

  /** op 생성 공통 래퍼 — 성공 시 목록 갱신+pending 안내, 실패는 예외 전파. */
  const runOp = async (
    op: Parameters<typeof createSkillOp>[0],
    payload: Record<string, unknown>,
  ): Promise<SkillOpRecord | null> => {
    try {
      const rec = await createSkillOp(op, payload);
      bump();
      return rec;
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) {
        setNotice(t("skills.op.forbidden"));
        return null;
      }
      throw e;
    }
  };

  // 선택된 스킬이 있을 때만 상세 컬럼을 렌더한다 — 미선택 시 테이블이
  // 전체 폭을 쓰도록 두 번째 그리드 컬럼을 만들지 않는다.
  const detailPanel = selected ? (
    <SkillDetail
      key={skillKey(selected)}
      item={selected}
      onOp={runOp}
      onNotice={setNotice}
      onDeleted={() => { setSelectedKey(null); bump(); }}
      onClose={() => setSelectedKey(null)}
    />
  ) : null;

  const tabs: { key: Tab; label: string }[] = [
    { key: "list", label: t("skills.tab.list") },
    { key: "chart", label: t("skills.tab.chart") },
    { key: "graph", label: t("skills.tab.graph") },
    { key: "cyl", label: t("skills.tab.cyl") },
  ];

  return (
    <>
      <div className="page-head">
        <h1>{t("skills.title")}</h1>
        <p>{t("skills.desc")}</p>
      </div>

      <section className="panel skills-panel">
        <header className="panel-head">
          <h2>{t("skills.localTitle")}</h2>
          <div className="work-controls" style={{ border: 0, padding: 0 }}>
            <button onClick={() => { setDialog("install"); }}>{t("skills.install")}</button>
            <button onClick={() => { setDialog("upload"); }}>{t("skills.upload")}</button>
            <button onClick={bump}>{t("common.refresh")}</button>
            {opsPending > 0 && <span className="pill waiting">{t("skills.kpi.opsPending")}: {opsPending}</span>}
          </div>
        </header>
        <div className="panel-body">
          {/* 뷰 탭 */}
          <div className="skills-tabs" role="tablist">
            {tabs.map((tb) => (
              <button
                key={tb.key}
                role="tab"
                aria-pressed={tab === tb.key}
                onClick={() => setTab(tb.key)}
              >
                {tb.label}
              </button>
            ))}
          </div>

          {notice && (
            <p className="notice" role="status">
              {notice}
              <button onClick={() => setNotice("")}>✕</button>
            </p>
          )}

          {tab === "list" && (
            <>
              {/* KPI */}
              <div className="skills-kpi-grid">
                {([
                  [t("skills.kpi.total"), kpis.total],
                  [t("skills.kpi.enabled"), kpis.enabled],
                  [t("skills.kpi.disabled"), kpis.disabled],
                  [t("skills.kpi.sources"), kpis.sources],
                  [t("skills.kpi.opsPending"), kpis.opsPending],
                ] as const).map(([label, val]) => (
                  <div key={label} className="skills-kpi">
                    <span className="skills-kpi-label">{label}</span>
                    <span className="skills-kpi-value">{val}</span>
                  </div>
                ))}
              </div>

              {/* 검색 + 필터 */}
              <form
                className="work-controls"
                onSubmit={(e) => {
                  e.preventDefault();
                  setQ(qDraft.trim());
                }}
              >
                <label className="search">
                  <input
                    value={qDraft}
                    onChange={(e) => setQDraft(e.target.value)}
                    placeholder={t("skills.searchPh")}
                    aria-label={t("skills.searchPh")}
                  />
                </label>
                <button type="submit">{t("skills.searchBtn")}</button>
                <SourceSelect sources={sources} value={source} onChange={setSource} allowAll />
                <span className="skills-filter-group">
                  {ENABLED_FILTERS.map((f) => (
                    <button
                      key={f}
                      aria-pressed={enabledFilter === f}
                      onClick={() => setEnabledFilter(f)}
                    >
                      {f === "all" ? t("skills.filterAll") : f === "true" ? t("skills.filterEnabled") : t("skills.filterDisabled")}
                    </button>
                  ))}
                </span>
              </form>

              {loading ? <p className="empty" role="status">{t("skills.loading")}</p>
                : status === 401 ? <p className="notice" role="status"><a href="/api/v1/auth/oidc/login">{t("common.login")}</a>{t("skills.loginPost")}</p>
                : error ? <p className="empty" role="status">{t("skills.listFail")}</p>
                : !items.length ? <p className="empty">{t("skills.empty")}</p>
                : (
                  <div className={`skills-list-grid${selected ? "" : " skills-list-grid-solo"}`}>
                    <div className="skills-table-wrap">
                      <table aria-label={t("skills.localTitle")}>
                        <thead>
                          <tr>
                            <th>{t("skills.col.name")}</th>
                            <th>{t("skills.col.source")}</th>
                            <th>{t("skills.col.version")}</th>
                            <th>{t("skills.col.files")}</th>
                            <th>{t("skills.col.size")}</th>
                            <th>{t("skills.col.updated")}</th>
                            <th>{t("skills.col.enabled")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {visibleItems.map((it) => {
                            const key = skillKey(it);
                            const active = key === selectedKey;
                            return (
                              <tr
                                key={key}
                                onClick={() => selectSkill(active ? null : key)}
                                className={active ? "skills-row-active" : undefined}
                                style={{ cursor: "pointer" }}
                              >
                                <td data-label={t("skills.col.name")}>
                                  <span className="skill-cell-name">{it.name}</span>
                                  {it.description && <span className="skill-cell-sub">{it.description}</span>}
                                  <span className="pill">{topicLabel(skillTopic(it))}</span>
                                  {it.parse_error && <span className="pill danger" title={it.parse_error}>{t("skills.col.parseError")}</span>}
                                  {it.has_skill_md === false && <span className="pill stale">{t("skills.col.noSkillMd")}</span>}
                                </td>
                                <td data-label={t("skills.col.source")}>
                                  <span className="pill">{it.source_id}</span>
                                  {it.machine_name && <span className="skill-cell-sub">{it.machine_name}</span>}
                                </td>
                                <td data-label={t("skills.col.version")}>{it.version || "–"}</td>
                                <td data-label={t("skills.col.files")}>{it.file_count ?? "–"}</td>
                                <td data-label={t("skills.col.size")}>{fmtSize(it.size_bytes)}</td>
                                <td data-label={t("skills.col.updated")}>{fmtMtimeShort(it.mtime)}</td>
                                <td data-label={t("skills.col.enabled")}>
                                  <EnabledSwitch
                                    enabled={skillEnabled(it)}
                                    label={it.name}
                                    onToggle={() => {
                                      void (async () => {
                                        try {
                                          const rec = await runOp("set_enabled", {
                                            source_id: it.source_id,
                                            name: it.name,
                                            machine_id: it.machine_id,
                                            enabled: !skillEnabled(it),
                                          });
                                          if (rec) setNotice(t("skills.op.pending"));
                                        } catch (e) {
                                          setNotice(e instanceof ApiError ? `HTTP ${e.status}` : String(e));
                                        }
                                      })();
                                    }}
                                  />
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                    {detailPanel && <div className="skills-detail-col">{detailPanel}</div>}
                  </div>
                )
              }
              {items.length > visibleCount && (
                <p className="empty">
                  <button onClick={() => setVisibleCount((v) => v + 200)}>
                    {t("skills.showMore", { n: Math.min(200, items.length - visibleCount) })}
                  </button>
                </p>
              )}
            </>
          )}

          {tab !== "list" && (
            loading ? <p className="empty" role="status">{t("skills.loading")}</p>
              : status === 401 ? <p className="notice" role="status"><a href="/api/v1/auth/oidc/login">{t("common.login")}</a>{t("skills.loginPost")}</p>
              : error ? <p className="empty" role="status">{t("skills.listFail")}</p>
              : (
                <div className={`skills-list-grid${selected ? "" : " skills-list-grid-solo"}`}>
                  <div className="skills-chart-col">
                    {tab === "chart" ? <SkillsBarChart items={items} /> : tab === "cyl" ? (
                      <Suspense fallback={<p className="empty">{t("common.loading")}</p>}>
                        <SkillsCylMatrix items={items} />
                      </Suspense>
                    ) : (
                      <Suspense fallback={<p className="empty">{t("common.loading")}</p>}>
                        <SkillsGraph3D
                          items={items}
                          selectedKey={selectedKey}
                          onSelect={(it) => selectSkill(skillKey(it))}
                        />
                      </Suspense>
                    )}
                  </div>
                  {detailPanel && <div className="skills-detail-col">{detailPanel}</div>}
                </div>
              )
          )}
        </div>
      </section>

      <details className="panel">
        <summary>{t("skills.limits.title")}</summary>
        <ul>
          <li>{t("skills.limits.async")}</li>
          <li>{t("skills.limits.scan")}</li>
          <li>{t("skills.limits.korean")}</li>
          <li>{t("skills.limits.recovery")}</li>
          <li>{t("skills.limits.disabled")}</li>
        </ul>
      </details>

      {dialog === "install" && (
        <InstallDialog sources={sources} onClose={() => setDialog(null)} onOp={runOp} onDone={bump} />
      )}
      {dialog === "upload" && (
        <UploadDialog sources={sources} onClose={() => setDialog(null)} onOp={runOp} onDone={bump} />
      )}
    </>
  );
}
