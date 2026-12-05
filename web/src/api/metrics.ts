import { useApi } from "./hooks";
import { useEventStream, type ObservabilityEvent } from "../hooks/useEventStream";

export interface Page<T> { items: T[]; next_cursor: string | null }
export interface Agent {
  id: string;
  display_name: string;
  client_name: string;
  model_label: string | null;
  response_model: string | null;
  connection_state: string;
  reported_work_status: string | null;
  surface?: string;
  machine_name?: string;
  machine_os?: string;
  last_observed_model?: string | null;
  model_observed_at?: string | null;
}
export interface Run {
  id: string;
  external_run_id: string | null;
  session_id: string | null;
  session_external_id: string | null;
  client_name: string | null;
  agent_id: string | null;
  status: string;
  created_at: string;
  updated_at: string;
  last_observed_at: string | null;
}

export const terminal = new Set(["completed", "failed", "cancelled"]);
export const active = new Set(["running", "waiting_input", "waiting_approval"]);

export function useDashboardMetrics(demo: boolean, live: boolean, hours: number, enabled = true) {
  const poll = live ? 15000 : false;
  // 대시보드가 보이지 않는 뷰에서는 폴링·SSE를 모두 끈다(null path → useApi 비활성).
  const path = (p: string) => (demo || !enabled ? null : p);
  const agents = useApi<Page<Agent>>(path("/api/v1/agents?limit=200"), poll);
  const runs = useApi<Page<Run>>(path("/api/v1/runs?limit=200"), poll);
  const history = useApi<Page<ObservabilityEvent>>(path("/api/v1/events?limit=200"), poll);
  const stream = useEventStream(undefined, { enabled: enabled && !demo && live && Boolean(history.data) && !history.error });
  const cutoff = Date.now() - hours * 3600000;
  const recentRuns = (runs.data?.items ?? []).filter((run) =>
    active.has(run.status) || run.status === "queued" || Date.parse(run.last_observed_at || run.updated_at) >= cutoff,
  );
  const events = history.data ? [...new Map([
    ...(history.data?.items ?? []),
    ...stream.events,
  ].map((event) => [event.receive_cursor, event])).values()]
    .filter((event) => Date.parse(event.occurred_at || event.received_at) >= cutoff)
    .sort((a, b) => b.receive_cursor - a.receive_cursor) : [];

  return { agents, runs, recentRuns, events, history, stream };
}
