/** Skill Manager — 로컬 스킬 인벤토리 목록/주제 차트/3D 그래프 + 관리 ops.
 *  spec 010 US2+US3 — workmateboard v2/features/skills/index.tsx 이식.
 *  모든 변경은 POST /api/v1/skills/ops로 op를 큐잉하고 수집기가 비동기
 *  적용한다. ops_pending>0이면 10초 간격으로 목록을 다시 조회한다. */
import { Suspense, lazy, useEffect, useMemo, useState } from "react";
import { ApiError } from "../../api/client";
import { useApi } from "../../api/hooks";
import { Modal } from "../../components/common";
import { t } from "../../i18n";
import {
  createSkillOp,
  getSkillOp,
  skillsApi,
  type SkillItem,
  type SkillOpRecord,
  type SkillSource,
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
  fmtMtime,
  fmtMtimeShort,
  fmtSize,
  skillEnabled,
  skillKey,
  skillKpis,
  skillTopic,
  sourceLabel,
  topicLabel,
} from "./model";

const ENABLED_FILTERS = ["all", "true", "false"] as const;
type EnabledFilter = (typeof ENABLED_FILTERS)[number];
type Tab = "list" | "chart" | "graph" | "cyl";
type DialogKind = "install" | "upload" | null;

/** op 폴링 — done/failed 또는 90초 타임아웃까지 ~3초 간격 조회. */
async function pollSkillOp(opId: number | string): Promise<SkillOpRecord> {
  const deadline = Date.now() + 90_000;
  for (;;) {
    await new Promise((r) => setTimeout(r, 3000));
    const op = await getSkillOp(opId);
    if (op.status === "done" || op.status === "failed" || Date.now() > deadline) return op;
  }
}

function EnabledSwitch({ enabled, disabled, onToggle, label }: {
  enabled: boolean;
  disabled?: boolean;
  onToggle: () => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={enabled}
      aria-label={label}
      disabled={disabled}
      onClick={(e) => { e.stopPropagation(); onToggle(); }}
      className={`skill-switch${enabled ? " on" : ""}`}
    >
      <span className="skill-switch-knob" />
    </button>
  );
}

function SourceSelect({ sources, value, onChange, allowAll, withMachine }: {
  sources: SkillSource[];
  value: string;
  onChange: (v: string) => void;
  allowAll?: boolean;
  /** 다이얼로그용 — "machine_id|source_id" 복합값을 value로 쓴다
   *  (서로 다른 머신이 같은 source_id를 가질 수 있어 구분 필요). */
  withMachine?: boolean;
}) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} aria-label={t("skills.source")}>
      {allowAll && <option value="">{t("skills.allSources")}</option>}
      {sources.map((s) => (
        <option
          key={`${s.machine_id ?? ""}:${s.id}`}
          value={withMachine ? `${s.machine_id ?? ""}|${s.id}` : s.id}
          disabled={s.reachable === false}
        >
          {sourceLabel(s)}{s.reachable === false ? ` (${t("skills.detail.unreachableSource")})` : ""}
        </option>
      ))}
    </select>
  );
}

