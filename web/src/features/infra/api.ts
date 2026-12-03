/** InfraPage 전용 API 경로 빌더와 요청/응답 타입. */

export interface Machine {
  id: string;
  organization_id: string;
  name: string;
  os: string;
  os_version: string;
  device_type: string;
  project_scope: string[];
  version: number | null;
  created_at: string;
  updated_at: string;
}

export interface Project {
  id: string;
  organization_id: string;
  name: string;
  status: string;
  version: number | null;
  created_at: string;
  updated_at: string;
}

export interface WriteMessage {
  status: number;
  text: string;
}

export interface MachineDraft {
  name: string;
  os: string;
  os_version: string;
  device_type: string;
  project_ids: string[];
}

export const MACHINE_LIMIT = 50;
export const PROJECT_LIMIT = 200;
export const INFRA_POLL_MS = 30000;

export const infraApi = {
  machines(params: { cursor?: string; refresh: number } = { refresh: 0 }): string {
    const query = new URLSearchParams({ limit: String(MACHINE_LIMIT) });
    if (params.cursor) query.set("cursor", params.cursor);
    query.set("r", String(params.refresh));
    return `/api/v1/machines?${query.toString()}`;
  },
  projects(refresh: number): string {
    const query = new URLSearchParams({ limit: String(PROJECT_LIMIT) });
    query.set("r", String(refresh));
    return `/api/v1/projects?${query.toString()}`;
  },
  machineDetail(id: string): string {
    return `/api/v1/machines/${encodeURIComponent(id)}`;
  },
  machineCreate(): string {
    return "/api/v1/machines";
  },
  projectCreate(): string {
    return "/api/v1/projects";
  },
};
