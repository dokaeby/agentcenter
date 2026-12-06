/** v2 대시보드 공용 상수 — 폴링 주기와 활성 상태 집합. */
export const POLL_MS = 15000;
export const ACTIVE = new Set(["running", "waiting_input", "waiting_approval"]);