function SkillDetail({ item, onOp, onNotice, onDeleted, onClose }: {
  item: SkillItem;
  /** op 큐잉 래퍼 — 목록 갱신+폴링 틱을 공통 처리한다. */
  onOp: (op: Parameters<typeof createSkillOp>[0], payload: Record<string, unknown>) => Promise<SkillOpRecord | null>;
  onNotice: (msg: string) => void;
  onDeleted: () => void;
  onClose: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [readState, setReadState] = useState<"idle" | "loading" | "failed">("idle");
  const [loadedContent, setLoadedContent] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const content = editing ? draft : loadedContent;
  const hasContent = typeof content === "string" && content.length > 0;

  const opBase = { source_id: item.source_id, name: item.name, machine_id: item.machine_id };

  const reportErr = (e: unknown) => {
    onNotice(e instanceof ApiError ? `HTTP ${e.status}` : String(e));
  };

  const loadContent = async () => {
    if (busy) return;
    setBusy("read");
    setReadState("loading");
    try {
      const op = await onOp("read_file", { ...opBase, path: "SKILL.md" });
      if (op?.id != null) {
        const done = await pollSkillOp(op.id);
        if (done.status === "done" && done.result?.content != null) {
          setLoadedContent(done.result.content);
          setReadState("idle");
        } else {
          setReadState("failed");
        }
      } else {
        setReadState("failed");
      }
    } catch {
      setReadState("failed");
    } finally {
      setBusy(null);
    }
  };

  const toggle = async () => {
    if (busy) return;
    setBusy("toggle");
    try {
      const rec = await onOp("set_enabled", { ...opBase, enabled: !skillEnabled(item) });
      if (rec) onNotice(t("skills.op.pending"));
    } catch (e) {
      reportErr(e);
    } finally {
      setBusy(null);
    }
  };

  const startEdit = () => {
    setDraft(loadedContent ?? "");
    setEditing(true);
  };

  const save = async () => {
    if (busy) return;
    setBusy("save");
    try {
      const rec = await onOp("write_file", { ...opBase, path: "SKILL.md", content: draft });
      if (!rec) return;
      setEditing(false);
      onNotice(t("skills.op.pending"));
    } catch (e) {
      reportErr(e);
    } finally {
      setBusy(null);
    }
  };

  const doDelete = async () => {
    if (busy) return;
    setBusy("delete");
    try {
      const rec = await onOp("uninstall", opBase);
      if (!rec) return;
      onNotice(t("skills.delete.done"));
      onDeleted();
    } catch (e) {
      reportErr(e);
    } finally {
      setBusy(null);
      setConfirmDelete(false);
    }
  };

  return (
    <section className="panel skills-panel">
      <header className="panel-head">
        <h2>
          <span className="skill-detail-name">{item.name}</span>
          <span className="pill">{item.source_id}</span>
          {!skillEnabled(item) && <span className="pill waiting">{t("skills.filterDisabled")}</span>}
          {item.machine_name && <span className="pill">{item.machine_name}</span>}
        </h2>
        <EnabledSwitch
          enabled={skillEnabled(item)}
          disabled={busy === "toggle"}
          onToggle={() => void toggle()}
          label={skillEnabled(item) ? t("skills.detail.disable") : t("skills.detail.enable")}
        />
        <button type="button" onClick={onClose} aria-label={t("common.close")}>
          ✕
        </button>
      </header>
      <div className="panel-body">
        <div className="skill-detail-meta">
          <span className="pill">{topicLabel(skillTopic(item))}</span>
          {item.version && <span className="pill">{t("skills.detail.version")} {item.version}</span>}
          {item.file_count != null && <span className="pill">{t("skills.detail.files", { n: item.file_count })}</span>}
          {item.size_bytes != null && <span className="pill">{t("skills.detail.size")} {fmtSize(item.size_bytes)}</span>}
          {item.mtime && <span className="pill">{t("skills.detail.updated")} {fmtMtime(item.mtime)}</span>}
          {(item.allowed_tools || []).length > 0 && (
            <span className="pill">{t("skills.detail.allowedTools")}: {(item.allowed_tools || []).join(", ")}</span>
          )}
        </div>
        {item.parse_error && (
          <p className="notice" role="status">
            {t("skills.detail.parseError")}: {item.parse_error}
          </p>
        )}
        {item.description && <p className="skill-detail-desc">{item.description}</p>}

        <div className="skill-detail-content-head">
          <span className="skill-detail-label">{t("skills.detail.content")}</span>
          {!editing && hasContent && (
            <button className="panel-link" disabled={busy != null} onClick={startEdit}>
              {t("skills.detail.edit")}
            </button>
          )}
        </div>

        {editing ? (
          <div>
            <textarea
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              rows={16}
              className="skill-editor"
            />
            <div className="work-controls" style={{ justifyContent: "flex-end" }}>
              <button disabled={busy != null} onClick={() => setEditing(false)}>
                {t("skills.detail.cancel")}
              </button>
              <button disabled={busy != null} onClick={() => void save()}>
                {busy === "save" ? t("skills.detail.saving") : t("skills.detail.save")}
              </button>
            </div>
          </div>
        ) : hasContent ? (
          <pre className="skill-md-view">{content}</pre>
        ) : (
          <div className="skill-detail-empty">
            <span className="empty">{t("skills.detail.noContent")}</span>
            {readState === "idle" && item.has_skill_md !== false && (
              <button disabled={busy != null} onClick={() => void loadContent()}>
                {t("skills.detail.loadContent")}
              </button>
            )}
            {readState === "loading" && <span className="empty">{t("skills.detail.loadingContent")}</span>}
            {readState === "failed" && <span className="notice">{t("skills.detail.contentFail")}</span>}
          </div>
        )}

        <div className="skill-detail-foot">
          <button
            className="skill-danger"
            disabled={busy != null}
            onClick={() => setConfirmDelete(true)}
          >
            {t("skills.detail.delete")}
          </button>
        </div>
      </div>

      {confirmDelete && (
        <Modal title={t("skills.delete.title")} close={() => setConfirmDelete(false)}>
          <p className="skill-delete-body">
            {t("skills.delete.body", { name: item.name })}
          </p>
          <div className="work-controls" style={{ justifyContent: "flex-end" }}>
            <button disabled={busy != null} onClick={() => setConfirmDelete(false)}>
              {t("skills.delete.cancel")}
            </button>
            <button className="skill-danger" disabled={busy != null} onClick={() => void doDelete()}>
              {t("skills.delete.confirm")}
            </button>
          </div>
        </Modal>
      )}
    </section>
  );
}

function InstallDialog({ sources, onClose, onOp, onDone }: {
  sources: SkillSource[];
  onClose: () => void;
  onOp: (op: "install_git", payload: Record<string, unknown>) => Promise<SkillOpRecord | null>;
  onDone: () => void;
}) {
  const [repoUrl, setRepoUrl] = useState("");
  const [name, setName] = useState("");
  const [git, setGit] = useState("");
  const [sourceId, setSourceId] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const reachable = sources.filter((s) => s.reachable !== false);
  useEffect(() => {
    if (!sourceId && reachable.length) setSourceId(`${reachable[0]!.machine_id ?? ""}|${reachable[0]!.id}`);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sources]);

  const submit = async () => {
    if (busy || !sourceId || !repoUrl.trim()) return;
    setBusy(true);
    setErr("");
    try {
      const [mId, sId] = sourceId.split("|");
      const payload: Record<string, unknown> = {
        source_id: sId ?? sourceId,
        machine_id: mId ?? "",
        url: repoUrl.trim(),
      };
      if (name.trim()) payload.name = name.trim();
      if (git.trim()) payload.ref = git.trim();
      const rec = await onOp("install_git", payload);
      if (!rec) { setErr(t("skills.op.forbidden")); return; }
      onDone();
      onClose();
    } catch (e) {
      setErr(e instanceof ApiError ? `HTTP ${e.status}` : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={t("skills.install.title")} close={onClose}>
      <div className="skill-form">
        <label>
          {t("skills.install.source")}
          <SourceSelect sources={reachable} value={sourceId} onChange={setSourceId} withMachine />
        </label>
        <label>
          {t("skills.install.repoUrl")}
          <input
            value={repoUrl}
            onChange={(e) => setRepoUrl(e.target.value)}
            placeholder={t("skills.install.repoUrlPh")}
          />
        </label>
        <label>
          {t("skills.install.name")}
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t("skills.install.namePh")} />
        </label>
        <label>
          {t("skills.install.git")}
          <input value={git} onChange={(e) => setGit(e.target.value)} placeholder={t("skills.install.gitPh")} />
        </label>
        {!reachable.length && <p className="notice">{t("skills.noSourceReachable")}</p>}
        {err && <p className="notice" role="status">{err}</p>}
        <div className="work-controls" style={{ justifyContent: "flex-end" }}>
          <button disabled={busy} onClick={onClose}>{t("common.close")}</button>
          <button disabled={busy || !sourceId || !repoUrl.trim()} onClick={() => void submit()}>
            {t("skills.install.submit")}
          </button>
        </div>
      </div>
    </Modal>
  );
}

function UploadDialog({ sources, onClose, onOp, onDone }: {
  sources: SkillSource[];
  onClose: () => void;
  onOp: (op: "upload", payload: Record<string, unknown>) => Promise<SkillOpRecord | null>;
  onDone: () => void;
}) {
  const [name, setName] = useState("");
  const [skillMd, setSkillMd] = useState("");
  const [sourceId, setSourceId] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const reachable = sources.filter((s) => s.reachable !== false);
  useEffect(() => {
    if (!sourceId && reachable.length) setSourceId(`${reachable[0]!.machine_id ?? ""}|${reachable[0]!.id}`);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sources]);

  const submit = async () => {
    if (busy || !sourceId || !name.trim() || !skillMd.trim()) return;
    setBusy(true);
    setErr("");
    try {
      const [mId, sId] = sourceId.split("|");
      const rec = await onOp("upload", {
        source_id: sId ?? sourceId,
        machine_id: mId ?? "",
        name: name.trim(),
        files: [{ path: "SKILL.md", content: skillMd }],
      });
      if (!rec) { setErr(t("skills.op.forbidden")); return; }
      onDone();
      onClose();
    } catch (e) {
      setErr(e instanceof ApiError ? `HTTP ${e.status}` : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={t("skills.upload.title")} close={onClose}>
      <div className="skill-form">
        <label>
          {t("skills.install.source")}
          <SourceSelect sources={reachable} value={sourceId} onChange={setSourceId} withMachine />
        </label>
        <label>
          {t("skills.upload.name")}
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t("skills.upload.namePh")} />
        </label>
        <label>
          {t("skills.upload.skillMd")}
          <textarea
            value={skillMd}
            onChange={(e) => setSkillMd(e.target.value)}
            rows={12}
            placeholder={t("skills.upload.skillMdPh")}
            className="skill-editor"
          />
        </label>
        {!reachable.length && <p className="notice">{t("skills.noSourceReachable")}</p>}
        {err && <p className="notice" role="status">{err}</p>}
        <div className="work-controls" style={{ justifyContent: "flex-end" }}>
          <button disabled={busy} onClick={onClose}>{t("common.close")}</button>
          <button disabled={busy || !sourceId || !name.trim() || !skillMd.trim()} onClick={() => void submit()}>
            {t("skills.upload.submit")}
          </button>
        </div>
      </div>
    </Modal>
  );
}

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

      {dialog === "install" && (
        <InstallDialog sources={sources} onClose={() => setDialog(null)} onOp={runOp} onDone={bump} />
      )}
      {dialog === "upload" && (
        <UploadDialog sources={sources} onClose={() => setDialog(null)} onOp={runOp} onDone={bump} />
      )}
    </>
  );
}
