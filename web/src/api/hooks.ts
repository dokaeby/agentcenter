import { useEffect, useRef, useState } from "react";
import { ApiError, apiGet, newIdempotencyKey } from "./client";

export interface ApiState<T> {
  data: T | null;
  loading: boolean;
  error: boolean;
  status?: number;
  latency?: number;
}

/** 401/403 — 세션·권한 문제라 재요청해도 같은 응답이다. */
export function isAuthStatus(status: number | undefined): boolean {
  return status === 401 || status === 403;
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
        // 에러는 settled로 기록하지 않는다 — 일회성 쿼리가 다시 트리거될 때
        // 같은 경로를 재시도할 수 있어야 한다.
        const status = error instanceof ApiError ? error.status : undefined;
        setResult((previous) => ({
          path,
          state: {
            data: !isAuthStatus(status) && previous?.path === path ? previous.state.data : null,
            loading: false,
            error: true,
            status,
          },
        }));
        // 401/403은 폴링을 멈춘다 — 로그인 링크가 페이지를 다시 열 때까지
        // 같은 거부 응답을 무한 반복하지 않는다.
        if (isAuthStatus(status)) return;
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

/** 쓰기 요청용 Idempotency-Key 재사용.
 *  같은 slot·같은 본문의 재시도는 같은 키를 재사용해 응답 유실 후
 *  재클릭이 서버에서 중복 실행되지 않게 한다. 본문이 바뀌면 새 키를
 *  발급하고, 성공 시 release(slot)로 키를 버려 다음 의도적 동작이
 *  새 키를 받게 한다. */
export function useIdempotencyKeys() {
  const keys = useRef(new Map<string, { body: string; key: string }>());
  const idemKeyFor = (slot: string, body: unknown): string => {
    const json = JSON.stringify(body);
    const cur = keys.current.get(slot);
    if (cur && cur.body === json) return cur.key;
    const next = { body: json, key: newIdempotencyKey() };
    keys.current.set(slot, next);
    return next.key;
  };
  const release = (slot: string) => {
    keys.current.delete(slot);
  };
  return { idemKeyFor, release };
}

/** 커서 페이지네이션 스택 — 이전/다음 이동과 필터 변경 시 reset. */
export function useCursorStack() {
  const [cursors, setCursors] = useState<string[]>([""]);
  const cursor = cursors.at(-1) ?? "";
  const canPrev = cursors.length > 1;
  const push = (next: string | null | undefined) => {
    if (next) setCursors((c) => [...c, next]);
  };
  const pop = () => setCursors((c) => c.slice(0, -1));
  const reset = () => setCursors([""]);
  return { cursor, canPrev, push, pop, reset };
}
