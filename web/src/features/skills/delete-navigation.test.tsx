import { isValidElement, type ComponentProps, type ReactElement, type ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiPost } from "../../api/client";
import type { ApiState } from "../../api/hooks";
import type { SkillsResponse } from "./api";
import SkillManager from "./SkillManager";
import { SkillDetail } from "./components/SkillDetail";
import { deleteConfirmationHref } from "./installConflict";

// Node-only hook driver: preserve state across renders and commit effects in declaration order.
// Unlike static markup tests, this exercises Manager's loading -> loaded selection effects.
// Native dialog opening/focus remains a Freebuff browser check; no DOM dependency is added.
const driver = vi.hoisted(() => ({
  cursor: 0,
  slots: [] as unknown[],
  effects: [] as (() => unknown)[],
  dirty: false,
  inventory: { data: null, loading: true, error: false } as ApiState<SkillsResponse>,
}));

vi.mock("react", async (original) => ({
  ...await original<typeof import("react")>(),
  useState: <T,>(initial: T | (() => T)) => {
    const index = driver.cursor++;
    if (!(index in driver.slots)) driver.slots[index] = typeof initial === "function" ? (initial as () => T)() : initial;
    return [driver.slots[index] as T, (next: T | ((value: T) => T)) => {
      const value = typeof next === "function" ? (next as (value: T) => T)(driver.slots[index] as T) : next;
      if (!Object.is(value, driver.slots[index])) { driver.slots[index] = value; driver.dirty = true; }
    }] as const;
  },
  useRef: <T,>(initial: T) => {
    const index = driver.cursor++;
    if (!(index in driver.slots)) driver.slots[index] = { current: initial };
    return driver.slots[index] as { current: T };
  },
  useMemo: <T,>(factory: () => T) => factory(),
  useEffect: (effect: () => unknown, dependencies?: readonly unknown[]) => {
    const index = driver.cursor++;
    const previous = driver.slots[index] as readonly unknown[] | undefined;
    if (!dependencies || !previous || dependencies.length !== previous.length || dependencies.some((value, i) => !Object.is(value, previous[i]))) {
      driver.effects.push(effect);
      driver.slots[index] = dependencies;
    }
  },
}));
vi.mock("../../api/hooks", () => ({ useApi: vi.fn(() => driver.inventory) }));
vi.mock("../../api/client", async (original) => ({
  ...await original<typeof import("../../api/client")>(), apiPost: vi.fn(),
}));
vi.mock("../../components/common", async (original) => ({
  ...await original<typeof import("../../components/common")>(), useDialogFocus: () => ({ current: null }),
}));

function settleManager() {
  for (let render = 0; render < 20; render++) {
    driver.cursor = 0; driver.effects = []; driver.dirty = false;
    const tree = SkillManager();
    driver.effects.forEach((effect) => effect());
    if (!driver.dirty) return tree;
  }
  throw new Error("Manager did not settle");
}

function findDetail(node: ReactNode): ReactElement<ComponentProps<typeof SkillDetail>> | null {
  if (Array.isArray(node)) {
    for (const child of node) { const detail = findDetail(child); if (detail) return detail; }
    return null;
  }
  if (!isValidElement<{ children?: ReactNode }>(node)) return null;
  if (node.type === SkillDetail) return node as ReactElement<ComponentProps<typeof SkillDetail>>;
  return findDetail(node.props.children);
}

beforeEach(() => {
  driver.cursor = 0; driver.slots = []; driver.effects = []; driver.dirty = false;
  driver.inventory = { data: null, loading: true, error: false };
  vi.clearAllMocks();
  const location = { hash: deleteConfirmationHref({ machineId: "pc-1", sourceId: "claude", name: "demo" }) };
  vi.stubGlobal("window", {
    location, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    history: { state: null, replaceState: vi.fn((_state: unknown, _unused: string, hash: string) => { location.hash = hash; }) },
  });
  vi.stubGlobal("fetch", vi.fn(() => { throw new Error("Unexpected network request"); }));
});
afterEach(() => vi.unstubAllGlobals());

it("keeps deletion confirmation open after delayed inventory settles without posting an operation", () => {
  expect(findDetail(settleManager())).toBeNull();
  expect(apiPost).not.toHaveBeenCalled();
  const item = { machine_id: "pc-1", source_id: "claude", name: "demo", enabled: false };
  driver.inventory = { data: { items: [item], sources: [{ id: "claude", machine_id: "pc-1", reachable: true }] }, loading: false, error: false };
  const detail = findDetail(settleManager());
  expect(detail).not.toBeNull();
  expect(detail?.props.item).toBe(item);
  expect(detail?.props.initialConfirmDelete).toBe(true);
  // A further render must retain the selection; opening confirmation is not uninstall/retry/restore.
  expect(findDetail(settleManager())?.props.initialConfirmDelete).toBe(true);
  expect(window.location.hash).toBe("#skills");
  expect(apiPost).not.toHaveBeenCalled();
  expect(fetch).not.toHaveBeenCalled();
});
