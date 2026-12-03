import type { EventView } from "../../api/types";
import { dash, fmtTime } from "../../components/common";

/** RunsPage 순수 로직 — React/fetch 없이 단위 테스트 가능한 포맷·추출 헬퍼. */

export function fmtCost(cost: string | null | undefined, currency: string | null | undefined): string {
  if (cost == null || cost === "") return "–";
  const cur = currency || "";
  return cur ? `${cur} ${cost}` : cost;
}

export function payloadSummary(payload: Record<string, unknown>): string {
  try {
    const text = JSON.stringify(payload);
    return text.length > 140 ? `${text.slice(0, 140)}…` : text;
  } catch {
    return "–";
  }
}

/** session/agent 원시 행에서 문자열/숫자 필드만 안전하게 꺼낸다. */
export function pickRaw(row: Record<string, unknown> | null, key: string): string | null {
  const value = row?.[key];
  if (typeof value === "string") return value === "" ? null : value;
  if (typeof value === "number") return String(value);
  return null;
}

export function pick(row: Record<string, unknown> | null, key: string): string {
  return dash(pickRaw(row, key));
}

export function pickTime(row: Record<string, unknown> | null, key: string): string {
  return fmtTime(pickRaw(row, key));
}

/** 이벤트 이력을 receive_cursor 오름차순(시간순)으로 정렬한 새 배열을 반환한다. */
export function sortHistory(events: EventView[]): EventView[] {
  return [...events].sort((a, b) => a.receive_cursor - b.receive_cursor);
}
