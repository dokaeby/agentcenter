import { ApiError, apiErrorInfo } from "../../api/client";
import { labelMap, t } from "../../i18n";
import type { Machine, MachineDraft, WriteMessage } from "./api";

/** InfraPage 순수 로직 — 쓰기 에러 문구, 상태/유형 매핑, 편집 draft 계산. */

export function writeMessage(error: unknown, fallback: string): WriteMessage {
  const info = apiErrorInfo(error, {
    conflict: t("infra.err.conflict"),
    forbidden: t("infra.err.forbidden"),
    auth: t("infra.err.auth"),
    fallback,
  });
  if (info.kind !== "other") return { status: info.status, text: info.text };
  // 이 페이지는 422/404 등 나머지 상태도 상태코드+HTTP 표기로 구분한다.
  const suffix = t("infra.err.network", { fallback });
  return error instanceof ApiError
    ? { status: info.status, text: `${fallback} (HTTP ${info.status})` }
    : { status: 0, text: suffix };
}

/** 06_API §2 — device_type은 자유 문자열(≤128자)이지만 문서상 구분값은 이 셋. */
export const DEVICE_TYPES = ["desktop", "mobile", "server"] as const;

export const PROJECT_STATUS_LABELS: Record<string, string> = labelMap(
  ["active", "suspended", "archived"] as const,
  "infra.projectStatus",
);

/** 프로젝트 상태 → 기존 pill 톤. */
export function projectPillClass(status: string): string {
  if (status === "active") return "running";
  if (status === "suspended") return "waiting";
  if (status === "archived") return "end";
  return "start";
}

export function deviceTypeOptions(current: string): string[] {
  return current && !(DEVICE_TYPES as readonly string[]).includes(current)
    ? [...DEVICE_TYPES, current]
    : [...DEVICE_TYPES];
}

export function scopeLabel(
  projectScope: string[],
  projectNames: Map<string, string>,
): string {
  if (!projectScope.length) return "–";
  return projectScope.map((id) => projectNames.get(id) ?? id).join(", ");
}

/** PATCH는 active 프로젝트만 허용(_validate_project_ids) — 비활성은
 *  선택지에서 제외하되 이름 매핑에는 남겨 기존 scope 표시를 유지한다.
 *  activeProjectIds가 null이면 프로젝트 목록 미로드 — 원래 범위를 유지한다. */
export function editDraftFor(
  machine: Machine,
  activeProjectIds: Set<string> | null,
): { draft: MachineDraft; stripped: number } {
  const kept = activeProjectIds
    ? machine.project_scope.filter((id) => activeProjectIds.has(id))
    : [...machine.project_scope];
  const stripped = machine.project_scope.length - kept.length;
  return {
    draft: {
      name: machine.name,
      os: machine.os,
      os_version: machine.os_version,
      device_type: machine.device_type || "desktop",
      project_ids: kept,
    },
    stripped,
  };
}
