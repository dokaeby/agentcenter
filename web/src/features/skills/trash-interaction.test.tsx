import { isValidElement, type ReactElement, type ReactNode } from "react";
import { beforeEach, expect, it, vi } from "vitest";
import { apiPost } from "../../api/client";
import { waitSkillOp } from "./api";
import { SkillTrash, TrashCard } from "./components/SkillTrash";
import { SkillRecovery } from "./components/SkillRecovery";
import type { TrashItem } from "./trash";
const driver = vi.hoisted(() => ({ cursor: 0, slots: [] as unknown[] }));
// Same node-only hook-driver approach as delete-navigation.test.tsx; native focus is a browser review.
vi.mock("react", async (original) => ({ ...await original<typeof import("react")>(),
  useState: <T,>(initial: T) => {
    const i = driver.cursor++; if (!(i in driver.slots)) driver.slots[i] = initial;
    return [driver.slots[i], (next: T) => { driver.slots[i] = next; }];
  },
  useRef: <T,>(initial: T) => { const i = driver.cursor++; if (!(i in driver.slots)) driver.slots[i] = { current: initial }; return driver.slots[i]; },
  useEffect: () => {},
}));
vi.mock("../../api/hooks", () => ({ useApi: () => ({ loading: false, error: false,
  data: { sources: [{ id: "claude", machine_id: "pc1", reachable: true }] } }) }));
vi.mock("../../api/client", async (original) => ({ ...await original<typeof import("../../api/client")>(), apiPost: vi.fn() }));
vi.mock("./api", async (original) => ({ ...await original<typeof import("./api")>(), waitSkillOp: vi.fn() }));
type Node = ReactElement<Record<string, unknown> & { children?: ReactNode }>;
function find(node: ReactNode, predicate: (node: Node) => boolean): Node | undefined {
  if (Array.isArray(node)) { for (const child of node) { const result = find(child, predicate); if (result) return result; } return; }
  if (!isValidElement<Record<string, unknown> & { children?: ReactNode }>(node)) return;
  return predicate(node) ? node : find(node.props.children, predicate);
}
function render() { driver.cursor = 0; return SkillTrash({ close: () => {} }); }
function button(label: string) { return find(render(), (n) => n.type === "button" && n.props.children === label)!; }
function click(node: Node) { return (node.props.onClick as () => Promise<void> | void)(); }
const item: TrashItem = { trash_id: "a".repeat(32), backup_id: "a".repeat(32), name: "demo", source_id: "claude", state: "ready",
  restore_available: true, restore_requires_confirmation: true, restore_enabled: false, purge_available: true, purge_requires_confirmation: true };
const snapshot = { source_id: "claude", observed_at: "2026-12-10T03:00:00Z", items: [item], retention_days: 30, service_catalog_eligible: false };
beforeEach(() => { vi.clearAllMocks(); driver.cursor = 0; driver.slots = []; });
async function loadedCard() {
  const select = find(render(), (n) => n.type === "select")!;
  (select.props.onChange as (event: { target: { value: string } }) => void)({ target: { value: JSON.stringify(["pc1", "claude"]) } });
  vi.mocked(apiPost).mockResolvedValueOnce({ op: { id: "list-1", status: "done", completed: true, result: snapshot } });
  click(button("불러오기 / 새로고침")); await Promise.resolve(); await Promise.resolve();
  return find(render(), (n) => n.type === TrashCard)!;
}
it("queues exactly one list only on explicit load and never on rerender", async () => {
  render(); expect(apiPost).not.toHaveBeenCalled();
  await loadedCard(); render(); render();
  expect(apiPost).toHaveBeenCalledTimes(1);
  expect(apiPost).toHaveBeenCalledWith("/api/v1/skills/ops", { op: "list_trash", machine_id: "pc1", payload: { source_id: "claude" } });
});
it("opens recovery by exact backup identity without queuing recovery or restore", async () => {
  const card = await loadedCard(); (card.props.onRestore as () => void)();
  const recovery = find(render(), (n) => n.type === SkillRecovery)!;
  expect(recovery.props.backupTarget).toEqual({ machineId: "pc1", sourceId: "claude", backupId: item.backup_id, name: "demo" });
  expect(recovery.props.record).toBeUndefined(); expect(apiPost).toHaveBeenCalledTimes(1);
});
it("requires purge confirmation and sends the exact snapshot identity once, without an automatic reload", async () => {
  const card = await loadedCard(); (card.props.onPurge as () => void)(); render();
  expect(apiPost).toHaveBeenCalledTimes(1);
  click(button("취소")); expect(apiPost).toHaveBeenCalledTimes(1);
  (card.props.onPurge as () => void)();
  vi.mocked(apiPost).mockResolvedValueOnce({ op: { id: "purge-1", status: "failed", result: { manual_review_required: true } } });
  click(button("영구삭제")); await Promise.resolve(); await Promise.resolve(); render();
  expect(apiPost).toHaveBeenCalledTimes(2);
  expect(apiPost).toHaveBeenLastCalledWith("/api/v1/skills/ops", { op: "purge_trash", machine_id: "pc1", payload: {
    source_id: "claude", backup_id: item.backup_id, name: "demo", confirmed: true,
  } });
  expect(find(render(), (n) => n.props.role === "status" && typeof n.props.children === "string" && n.props.children.includes("결과 불명"))).toBeDefined();
  expect(find(render(), (n) => n.type === TrashCard)).toBeUndefined();
});
it("keeps queued listing pending instead of showing an empty snapshot or posting again", async () => {
  const select = find(render(), (n) => n.type === "select")!;
  (select.props.onChange as (event: { target: { value: string } }) => void)({ target: { value: JSON.stringify(["pc1", "claude"]) } });
  vi.mocked(apiPost).mockResolvedValueOnce({ op: { id: "queued-1", status: "queued" } });
  vi.mocked(waitSkillOp).mockImplementationOnce(() => new Promise(() => {}));
  click(button("불러오기 / 새로고침")); await Promise.resolve(); await Promise.resolve();
  expect(button("불러오기 / 새로고침").props.disabled).toBe(true);
  expect(find(render(), (n) => n.props.className === "skill-trash-empty")).toBeUndefined(); expect(apiPost).toHaveBeenCalledTimes(1);
});
