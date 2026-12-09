import { apiPost } from "../../api/client";

/** GET /api/v1/collector/device/verify 응답 — 계약 필드만 읽는다. */
export interface DeviceVerifyInfo {
  user_code: string;
  machine_name: string | null;
  machine_os: string | null;
  status: string;
  expires_at: string;
  requested_at: string | null;
}

/** POST /api/v1/collector/device/verify 응답. */
export interface DeviceApproveResult {
  status: "approved";
  machine_name: string | null;
  machine_os: string | null;
}

export const DEVICE_VERIFY_PATH = "/api/v1/collector/device/verify";

/** 조회 경로 — tick을 _r로 붙여 같은 코드를 강제 재조회한다(서버는
 *  알 수 없는 쿼리 파라미터를 무시한다). */
export function deviceVerifyPath(code: string, tick = 0): string {
  const suffix = tick ? `&_r=${tick}` : "";
  return `${DEVICE_VERIFY_PATH}?code=${encodeURIComponent(code)}${suffix}`;
}

/** OIDC 로그인 후 같은 기기 코드 화면으로 돌아오는 링크. */
export function loginHref(userCode: string): string {
  return `/api/v1/auth/oidc/login?next=${encodeURIComponent(`#device?code=${userCode}`)}`;
}

export function approveDevice(userCode: string): Promise<DeviceApproveResult> {
  return apiPost<DeviceApproveResult>(DEVICE_VERIFY_PATH, { user_code: userCode });
}
