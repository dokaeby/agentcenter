import { useState } from "react";
import { useApi } from "../../../api/hooks";
import { Modal, fmtTime } from "../../../components/common";
import { t } from "../../../i18n";
import { skillsApi, type SkillHistoryResponse, type SkillOpRecord } from "../api";
import { SkillRequestState } from "./SkillRequestState";
import { SkillRecovery } from "./SkillRecovery";

export function trashCandidates(items: SkillOpRecord[]): SkillOpRecord[] {
  return items.filter((item) => item.op === "uninstall" && item.status === "done"
    && typeof item.result?.trashed === "string" && !!item.result.trashed
    && typeof item.result.backup_id === "string" && /^[a-f0-9]{32}$/.test(item.result.backup_id));
}

/** Deletion history is evidence only; opening this dialog does not queue collector work. */
export function SkillTrash({ close, machineId = "" }: { close: () => void; machineId?: string }) {
  const [cursor, setCursor] = useState("");
  const [previous, setPrevious] = useState<string[]>([]);
  const [tick, setTick] = useState(0);
  const [selected, setSelected] = useState<SkillOpRecord | null>(null);
  const [samples, setSamples] = useState<SkillOpRecord[] | null>(null);
  const [previewError, setPreviewError] = useState(false);
  const preview = import.meta.env.DEV && samples !== null;
  const query = useApi<SkillHistoryResponse>(preview ? null : `${skillsApi.history(machineId, cursor)}&_r=${tick}`, 10_000);
  const items = trashCandidates(preview ? samples ?? [] : query.data?.items ?? []);
  return <Modal title={t("skills.trash.title")} close={close} className="skill-trash-modal">
    <div className="skill-trash-content">
    <div className="skill-trash-toolbar">
      <span className="panel-sub">{t("skills.trash.pageCount", { n: items.length })}</span>
      <div className="skills-card-actions">
        {import.meta.env.DEV && <button type="button" onClick={() => {
          setSelected(null); setPreviewError(false);
          if (preview) { setSamples(null); return; }
          void import("../../../dev/trash-preview").then((module) => setSamples(module.trashPreviewItems)).catch(() => setPreviewError(true));
        }}>{t(preview ? "skills.trash.liveView" : "skills.trash.preview")}</button>}
        <button type="button" disabled={preview} onClick={() => setTick((value) => value + 1)}>{t("common.refresh")}</button>
      </div>
    </div>
    {preview && <p className="notice" role="status">{t("skills.trash.previewNotice")}</p>}
    {previewError && <p role="status">{t("skills.trash.previewFail")}</p>}
    <p className="notice">{t("skills.trash.retention")}</p>
    <p className="panel-sub">{t("skills.trash.scope")}</p>
    {!preview && <SkillRequestState loading={query.loading} error={query.error} status={query.status} retry={() => setTick((value) => value + 1)} />}
    {(preview || (!query.loading && !query.error)) && <>
      {!items.length && <p className="skill-trash-empty">{t("skills.trash.empty")}</p>}
      <div className="skill-trash-list">{items.map((item) => <TrashCard key={item.id} item={item} preview={preview} onRestore={() => setSelected(item)} />)}</div>
    </>}
    {!preview && <div className="work-controls skill-trash-pagination">
      <button type="button" disabled={query.loading || !previous.length} onClick={() => { setCursor(previous[previous.length - 1] || ""); setPrevious(previous.slice(0, -1)); }}>{t("skills.historyPrevious")}</button>
      <button type="button" disabled={query.loading || query.error || !query.data?.next_cursor} onClick={() => { setPrevious([...previous, cursor]); setCursor(query.data?.next_cursor || ""); }}>{t("skills.historyNext")}</button>
    </div>}
    {!preview && selected && <SkillRecovery record={selected} close={() => { setSelected(null); setTick((value) => value + 1); }} />}
    </div>
  </Modal>;
}

export function TrashCard({ item, preview = false, onRestore }: { item: SkillOpRecord; preview?: boolean; onRestore: () => void }) {
  return <article className="skill-trash-card">
    <div className="skill-trash-info"><h3>{String(item.payload?.name ?? t("common.unknown"))}</h3>
      <p>{preview && typeof item.payload?.description === "string" ? item.payload.description : t("skills.trash.descriptionMissing")}</p>
      <p className="panel-sub">{fmtTime(item.created_at)} · {item.machine_id} · {String(item.payload?.source_id ?? "—")}</p>
      <details className="skill-trash-metadata"><summary>{t("skills.backupId")}</summary><code>{String(item.result?.backup_id)}</code></details>
    </div>
    <div className="skills-card-actions">
      <button type="button" disabled={preview || !item.recovery_status_request} onClick={() => { if (!preview) onRestore(); }}>{t("skills.trash.restore")}</button>
      <button type="button" className="skill-danger" disabled title={t("skills.trash.deleteUnavailable")}>{t("skills.trash.delete")}</button>
      <p className="panel-sub">{t(preview ? "skills.trash.previewActions" : "skills.trash.deleteUnavailable")}</p>
    </div>
  </article>;
}
