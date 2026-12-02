"""커넥터 등록(enrollment)·credential 발급·철회 서비스.

07_DB §3(connectors/connector_enrollments), 06_API §1.2/§2, FR-006~FR-008.

- 등록 토큰: 머신에 고정된 10분 만료 일회용 토큰. 원문은 발급 응답에
  1회만 반환하고 DB에는 SHA-256 해시만 저장한다.
- enroll: 토큰 해시로 store.consume_connector_enrollment을 호출해
  원자적 1회 소비(만료·재사용은 store CAS가 차단)를 수행한 뒤
  new_api_key() credential을 발급한다. credential 원문도 1회만 반환하고
  해시만 connectors.credential_hash에 저장한다.
- 철회: 조직 스코프 검증 후 store.revoke_connector — 다른 조직의
  connector_id를 알아도 철회할 수 없다(404 의미로 None 반환).
"""

from __future__ import annotations

import secrets
from typing import Any

from ..ops import recovery_epoch as epoch_ctl
from ..security import hash_token, new_api_key
from ..store.db import Store

ENROLLMENT_TTL_MINUTES = 10


def issue_enrollment(
    store: Store,
    organization_id: str,
    machine_id: str,
    *,
    created_by: str = "",
    ttl_minutes: int = ENROLLMENT_TTL_MINUTES,
) -> tuple[str, dict[str, Any]]:
    """등록 토큰 발급 — (평문 토큰, enrollment 행) 반환.

    평문 토큰은 이 반환값에만 존재한다. DB의 connector_enrollments에는
    hash_token(token)만 저장되며, 소비 시 만료·1회 사용이 store에서
    원자적으로 강제된다."""
    token = secrets.token_urlsafe(32)
    row = store.create_connector_enrollment(
        organization_id,
        machine_id,
        hash_token(token),
        ttl_minutes=ttl_minutes,
        created_by=created_by,
    )
    return token, row


def enroll_with_token(
    store: Store,
    plain_token: str,
    *,
    settings: Any = None,
) -> tuple[dict[str, Any], str] | None:
    """등록 토큰 소비 → 커넥터 자격증명 발급.

    반환: (connector 행, credential 평문) — 평문은 이 응답에 1회만
    포함되고 DB에는 해시만 남는다. 토큰이 무효·만료·이미 소비됐으면
    None (호출부는 401/404로 변환).

    멱등 재생이 아니다 — 등록 응답 유실 시 복구는 새 등록+이전
    credential 철회 경로를 쓴다(06_API §1.2, spec Edge Cases)."""
    if not plain_token:
        return None
    # 토큰 소비와 커넥터 생성을 단일 tx로 묶는다 — consume만 커밋되고
    # create가 실패하면 일회용 토큰이 소실돼 복구 불가가 된다. consume의
    # 내부 tx는 이 바깥 tx 안에서 savepoint로 중첩된다.
    with store.tx(immediate=True):
        enrollment = store.consume_connector_enrollment(hash_token(plain_token))
        if enrollment is None:
            return None
        credential_plain, _prefix, credential_hash = new_api_key()
        # 등록 시점의 recovery_epoch를 credential에 결합한다 — 복원으로
        # epoch가 상승하면 이 credential은 dispatch의 epoch 검사에서
        # 차단된다(빈 값='미기록'으로 두면 과거 세대 credential이 새
        # epoch의 command를 claim할 수 있다 — 15 §7).
        connector = store.create_connector(
            str(enrollment["organization_id"]),
            str(enrollment["machine_id"]),
            credential_hash,
            recovery_epoch=str(epoch_ctl.current_epoch(settings) or 1),
        )
    return connector, credential_plain


def revoke_connector(
    store: Store, organization_id: str, connector_id: str
) -> dict[str, Any] | None:
    """조직 스코프 커넥터 철회 — (갱신된 connector 행 | None).

    connector_id가 존재하지 않거나 다른 조직 소속이면 None — 존재 여부를
    드러내지 않기 위해 호출부는 404로 변환한다(교차 조직 철회 차단).
    이미 철회된 행도 None이 아니라 갱신된 행을 돌려줄 수 있다 —
    store.revoke_connector는 revoked_at IS NULL 조건으로 한 번만
    갱신하지만 get_connector는 철회된 행도 반환한다."""
    connector = store.get_connector(connector_id)
    if connector is None:
        return None
    if str(connector.get("organization_id") or "") != str(organization_id or ""):
        return None
    store.revoke_connector(connector_id)
    updated = store.get_connector(connector_id)
    return updated if updated is not None else connector
