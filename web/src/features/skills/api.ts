/** 로컬 스킬 매니저 API 경로 빌더·요청/응답 타입.
 *  spec 010 계약 기준 — GET /api/v1/skills(목록),
 *  POST /api/v1/skills/ops(op 큐잉), GET /api/v1/skills/op/{id}(상태 폴링).
 *  op 실행은 수집기가 비동기로 수행하므로 생성 즉시 결과가 아니라
 *  op 상태를 폴링해 확인한다. */

import { apiGet, apiPost } from "../../api/client";

/* ---------------- 응답 타입 ---------------- */

export interface SkillSource {
  id: string;
  path?: string;
  reachable?: boolean;
  skill_count?: number;
  disabled_count?: number;
  machine_id?: string;
  machine_name?: string;
}

export interface SkillItem {
  id?: string;
  machine_id?: string;
  source_id: string;
  name: string;
  relpath?: string;
  enabled?: boolean;
  description?: string;
  version?: string;
  allowed_tools?: string[];
  frontmatter?: Record<string, unknown> | null;
  file_count?: number;
  size_bytes?: number;
  mtime?: string;
  has_skill_md?: boolean;
  parse_error?: string | null;
  machine_name?: string;
}

export interface SkillsResponse {
  sources?: SkillSource[];
  items?: SkillItem[];
  ops_pending?: number;
}

export type SkillOpStatus = "queued" | "running" | "done" | "failed" | (string & {});

export interface SkillOpRecord {
  id?: number | string;
  op?: string;
  status?: SkillOpStatus;
  result?: { content?: string } & Record<string, unknown> | null;
  error?: string | null;
}

export interface SkillsListParams {
  q?: string;
  source?: string;
  /** all | true | false — "all"이면 파라미터 생략. */
  enabled?: string;
  /** 캐시 버스터 — ops_pending 폴링 틱. */
  refreshTick?: number;
}

/* ---------------- op 종류 ---------------- */

export type SkillOpType =
  | "set_enabled"
  | "read_file"
  | "write_file"
  | "install_git"
  | "upload"
  | "uninstall";

export type SkillOpPayload = Record<string, unknown>;

export const skillsApi = {
  list(params: SkillsListParams = {}): string {
    const query = new URLSearchParams();
    if (params.q?.trim()) query.set("q", params.q.trim());
    if (params.source) query.set("source", params.source);
    if (params.enabled && params.enabled !== "all") query.set("enabled", params.enabled);
    if (params.refreshTick) query.set("_r", String(params.refreshTick));
    const qs = query.toString();
    return `/api/v1/skills${qs ? `?${qs}` : ""}`;
  },
  /** POST 경로 — 본문은 {op, payload}. */
  opsPath(): string {
    return "/api/v1/skills/ops";
  },
  op(opId: number | string): string {
    return `/api/v1/skills/op/${encodeURIComponent(String(opId))}`;
  },
};

/** op 큐잉 — payload.machine_id는 실행 대상 머신으로 서버 최상위
 *  필드(machine_id)로 분리해 보낸다(페이로드 검증 스키마와 분리). */
export async function createSkillOp(
  op: SkillOpType,
  payload: SkillOpPayload,
): Promise<SkillOpRecord> {
  const { machine_id, ...rest } = payload as Record<string, unknown>;
  const res = await apiPost<{ op?: SkillOpRecord } & SkillOpRecord>(
    skillsApi.opsPath(),
    { op, machine_id: machine_id ?? "", payload: rest },
  );
  return res.op ?? res;
}

/** op 상태 1회 조회 — 폴링 루프는 호출부(pollSkillOp)가 담당.
 *  signal은 언마운트/취소 시 진행 중 요청을 끊는 데 쓴다. */
export async function getSkillOp(opId: number | string, signal?: AbortSignal): Promise<SkillOpRecord> {
  const res = await apiGet<{ op?: SkillOpRecord } & SkillOpRecord>(skillsApi.op(opId), undefined, signal);
  return res.op ?? res;
}
