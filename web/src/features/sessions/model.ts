import { runPillClass } from "../../components/common";
import { labelMap } from "../../i18n";
import type { SessionView } from "./api";

/** SessionsPage 순수 로직 — 상태 라벨/톤 매핑과 표시명 결정. */

export const SESSION_STATUS_LABELS: Record<string, string> = labelMap(
  ["active", "ended"] as const,
  "sessions.status",
);

/** 세션 상태 → pill 톤. 'ended'는 run 상태에 없는 세션 전용 값이라
 *  runPillClass에 위임하되 여기서만 end로 매핑한다. */
export function sessionPillClass(status: string): string {
  return status === "ended" ? "end" : runPillClass(status);
}

export function sessionLabel(session: SessionView): string {
  return session.external_session_id || session.id;
}

export function agentLabel(session: SessionView): string {
  return session.display_name || session.client_name || "–";
}

/** 선택 시점의 스냅샷은 오래될 수 있다 — 최신 목록의 행으로 갱신하되
 *  목록에서 사라진 경우(다른 페이지/필터)는 마지막 스냅샷을 유지한다. */
export function currentSession(
  items: SessionView[],
  selected: SessionView | null,
): SessionView | null {
  return items.find((s) => s.id === selected?.id) ?? selected;
}
