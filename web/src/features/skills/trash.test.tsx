import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, expect, it, vi } from "vitest";
import { apiPost } from "../../api/client";
import { useApi } from "../../api/hooks";
import { SkillTrash, TrashCard } from "./components/SkillTrash";
import { SkillRecovery } from "./components/SkillRecovery";
import { canPurgeTrash, validTrashIdentity, purgeOutcome, type TrashItem } from "./trash";
vi.mock("../../api/hooks", () => ({ useApi: vi.fn() }));
vi.mock("../../api/client", async (original) => ({ ...await original<typeof import("../../api/client")>(), apiPost: vi.fn() }));
const item: TrashItem = { trash_id: "a".repeat(32), backup_id: "a".repeat(32), source_id: "claude", name: "demo", state: "ready",
  restore_available: true, restore_requires_confirmation: true, restore_enabled: false, purge_available: true, purge_requires_confirmation: true };
beforeEach(() => { vi.clearAllMocks(); vi.mocked(useApi).mockReturnValue({ loading: false, error: false, data: { sources: [{ id: "claude", machine_id: "pc1", reachable: true }] } }); });
it("opens with source selection, not historical deletion candidates or implicit collector POST", () => {
  const html = renderToStaticMarkup(<SkillTrash close={() => {}} />);
  expect(html).toContain("pc1"); expect(html).toContain("30일"); expect(html).toContain("기본 꺼짐");
  expect(html).not.toContain("휴지통이 비어 있습니다"); expect(apiPost).not.toHaveBeenCalled();
});
it("opens backup-only recovery without a fabricated operation ID or an implicit POST", () => {
  const html = renderToStaticMarkup(<SkillRecovery backupTarget={{ machineId: "pc1", sourceId: "claude", backupId: item.backup_id, name: "demo" }} close={() => {}} />);
  expect(html).toContain(item.backup_id); expect(html).toContain("demo"); expect(apiPost).not.toHaveBeenCalled();
});
it("does not expose retained results on authorization errors", () => {
  vi.mocked(useApi).mockReturnValue({ loading: false, error: true, status: 403, data: { items: [item] } });
  expect(renderToStaticMarkup(<SkillTrash close={() => {}} />)).not.toContain("demo"); expect(apiPost).not.toHaveBeenCalled();
});
it("locks both preview actions even with available real-shaped capabilities", () => {
  const restore = vi.fn(), purge = vi.fn();
  const html = renderToStaticMarkup(<TrashCard item={item} preview onRestore={restore} onPurge={purge} />);
  expect(html).toMatch(/<button[^>]*disabled=""[^>]*>복구<\/button>/);
  expect(html).toMatch(/<button[^>]*disabled=""[^>]*>영구삭제<\/button>/);
  expect(html).toContain("미리보기 · 실제 조작 잠금");
  expect(restore).not.toHaveBeenCalled(); expect(purge).not.toHaveBeenCalled(); expect(apiPost).not.toHaveBeenCalled();
});
it("shows missing legacy dates and expiry without inventing dates; respects independent block reasons", () => {
  const html = renderToStaticMarkup(<TrashCard item={{ ...item, deleted_at_state: "unavailable_legacy", expired: true,
    restore_available: false, restore_block_reasons: ["target_exists"], purge_available: false, purge_block_reasons: ["operation_incomplete"] }} onRestore={() => {}} onPurge={() => {}} />);
  expect(html).toContain("미제공 · 이전 기록"); expect(html).toContain("보관 기간 지남"); expect(html).toContain("이미 복구되었거나");
  expect(html).toContain("기존 삭제 미완료"); expect(html.match(/disabled=""/g)).toHaveLength(2); expect(apiPost).not.toHaveBeenCalled();
});
it("keeps exact backup/source identity and requires affirmative purge capability and confirmation contract", () => {
  expect(validTrashIdentity(item, "claude")).toBe(true);
  expect(validTrashIdentity({ ...item, trash_id: "b".repeat(32) }, "claude")).toBe(false);
  expect(validTrashIdentity(item, "another-source")).toBe(false);
  expect(canPurgeTrash({ ...item, purge_requires_confirmation: undefined })).toBe(false);
  expect(canPurgeTrash({ ...item, purge_block_reasons: ["operation_incomplete"] })).toBe(false);
});
it("distinguishes completed, already-purged and uncertain receipts", () => {
  expect(purgeOutcome({ status: "done", completed: true, result: { purged: "demo" } })).toBe("purged");
  expect(purgeOutcome({ status: "done", completed: true, result: { already_purged: true } })).toBe("already");
  expect(purgeOutcome({ status: "failed", result: { execution_receipt: { state: "outcome_unknown" } } })).toBe("unknown");
  expect(purgeOutcome({ status: "failed", result: { manual_review_required: true } })).toBe("unknown");
  expect(purgeOutcome({ status: "queued" })).toBe("failed");
});
