"""API 오류 코드 상수 — 06_API_설계서 §1.1 오류 계약.

모든 오류 응답은 `{error:{code,message,request_id,details}}` 형식이며
라우터는 `ctx.err(status, ErrorCode.X.value, message, request)`로 변환한다.
HTTP 상태와 코드의 대응은 아래 표를 따른다 — UI는 상태 코드와 오류
코드를 함께 처리한다(§1.1).

| HTTP | 용도 | 대표 코드 |
|---|---|---|
| 401 | 세션·토큰 부재·만료·철회 | unauthorized, connector_revoked |
| 403 | 금지 행동(스코프 내이나 권한 부족) | forbidden |
| 404 | 비인가·미존재 자원(존재 비공개) | not_found |
| 409 | 버전·해시·멱등 충돌, 정책 차단 | conflict, version_conflict,
      idempotency_conflict, stale_fence, plan_hash_mismatch,
      approval_expired, configuration_drift, incomplete_scan,
      shared_dependency |
| 410 | 커서·SSE 보존 만료 | gone, cursor_expired |
| 422 | 형식·필수값·허용 enum 위반 | validation_failed, unsupported_capability |
| 429 | 할당량·레이트 제한 | too_many_attempts |
| 503 | 하위 장애·미설정 | service_unavailable, not_configured |
"""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    """오류 code 문자열 — StrEnum이라 `.value`·직접 문자열 비교 모두 가능.

    계약상 새 코드 추가 시 06_API_설계서 §1.1의 세부 코드 목록과
    조율한다 — UI가 code 문자열에 의존하므로 임의 변경 금지."""

    # 401
    UNAUTHORIZED = "unauthorized"
    CONNECTOR_REVOKED = "connector_revoked"

    # 403 / 404
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"

    # 409 — 동시성·정책 차단
    CONFLICT = "conflict"
    VERSION_CONFLICT = "version_conflict"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    STALE_FENCE = "stale_fence"
    PLAN_HASH_MISMATCH = "plan_hash_mismatch"
    APPROVAL_EXPIRED = "approval_expired"
    CONFIGURATION_DRIFT = "configuration_drift"
    INCOMPLETE_SCAN = "incomplete_scan"
    SHARED_DEPENDENCY = "shared_dependency"

    # 410 — 재동기화 필요
    GONE = "gone"
    CURSOR_EXPIRED = "cursor_expired"

    # 422 — 입력 검증·미지원 능력
    VALIDATION = "validation_failed"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"

    # 429 / 503
    RATE_LIMITED = "too_many_attempts"
    UNAVAILABLE = "service_unavailable"
    NOT_CONFIGURED = "not_configured"
