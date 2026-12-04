import type { ReactNode } from "react";
import type { RunView } from "../api/types";
import { localeTag } from "../i18n";

/** 페이지 컴포넌트들이 공유하는 포맷터·라벨·소형 컴포넌트.
 *  페이지별로 의미가 다른 것(예: AuditPage의 decision pillClass,
 *  SessionsPage의 'ended' 세션 상태)은 각 페이지에 로컬로 남긴다. */

export function dash(value: string | number | null | undefined): string {
  return value == null || value === "" ? "–" : String(value);
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? "–"
    : // 명시 필드 + timeZoneName — UTC 저장값을 보는 사람의 로컬
      // 타임존+지역 약칭(KST 등)으로 표시한다.
      date.toLocaleString(localeTag(), {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
        timeZoneName: "short",
      });
}

/** 시각만 — 이벤트 스트림 등 좁은 공간용. 로컬 타임존+지역 약칭 포함. */
export function fmtClock(iso: string | null | undefined): string {
  if (!iso) return "–";
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? "–"
    : date.toLocaleTimeString(localeTag(), {
        hour12: false,
        timeZoneName: "short",
      });
}

export function fmtTokens(n: number | null | undefined): string {
  if (n == null) return "–";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

export function shortHash(hash: string | null | undefined): string {
  const h = hash || "";
  if (!h) return "–";
  return h.length > 14 ? `${h.slice(0, 12)}…` : h;
}

/** run의 표시용 모델명 — fallback은 호출부 문맥에 맞게 지정한다. */
export function modelOf(run: RunView, fallback = "–"): string {
  return run.response_model || run.requested_model || fallback;
}

/** run 상태 → 기존 pill 톤. terminal은 end(보라), 실패만 planning으로 구분한다. */
export function runPillClass(status: string): string {
  if (status === "running") return "running";
  if (status === "waiting_input" || status === "waiting_approval") return "waiting";
  if (status === "completed" || status === "cancelled") return "end";
  if (status === "failed") return "planning";
  return "start"; // queued / idle / unknown
}

export const RUN_STATUSES = [
  "unknown", "idle", "queued", "running", "waiting_input",
  "waiting_approval", "completed", "failed", "cancelled",
] as const;

export const RUN_STATUS_LABELS: Record<string, string> = {
  unknown: "알 수 없음", idle: "유휴", queued: "대기", running: "실행 중",
  waiting_input: "입력 대기", waiting_approval: "승인 대기",
  completed: "완료", failed: "실패", cancelled: "취소됨",
};

/** 승인 결정 상태 라벨 — ApprovalsPage/OperationsPage 공용. */
export const DECISION_LABELS: Record<string, string> = {
  pending: "대기",
  approved: "승인됨",
  rejected: "거절됨",
  expired: "만료",
  invalidated: "무효화",
};

export function FieldTable({ rows }: { rows: [string, string][] }) {
  return (
    <table className="usage-table">
      <tbody>
        {rows.map(([label, value]) => (
          <tr key={label}>
            <th style={{ width: "34%" }}>{label}</th>
            <td style={{ overflowWrap: "anywhere" }}>{value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** 공용 모달 — App.tsx에서 이전. 네이티브 <dialog> 기반. */
export function Modal({
  title,
  close,
  children,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
}) {
  return (
    <dialog
      aria-label={title}
      ref={(element) => {
        if (element && !element.open) element.showModal();
      }}
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) close();
      }}
    >
      <div className="dialog-content">
        <header className="panel-head">
          <h2>{title}</h2>
          <button className="panel-link" onClick={close}>
            닫기
          </button>
        </header>
        <div className="panel-body">{children}</div>
      </div>
    </dialog>
  );
}
