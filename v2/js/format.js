/** 표시 형식 — 상태 라벨, 이스케이프, 시각/숫자 포맷. DOM 접근 없음. */
export const STATUS_KO = {
  unknown: "미확인", idle: "대기", queued: "큐", running: "실행 중",
  waiting_input: "입력 대기", waiting_approval: "승인 대기",
  completed: "완료", failed: "실패", cancelled: "취소",
  online: "온라인", offline: "오프라인", stale: "지연", unregistered: "미등록",
  fresh: "정상", none: "미보고",
};

export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

export function label(status) { return STATUS_KO[status] ?? status ?? "–"; }

export function pill(status) {
  const tone = esc(status || "unknown");
  return `<span class="pill ${tone}">${esc(label(status))}</span>`;
}

export function time(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "–" : d.toLocaleString();
}

export function num(value) { return value == null ? "–" : Number(value).toLocaleString(); }
