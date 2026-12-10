import { useEffect, useRef, useState } from "react";
import { ApiError } from "../../../api/client";
import { t } from "../../../i18n";
import {
  createSkillOp,
  getSkillOp,
  type SkillItem,
  type SkillOpRecord,
} from "../api";
import { fmtMtime, skillEnabled, skillTopic, topicLabel } from "../model";
import { EnabledSwitch } from "./EnabledSwitch";

type Tab = "overview" | "inspection" | "history" | "usage";

const TABS: Tab[] = ["overview", "inspection", "history", "usage"];

/** op 폴링 — done/failed 또는 90초 타임아웃까지 ~3초 간격 조회.
 *  signal이 abort되면 대기/요청을 즉시 중단하고 AbortError를 던진다. */
async function pollSkillOp(opId: number | string, signal?: AbortSignal): Promise<SkillOpRecord> {
  const abortError = () => new DOMException("The operation was aborted.", "AbortError");
  const deadline = Date.now() + 90_000;
  for (;;) {
    if (signal?.aborted) throw abortError();
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(resolve, 3000);
      signal?.addEventListener("abort", () => {
        clearTimeout(timer);
        reject(abortError());
      }, { once: true });
    });
    if (signal?.aborted) throw abortError();
    const op = await getSkillOp(opId, signal);
    if (op.status === "done" || op.status === "failed" || Date.now() > deadline) return op;
  }
}

interface OpHistoryEntry {
  op: string;
  status: string;
  at: string;
}

