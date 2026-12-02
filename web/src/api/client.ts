/**
 * API 클라이언트 — 같은 오리진의 FastAPI(/api/v1/*, 쿠키 세션 인증) 호출을
 * 한 곳으로 모은다. 모든 호출은 실패/401 시 예외를 던지며, 호출부에서
 * 조용히 목업 폴백(mock.ts)으로 대체한다.
 */

const DEFAULT_TIMEOUT_MS = 8000;

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function apiGet<T>(path: string, timeoutMs = DEFAULT_TIMEOUT_MS): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(path, {
      method: "GET",
      credentials: "same-origin",
      headers: { Accept: "application/json" },
      signal: ctrl.signal,
    });
    if (!res.ok) {
      throw new ApiError(res.status, `GET ${path} -> HTTP ${res.status}`);
    }
    return (await res.json()) as T;
  } finally {
    clearTimeout(timer);
  }
}
