import { useEffect, useRef, useState } from "react";
import { useApi } from "../../../api/hooks";
import { Modal, fmtTime } from "../../../components/common";
import { t } from "../../../i18n";
import { createSkillOp, waitSkillOp, skillOpSettled, skillsApi, type SkillsResponse, type SkillOpRecord } from "../api";
import { canPurgeTrash, canRestoreTrash, validTrashIdentity, validTrashItem, purgeOutcome, type TrashItem, type TrashSnapshot } from "../trash";
import { blockLabel, skillUiError } from "../publication";
import { SkillRequestState } from "./SkillRequestState";
import { SkillOperationStatus } from "./SkillOperationStatus";
import { SkillRecovery } from "./SkillRecovery";

/** Listing is an explicit collector command, never an effect or a refresh after mutation. */
export function SkillTrash({ close, machineId = "" }: { close: () => void; machineId?: string }) {
  const inventory = useApi<SkillsResponse>(skillsApi.list({ machineId }), 10_000);
  const sources = (inventory.data?.sources ?? []).filter((s) => !!s.machine_id && (!machineId || s.machine_id === machineId));
  const [sourceKey, setSourceKey] = useState("");
  const source = sources.find((s) => JSON.stringify([s.machine_id, s.id]) === sourceKey);
  const available = !!source && source.reachable === true && !inventory.loading && !inventory.error;
  const [snapshot, setSnapshot] = useState<TrashSnapshot>();
  const [operation, setOperation] = useState<SkillOpRecord>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [selected, setSelected] = useState<TrashItem>();
  const [purging, setPurging] = useState<TrashItem>();
  const [samples, setSamples] = useState<TrashItem[] | null>(null);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const preview = import.meta.env.DEV && samples !== null;
  const items = preview ? samples ?? [] : snapshot?.items ?? [];
  const run = async (item?: TrashItem) => {
    if (!available || !source?.machine_id || preview || controller.current) return;
    if (item && (!snapshot || !snapshot.items.includes(item) || !validTrashIdentity(item, source.id) || !canPurgeTrash(item))) return;
    const ctrl = new AbortController(); controller.current = ctrl;
    setBusy(true); setMessage(""); setPurging(undefined); setSnapshot(undefined); setOperation(undefined);
    let queued: SkillOpRecord | undefined;
    try {
      queued = await createSkillOp(item ? "purge_trash" : "list_trash", {
        machine_id: source.machine_id, source_id: source.id,
        ...(item ? { backup_id: item.backup_id, name: item.name, confirmed: true } : {}),
      });
      if (ctrl.signal.aborted) return;
      setOperation(queued);
      if (queued.id == null) throw new Error("Missing operation ID");
      const done = skillOpSettled(queued) ? queued : await waitSkillOp(queued.id, ctrl.signal, setOperation);
      if (ctrl.signal.aborted) return;
      setOperation(done);
      if (item) {
        const outcome = purgeOutcome(done);
        const identityMatches = done.result?.backup_id === item.backup_id && done.result?.purged === item.name;
        setMessage(t(`skills.trash.outcome.${["purged", "already"].includes(outcome) && !identityMatches ? "unknown" : outcome}`)); return;
      }
      const result = done.result;
      if (done.status !== "done" || done.completed !== true) { setMessage(t("skills.trash.outcome.failed")); return; }
      if (!result || result.source_id !== source.id || result.retention_days !== 30 || result.service_catalog_eligible !== false
        || typeof result.observed_at !== "string" || !Array.isArray(result.items)
        || result.items.length > 200 || result.items.some((entry) => !entry || typeof entry !== "object" || !validTrashItem(entry as TrashItem, source.id))) {
        setMessage(t("skills.trash.invalidSnapshot")); return;
      }
      setSnapshot(result as unknown as TrashSnapshot);
    } catch (error) {
      if (!ctrl.signal.aborted) {
        const rejected = !queued && error instanceof Error && "status" in error && typeof error.status === "number" && error.status >= 400 && error.status < 500;
        setMessage(rejected ? skillUiError(error) : `${skillUiError(error)} ${t("skills.trash.outcome.unknown")}`);
        setOperation(rejected ? undefined : { ...queued, status: "unknown" });
      }
    } finally { controller.current = null; if (!ctrl.signal.aborted) setBusy(false); }
  };
  return <Modal title={t("skills.trash.title")} close={close} className="skill-trash-modal">
    <div className="skill-trash-content">
      <div className="skill-trash-toolbar">
        <label className="skill-trash-source">{t("skills.trash.source")}
          <select value={sourceKey} disabled={busy || preview} onChange={(event) => {
            setSourceKey(event.target.value); setSnapshot(undefined); setOperation(undefined); setMessage(""); setSelected(undefined); setPurging(undefined);
          }}><option value="">{t("skills.trash.selectSource")}</option>
            {sources.map((s) => <option key={JSON.stringify([s.machine_id, s.id])} value={JSON.stringify([s.machine_id, s.id])}>{s.machine_name || s.machine_id} · {s.id}</option>)}
          </select>
        </label>
        <div className="skills-card-actions">
          {import.meta.env.DEV && <button type="button" disabled={busy} onClick={() => {
            setSelected(undefined); setPurging(undefined); setSnapshot(undefined); setOperation(undefined); setMessage("");
            if (preview) { setSamples(null); return; }
            void import("../../../dev/trash-preview").then((module) => setSamples(module.trashPreviewItems)).catch(() => setMessage(t("skills.trash.previewFail")));
          }}>{t(preview ? "skills.trash.liveView" : "skills.trash.preview")}</button>}
          <button type="button" disabled={!available || busy || preview} onClick={() => void run()}>{t("skills.trash.load")}</button>
        </div>
      </div>
      <SkillRequestState loading={inventory.loading} error={inventory.error} status={inventory.status} />
      {!preview && !inventory.loading && !inventory.error && !available && <p className="panel-sub">{t(source ? "skills.sourceUnavailable" : "skills.trash.selectSource")}</p>}
      {preview && <p className="notice">{t("skills.trash.previewNotice")}</p>}
      <p className="notice">{t("skills.trash.retention")}</p>
      <p className="panel-sub">{t("skills.trash.scope")}</p>
      {operation && <SkillOperationStatus operation={operation} />}
      {message && <p className="notice" role="status">{message}</p>}
      {snapshot && <p className="panel-sub">{t("skills.trash.observed", { time: fmtTime(snapshot.observed_at), n: snapshot.items.length })}
        {snapshot.truncated && ` · ${t("skills.trash.truncated")}`}
        {!!snapshot.unreadable_records && ` · ${t("skills.trash.unreadable", { n: snapshot.unreadable_records })}`}</p>}
      {(preview || (available && snapshot)) && <>
        {!items.length && <p className="skill-trash-empty">{t("skills.trash.empty")}</p>}
        <div className="skill-trash-list">{items.map((item) => <TrashCard key={item.backup_id} item={item} preview={preview} disabled={busy}
          onRestore={() => setSelected(item)} onPurge={() => setPurging(item)} />)}</div>
      </>}
      {!preview && selected && source?.machine_id && available && <SkillRecovery
        backupTarget={{ machineId: source.machine_id, sourceId: source.id, backupId: selected.backup_id, name: selected.name }}
        close={() => { setSelected(undefined); setSnapshot(undefined); setMessage(t("skills.trash.reload")); }} />}
      {!preview && purging && <Modal title={t("skills.trash.confirmTitle")} close={() => setPurging(undefined)}>
        <div className="panel-body skill-form"><p className="notice">{t("skills.trash.confirmBody")}</p>
          <p>{purging.name} · {source?.machine_name || source?.machine_id} · {purging.source_id}</p><code>{purging.backup_id}</code>
          <div className="work-controls"><button type="button" onClick={() => setPurging(undefined)}>{t("common.cancel")}</button>
            <button type="button" className="skill-danger" disabled={busy || !available} onClick={() => void run(purging)}>{t("skills.trash.delete")}</button></div>
        </div>
      </Modal>}
    </div>
  </Modal>;
}

