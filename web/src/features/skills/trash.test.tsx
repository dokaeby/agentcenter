import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, expect, it, vi } from "vitest";
import { apiPost } from "../../api/client";
import { useApi } from "../../api/hooks";
import { SkillTrash, TrashCard, trashCandidates } from "./components/SkillTrash";
import type { SkillOpRecord } from "./api";
vi.mock("../../api/hooks", () => ({ useApi: vi.fn() }));
vi.mock("../../api/client", async (original) => ({ ...await original<typeof import("../../api/client")>(), apiPost: vi.fn() }));
const deleted: SkillOpRecord = { id: "deleted", op: "uninstall", status: "done", machine_id: "pc1", payload: { name: "demo", source_id: "claude" },
  result: { trashed: "demo-trash-entry", backup_id: "a".repeat(32) },
  recovery_status_request: { op: "recovery_status", machine_id: "pc1", payload: { source_id: "claude", operation_id: "deleted" } } };
beforeEach(() => { vi.clearAllMocks(); vi.mocked(useApi).mockReturnValue({ loading: false, error: false, data: { items: [deleted] } }); });
it("requires actual completed deletion and trash evidence, not arbitrary backups", () => {
  expect(trashCandidates([deleted, { ...deleted, op: "backup" }, { ...deleted, status: "queued" }, { ...deleted, result: { backup_id: "a".repeat(32) } }])).toEqual([deleted]);
});
it("shows historical candidates with explicit recovery entry and disabled permanent deletion without POST", () => {
  const html = renderToStaticMarkup(<SkillTrash close={() => {}} />);
  expect(html).toContain("demo"); expect(html).toContain("최대");
  expect(html).toContain("30일");
  expect(html).toMatch(/<button[^>]*disabled=""[^>]*>영구삭제<\/button>/);
  expect(html).toContain("전체 휴지통 실시간 목록이 아니며");
  expect(apiPost).not.toHaveBeenCalled();
});
it("does not expose retained candidates on auth errors", () => {
  vi.mocked(useApi).mockReturnValue({ loading: false, error: true, status: 403, data: { items: [deleted] } });
  expect(renderToStaticMarkup(<SkillTrash close={() => {}} />)).not.toContain("demo");
  expect(apiPost).not.toHaveBeenCalled();
});
it("locks both actions even for a preview card with a valid real-shaped recovery template", () => {
  const restore = vi.fn();
  const html = renderToStaticMarkup(<TrashCard item={deleted} preview onRestore={restore} />);
  expect(html).toMatch(/<button[^>]*disabled=""[^>]*>복구<\/button>/);
  expect(html).toMatch(/<button[^>]*disabled=""[^>]*>영구삭제<\/button>/);
  expect(html).toContain("미리보기 · 실제 조작 잠금");
  expect(restore).not.toHaveBeenCalled();
  expect(apiPost).not.toHaveBeenCalled();
});
