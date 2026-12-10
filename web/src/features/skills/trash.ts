import type { SkillOpRecord } from "./api";

export interface TrashItem {
  trash_id: string; backup_id: string; source_id: string; name: string;
  description?: string | null; description_state?: string;
  deleted_at?: string | null; deleted_at_state?: string; expires_at?: string | null; expired?: boolean;
  state: string; file_count?: number; original_enabled?: boolean;
  restore_available?: boolean; restore_requires_confirmation?: boolean; restore_enabled?: boolean; restore_block_reasons?: string[];
  purge_available?: boolean; purge_requires_confirmation?: boolean; purge_block_reasons?: string[];
}
export interface TrashSnapshot {
  items: TrashItem[]; source_id: string; observed_at: string; retention_days: number;
  truncated?: boolean; unreadable_records?: number; service_catalog_eligible: false;
}
export const validTrashIdentity = (item: TrashItem, source: string) =>
  typeof item.backup_id === "string" && /^[a-f0-9]{32}$/.test(item.backup_id) && item.trash_id === item.backup_id && item.source_id === source
  && typeof item.name === "string" && /^[A-Za-z0-9._-]+$/.test(item.name) && !item.name.startsWith(".");
export const validTrashItem = (item: TrashItem, source: string) => validTrashIdentity(item, source)
  && ["ready", "integrity_unverified", "content_missing", "purge_incomplete", "incomplete"].includes(item.state)
  && [item.description, item.deleted_at, item.expires_at].every((value) => value == null || typeof value === "string")
  && [item.restore_block_reasons, item.purge_block_reasons].every((value) => value == null || (Array.isArray(value) && value.every((reason) => typeof reason === "string")));
export const canPurgeTrash = (item: TrashItem) => item.purge_available === true
  && item.purge_requires_confirmation === true && !(item.purge_block_reasons?.length);
export const canRestoreTrash = (item: TrashItem) => item.restore_available === true
  && item.restore_requires_confirmation === true && item.restore_enabled === false && !(item.restore_block_reasons?.length);
export function purgeOutcome(op: SkillOpRecord): "purged" | "already" | "unknown" | "failed" {
  const receipt = op.result?.execution_receipt;
  if (op.result?.manual_review_required === true || (receipt && typeof receipt === "object" && "state" in receipt && receipt.state === "outcome_unknown")) return "unknown";
  if (op.status !== "done" || !op.completed) return "failed";
  if (op.result?.already_purged === true) return "already";
  return typeof op.result?.purged === "string" ? "purged" : "unknown";
}