export function TrashCard({ item, preview = false, disabled = false, onRestore, onPurge }: {
  item: TrashItem; preview?: boolean; disabled?: boolean; onRestore: () => void; onPurge: () => void;
}) {
  const locked = preview || disabled || !validTrashIdentity(item, item.source_id);
  return <article className="skill-trash-card">
    <div className="skill-trash-info"><h3>{item.name}</h3>
      <p>{item.description_state === "available" && item.description ? item.description : t("skills.trash.descriptionMissing")}</p>
      <p className="panel-sub">{t(`skills.trash.state.${item.state}`)} · {item.source_id}</p>
      <p className="panel-sub">{t("skills.trash.deletedAt")}: {item.deleted_at_state === "recorded" && item.deleted_at ? fmtTime(item.deleted_at) : t("skills.trash.legacy")}</p>
      <p className="panel-sub">{t("skills.trash.expiresAt")}: {item.expires_at ? fmtTime(item.expires_at) : "—"}{item.expired && ` · ${t("skills.trash.expired")}`}</p>
      {!!item.restore_block_reasons?.length && <p className="panel-sub">{t("skills.trash.restore")}: {item.restore_block_reasons.map((reason) => reason === "target_exists" ? t("skills.trash.targetExists") : reason === "purge_in_progress" ? t("skills.trash.purgeInProgress") : blockLabel(reason)).join(" · ")}</p>}
      {!!item.purge_block_reasons?.length && <p className="panel-sub">{t("skills.trash.delete")}: {item.purge_block_reasons.map((reason) => reason === "operation_incomplete" ? t("skills.trash.incomplete") : blockLabel(reason)).join(" · ")}</p>}
      <details className="skill-trash-metadata"><summary>{t("skills.backupId")}</summary><code>{item.backup_id}</code></details>
    </div>
    <div className="skills-card-actions">
      <button type="button" disabled={locked || !canRestoreTrash(item)} onClick={() => { if (!locked && canRestoreTrash(item)) onRestore(); }}>{t("skills.trash.restore")}</button>
      <button type="button" className="skill-danger" disabled={locked || !canPurgeTrash(item)} onClick={() => { if (!locked && canPurgeTrash(item)) onPurge(); }}>{t("skills.trash.delete")}</button>
      {preview && <p className="panel-sub">{t("skills.trash.previewActions")}</p>}
    </div>
  </article>;
}
