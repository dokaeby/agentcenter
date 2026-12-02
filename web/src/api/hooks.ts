/**
 * 데이터 훅 — useEffect+state 기반의 간단한 폴링 fetch.
 * 모든 훅은 실패 시 data=null/error 상태를 반환하고, 컴포넌트가
 * mock.ts 폴백을 적용한다. 401/네트워크 오류도 동일하게 조용히 폴백.
 */
import { useEffect, useState } from "react";
import { apiGet } from "./client";

export interface ApiState<T> {
  data: T | null;
  loading: boolean;
  error: boolean;
}

export function useApi<T>(path: string | null, intervalMs = 15000): ApiState<T> {
  const [state, setState] = useState<ApiState<T>>({ data: null, loading: true, error: false });

  useEffect(() => {
    if (!path) {
      setState({ data: null, loading: false, error: true });
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const load = async () => {
      try {
        const data = await apiGet<T>(path);
        if (!cancelled) setState({ data, loading: false, error: false });
      } catch {
        if (!cancelled) setState((prev) => ({ data: prev.data, loading: false, error: true }));
      }
      if (!cancelled) timer = setTimeout(load, intervalMs);
    };

    setState((prev) => ({ ...prev, loading: true }));
    void load();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [path, intervalMs]);

  return state;
}

/* ---- API 응답 타입 (routers/*.py _*_json과 대응) ---- */

export interface MachineItem {
  id: string;
  name: string;
  os: string;
  os_version: string;
  device_type: string;
  project_scope: string[];
  version: number | null;
  created_at: string;
  updated_at: string;
}

export interface MachineList {
  items: MachineItem[];
  next_cursor: string | null;
}

export interface OperationItem {
  id: string;
  action: string;
  status: string;
  target_count: number;
  created_at: string;
  updated_at: string;
}

export interface OperationList {
  items: OperationItem[];
  next_cursor: string | null;
}

export interface AuditLogItem {
  id: string;
  actor_type: string;
  actor_id: string;
  action: string;
  decision: string;
  reason: string;
  request_id: string;
  redacted_details: unknown;
  recorded_at: string;
}

export interface AuditLogList {
  items: AuditLogItem[];
  next_cursor: string | null;
}

export interface HealthStatus {
  status: string;
}