export function SkillDetail({ item, onOp, onNotice, onClose, onDeleted }: {
  item: SkillItem;
  /** op 큐잉 래퍼 — 목록 갱신+폴링 틱을 공통 처리한다. */
  onOp: (op: Parameters<typeof createSkillOp>[0], payload: Record<string, unknown>) => Promise<SkillOpRecord | null>;
  onNotice: (msg: string) => void;
  onClose: () => void;
  /** 삭제 완료 콜백 — 목록 갱신 + 모달 닫기. */
  onDeleted?: () => void;
}) {
  const [tab, setTab] = useState<Tab>("overview");
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [readState, setReadState] = useState<"idle" | "loading" | "failed">("idle");
  const [loadedContent, setLoadedContent] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [history, setHistory] = useState<OpHistoryEntry[]>([]);
  // 진행 중인 op 폴링의 취소 핸들 — 언마운트 시 abort해 폴링을 중단한다.
  const opPollAbort = useRef<AbortController | null>(null);
  useEffect(() => () => opPollAbort.current?.abort(), []);

  const content = editing ? draft : loadedContent;
  const hasContent = typeof content === "string" && content.length > 0;

  const opBase = { source_id: item.source_id, name: item.name, machine_id: item.machine_id };

  const reportErr = (e: unknown) => {
    onNotice(e instanceof ApiError ? `HTTP ${e.status}` : String(e));
  };

  const record = (op: string, rec: SkillOpRecord | null) => {
    if (rec) {
      setHistory((h) => [{ op, status: rec.status ?? "queued", at: new Date().toISOString() }, ...h].slice(0, 50));
    }
  };

  const loadContent = async () => {
    if (busy) return;
    setBusy("read");
    setReadState("loading");
    try {
      const op = await onOp("read_file", { ...opBase, path: "SKILL.md" });
      record("read_file", op);
      if (op?.id != null) {
        const ctrl = new AbortController();
        opPollAbort.current = ctrl;
        const done = await pollSkillOp(op.id, ctrl.signal);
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
      // 언마운트로 인한 abort는 실패가 아니다 — 상태를 건드리지 않는다.
      if (!opPollAbort.current?.signal.aborted) setReadState("failed");
    } finally {
      setBusy(null);
    }
  };

  const toggle = async () => {
    if (busy) return;
    setBusy("toggle");
    try {
      const rec = await onOp("set_enabled", { ...opBase, enabled: !skillEnabled(item) });
      record("set_enabled", rec);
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
      record("write_file", rec);
      if (!rec) return;
      setEditing(false);
      onNotice(t("skills.op.pending"));
    } catch (e) {
      reportErr(e);
    } finally {
      setBusy(null);
    }
  };

  /** 제거 op 큐잉 — 성공하면 onDeleted로 목록을 갱신하고 모달을 닫는다. */
  const doDelete = async () => {
    if (busy) return;
    setBusy("delete");
    try {
      const rec = await onOp("uninstall", opBase);
      record("uninstall", rec);
      if (!rec) return;
      onNotice(t("skills.delete.done"));
      setConfirmDelete(false);
      onDeleted?.();
    } catch (e) {
      reportErr(e);
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="panel skills-panel">
      <header className="panel-head skill-detail-head">
        <span className="skill-detail-eyebrow">Skill 상세보기</span>
        <button type="button" className="skill-close" onClick={onClose} aria-label={t("common.close")}>
          ✕
        </button>
      </header>
      <div className="panel-body">
        <div className="skill-detail-title-row">
          <h2 className="skill-detail-title">
            <span className="skill-detail-name">{item.name}</span>
            {item.version && <span className="mono skills-card-ver">{item.version}</span>}
            <span className="pill">{topicLabel(skillTopic(item))}</span>
            {!skillEnabled(item) && <span className="pill waiting">{t("skills.filterDisabled")}</span>}
          </h2>
          <span className="skill-detail-switch">
            <span className="skill-switch-label">
              {skillEnabled(item) ? "활성화" : "비활성화"}
            </span>
            <EnabledSwitch
              enabled={skillEnabled(item)}
              disabled={busy === "toggle"}
              onToggle={() => void toggle()}
              label={skillEnabled(item) ? t("skills.detail.disable") : t("skills.detail.enable")}
            />
          </span>
        </div>
        <div className="skill-detail-meta">
          <span className="pill start">{item.source_id}</span>
          {item.machine_name && <span className="pill">{item.machine_name}</span>}
        </div>
        {item.parse_error && (
          <p className="notice" role="status" style={{ marginTop: "8px" }}>
            {t("skills.detail.parseError")}: {item.parse_error}
          </p>
        )}
        {item.description && <p className="skill-detail-desc">{item.description}</p>}

        <div className="skill-tabs" role="tablist">
          {TABS.map((key) => (
            <button
              key={key}
              role="tab"
              aria-selected={tab === key}
              aria-pressed={tab === key}
              onClick={() => setTab(key)}
            >
              {t(`skills.detail.tab.${key}`)}
            </button>
          ))}
        </div>

        {tab === "overview" && (
          <div>
            <div className="panel" style={{ padding: "14px 16px", marginBottom: "12px" }}>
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
            </div>

            <div className="panel" style={{ padding: "14px 16px", marginBottom: "12px" }}>
              <h3 className="radar-h">{t("skills.detail.sourceTitle")}</h3>
              <div className="skill-detail-meta">
                <span className="pill">{t("skills.detail.source")}: {item.source_id}</span>
                {item.machine_name && <span className="pill">{t("skills.detail.machine")}: {item.machine_name}</span>}
              </div>
              <p className="panel-sub">
                {t("skills.detail.hash")}: {t("skills.detail.unverified")}
              </p>
            </div>

            <div className="panel" style={{ padding: "14px 16px" }}>
              <h3 className="radar-h">{t("skills.detail.permissions")}</h3>
              <p className="panel-sub">{t("skills.detail.permissionsMissing")}</p>
            </div>
          </div>
        )}

        {tab === "inspection" && (
          <div className="panel" style={{ padding: "14px 16px" }}>
            <p className="panel-sub">{t("skills.detail.inspectionMissing")}</p>
            <p className="panel-sub">{t("skills.detail.inspectionNote")}</p>
          </div>
        )}

        {tab === "history" && (
          <div className="panel" style={{ padding: "14px 16px" }}>
            {history.length === 0 ? (
              <p className="panel-sub">{t("skills.detail.historyEmpty")}</p>
            ) : (
              <ul>
                {history.map((h, i) => (
                  <li key={i}>
                    <code>{h.op}</code> → {h.status} · {fmtMtime(h.at)}
                  </li>
                ))}
              </ul>
            )}
            <p className="panel-sub">{t("skills.detail.historyNote")}</p>
          </div>
        )}

        {tab === "usage" && (
          <div className="panel" style={{ padding: "14px 16px" }}>
            <p className="panel-sub">{t("skills.detail.usageMissing")}</p>
            <p className="panel-sub">{t("skills.detail.usageNote")}</p>
          </div>
        )}
      </div>
      {confirmDelete ? (
        <footer className="skill-detail-foot skill-confirm">
          <p className="skill-confirm-body">
            {t("skills.delete.body", { name: item.name })}
          </p>
          <div className="skill-detail-actions">
            <button type="button" disabled={busy != null} onClick={() => setConfirmDelete(false)}>
              {t("skills.delete.cancel")}
            </button>
            <button
              type="button"
              className="skill-danger"
              disabled={busy != null}
              onClick={() => void doDelete()}
            >
              {busy === "delete" ? t("skills.detail.saving") : t("skills.delete.confirm")}
            </button>
          </div>
        </footer>
      ) : (
        <footer className="skill-detail-foot">
          <span className="skill-detail-note">{t("skills.delete.pendingNote")}</span>
          <div className="skill-detail-actions">
            <button type="button" onClick={onClose}>{t("common.close")}</button>
            <button
              type="button"
              className="skill-danger"
              disabled={busy != null}
              onClick={() => setConfirmDelete(true)}
            >
              {busy === "delete" ? t("skills.detail.saving") : t("skills.detail.delete")}
            </button>
          </div>
        </footer>
      )}
    </section>
  );
}
