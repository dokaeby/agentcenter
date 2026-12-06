import { createContext, useContext, useMemo, type ReactNode } from "react";
import { useApi } from "../../api/hooks";
import type { Page } from "../../api/metrics";
import { dash } from "../../components/common";
import { infraApi, type Machine } from "./api";

interface MachineDirectory {
  byId: Map<string, Machine>;
  items: Machine[];
}

const Ctx = createContext<MachineDirectory>({ byId: new Map(), items: [] });

/** /api/v1/machines를 한 번 폴링해 machine_id → Machine 해석을 앱 전체에 제공. */
export function MachineDirectoryProvider({ children }: { children: ReactNode }) {
  const res = useApi<Page<Machine>>(infraApi.machines({ refresh: 0, limit: 200 }), 60000);
  const value = useMemo<MachineDirectory>(() => {
    const items = res.data?.items ?? [];
    return { byId: new Map(items.map((m) => [m.id, m])), items };
  }, [res.data]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useMachineDirectory(): MachineDirectory {
  return useContext(Ctx);
}

export function useMachine(id: string | null | undefined): Machine | undefined {
  return useContext(Ctx).byId.get(id ?? "");
}

export function osKey(os: string): string {
  const v = os.toLowerCase();
  if (v.includes("mac")) return "macos";
  if (v.includes("win")) return "windows";
  if (v.includes("linux")) return "linux";
  return "";
}

export function osLabel(os: string): string {
  switch (osKey(os)) {
    case "macos": return "macOS";
    case "windows": return "Windows";
    case "linux": return "Linux";
    default: return os || "–";
  }
}

/** machine_id → 머신명 + OS 배지. 미해석 시 id 그대로 폴백. */
export function MachineTag({ id }: { id?: string | null }) {
  const machine = useMachine(id);
  if (!id) return <>{dash(id)}</>;
  if (!machine) return <>{dash(id)}</>;
  return (
    <span className="machine-tag" title={`${machine.name} · ${osLabel(machine.os)}`}>
      {machine.name}
      {machine.os ? <i className={`os-badge ${osKey(machine.os)}`}>{osLabel(machine.os)}</i> : null}
    </span>
  );
}

/** FieldTable 등 문자열 셀용 — '이름 · OS' 텍스트. */
export function MachineField({ id }: { id?: string | null }) {
  const machine = useMachine(id);
  if (!id) return <>{dash(id)}</>;
  if (!machine) return <>{dash(id)}</>;
  return <>{machine.os ? `${machine.name} · ${osLabel(machine.os)}` : machine.name}</>;
}
