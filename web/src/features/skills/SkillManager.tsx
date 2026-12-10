/** Skill Manager — 로컬 스킬 인벤토리 목록/주제 차트/3D 그래프 + 관리 ops.
 *  spec 010 US2+US3 — workmateboard v2/features/skills/index.tsx 이식.
 *  모든 변경은 POST /api/v1/skills/ops로 op를 큐잉하고 수집기가 비동기
 *  적용한다. ops_pending>0이면 10초 간격으로 목록을 다시 조회한다. */
import { Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import { useApi } from "../../api/hooks";
import { t } from "../../i18n";
import {
  createSkillOp,
  skillsApi,
  type SkillItem,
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
  // 재조회 중에는 items가 잠시 비어 상세 모달이 언마운트된다. 그러면 모달 내부 상태
  // (삭제 확인 단계 등)가 초기화되므로, 선택 항목을 ref로 유지해 재사용한다.
  const lastSelected = useRef<SkillItem | null>(null);
  const foundSelected = items.find((i) => skillKey(i) === selectedKey) ?? null;
  if (foundSelected) lastSelected.current = foundSelected;
  const selected = selectedKey ? (foundSelected ?? lastSelected.current) : null;

  // 필터가 바뀌면 표시 개수를 초기화한다.
  useEffect(() => { setVisibleCount(100); }, [q, source, enabledFilter]);
  const visibleItems = items.slice(0, visibleCount);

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

  // 선택된 스킬이 있을 때만 상세 모달을 렌더한다 — Stitch 중앙 팝업 패턴.
  const detailModal = selected ? (
    <dialog
      className="skill-modal"
      aria-label={selected.name}
      ref={(el) => { if (el && !el.open) el.showModal(); }}
      onCancel={() => setSelectedKey(null)}
      onClick={(e) => { if (e.target === e.currentTarget) setSelectedKey(null); }}
    >
      <SkillDetail
        key={skillKey(selected)}
        item={selected}
        onOp={runOp}
        onNotice={setNotice}
        onDeleted={() => { setSelectedKey(null); bump(); }}
        onClose={() => setSelectedKey(null)}
      />
    </dialog>
  ) : null;

  const selectSkill = (key: string) => setSelectedKey(key);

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

          {/* 소스 연결 상태 배너 — reachable=false가 명시된 소스만 경고 대상 */}
          {sources.length > 0 && !sources.some((s) => s.reachable !== false) && (
            <p className="notice" role="status">{t("skills.noSourceReachable")}</p>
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
                  <div className="skills-card-grid">
                    {visibleItems.map((it) => {
                      const key = skillKey(it);
                      const enabled = skillEnabled(it);
                      const meta = [
                        it.file_count != null ? t("skills.detail.files", { n: it.file_count }) : null,
                        it.size_bytes != null ? `${t("skills.detail.size")} ${fmtSize(it.size_bytes)}` : null,
                        it.mtime ? `${t("skills.detail.updated")} ${fmtMtimeShort(it.mtime)}` : null,
                      ].filter(Boolean).join(" · ");
                      return (
                        <article className="skills-card" key={key}>
                          <header className="skills-card-head">
                            <div className="skills-card-title">
                              <button
                                type="button"
                                className="skills-card-name"
                                onClick={() => selectSkill(key)}
                              >
                                {it.name}
                              </button>
                              <span className="pill">{topicLabel(skillTopic(it))}</span>
                            </div>
                            <div className="skills-card-tags">
                              {it.version && <span className="mono skills-card-ver">{it.version}</span>}
                              <span className="pill start">{it.source_id}</span>
                            </div>
                          </header>
                          {it.description && <p className="skills-card-desc">{it.description}</p>}
                          <div className="skills-card-chips">
                            <span className={`pill ${enabled ? "online" : "stale"}`}>
                              {enabled ? t("skills.filterEnabled") : t("skills.filterDisabled")}
                            </span>
                            {it.parse_error && <span className="pill danger" title={it.parse_error}>{t("skills.col.parseError")}</span>}
                            {it.has_skill_md === false && <span className="pill stale">{t("skills.col.noSkillMd")}</span>}
                            {it.machine_name && <span className="pill">{it.machine_name}</span>}
                          </div>
                          <footer className="skills-card-foot">
                            <span className="skills-card-meta">{meta}</span>
                            <span className="skills-card-actions">
                              <button
                                type="button"
                                className="panel-link"
                                onClick={() => selectSkill(key)}
                              >
                                {t("skills.card.detail")}
                              </button>
                              <EnabledSwitch
                                enabled={enabled}
                                label={it.name}
                                onToggle={() => {
                                  void (async () => {
                                    try {
                                      const rec = await runOp("set_enabled", {
                                        source_id: it.source_id,
                                        name: it.name,
                                        machine_id: it.machine_id,
                                        enabled: !enabled,
                                      });
                                      if (rec) setNotice(t("skills.op.pending"));
                                    } catch (e) {
                                      setNotice(e instanceof ApiError ? `HTTP ${e.status}` : String(e));
                                    }
                                  })();
                                }}
                              />
                            </span>
                          </footer>
                        </article>
                      );
                    })}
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
      {detailModal}
    </>
  );
}
