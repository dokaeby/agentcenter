import { useEffect, useRef, useState } from "react";
import { ApiError, apiGet } from "./client";

export interface ApiState<T> {
  data: T | null;
  loading: boolean;
  error: boolean;
  status?: number;
  latency?: number;
}

export function useApi<T>(path: string | null, intervalMs: number | false = 15000): ApiState<T> {
  const [result, setResult] = useState<{ path: string; state: ApiState<T> }>();
  const settledPath = useRef<string | null>(null);

  useEffect(() => {
    if (path == null) {
      settledPath.current = null;
      setResult(undefined);
      return;
    }
    if (intervalMs === false && settledPath.current === path) return;

    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      const start = performance.now();
      try {
        const data = await apiGet<T>(path, undefined, controller.signal);
        if (controller.signal.aborted) return;
        settledPath.current = path;
        setResult({ path, state: { data, loading: false, error: false, latency: Math.round(performance.now() - start) } });
      } catch (error) {
        if (controller.signal.aborted) return;
        settledPath.current = path;
        const status = error instanceof ApiError ? error.status : undefined;
        setResult((previous) => ({
          path,
          state: {
            data: status !== 401 && status !== 403 && previous?.path === path ? previous.state.data : null,
            loading: false,
            error: true,
            status,
          },
        }));
      }
      if (intervalMs !== false) timer = setTimeout(load, intervalMs);
    };

    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, intervalMs]);

  return result && result.path === path ? result.state : { data: null, loading: path != null, error: false };
}
