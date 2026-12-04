"""커넥터 등록(enrollment)·credential 발급·철회 서비스.

07_DB §3(connectors/connector_enrollments), 06_API §1.2/§2, FR-006~FR-008.

- 등록 토큰: 머신에 고정된 10분 만료 일회용 토큰. 원문은 발급 응답에
  1회만 반환하고 DB에는 SHA-256 해시만 저장한다. machine_id 없이
  발급하면 미바인딩 토큰 — enroll 시 클라이언트가 보고한 표시용
  메타데이터(machine.name/os)로 서버가 머신 행을 자동 생성한다
  (spec 009, contracts/self-enroll.md).
- enroll: 토큰 해시로 store.consume_connector_enrollment을 호출해
  원자적 1회 소비(만료·재사용은 store CAS가 차단)를 수행한 뒤
  new_api_key() credential을 발급한다. credential 원문도 1회만 반환하고
  해시만 connectors.credential_hash에 저장한다. 미바인딩 토큰의
  machine 페이로드가 잘못되면 EnrollMachineError를 던지고 tx가
  롤백돼 토큰은 소비되지 않는다 — 클라이언트가 수정해 재시도 가능.
- 철회: 조직 스코프 검증 후 store.revoke_connector — 다른 조직의
  connector_id를 알아도 철회할 수 없다(404 의미로 None 반환).
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from typing import Any

from ..ops import recovery_epoch as epoch_ctl
from ..security import hash_token, new_api_key
from ..store.db import Store

ENROLLMENT_TTL_MINUTES = 10

# enroll machine 메타데이터 검증 한계 — contracts/self-enroll.md·
# data-model.md "검증 규칙" (name 1~128자, os ≤64자, 제어문자 제거).
MACHINE_NAME_MAX = 128
MACHINE_OS_MAX = 64
# 자동 생성 머신 이름이 최대 길이를 넘지 않도록 접미("-"+random6=7자)를
# 뺀 기본 이름 상한.
_MACHINE_NAME_BASE_MAX = MACHINE_NAME_MAX - 7
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")


class EnrollMachineError(ValueError):
    """미바인딩 등록 토큰의 machine 페이로드 검증 실패.

    field는 라우터가 422 details.field로 매핑하는 요청 필드 경로
    (machine / machine.name / machine.os)."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def issue_enrollment(
    store: Store,
    organization_id: str,
    machine_id: str | None,
    *,
    created_by: str = "",
    ttl_minutes: int = ENROLLMENT_TTL_MINUTES,
) -> tuple[str, dict[str, Any]]:
    """등록 토큰 발급 — (평문 토큰, enrollment 행) 반환.

    평문 토큰은 이 반환값에만 존재한다. DB의 connector_enrollments에는
    hash_token(token)만 저장되며, 소비 시 만료·1회 사용이 store에서
    원자적으로 강제된다. machine_id=None이면 미바인딩 토큰 — enroll 시
    머신 행이 자동 생성된다(contracts/self-enroll.md)."""
    token = secrets.token_urlsafe(32)
    row = store.create_connector_enrollment(
        organization_id,
        machine_id,
        hash_token(token),
        ttl_minutes=ttl_minutes,
        created_by=created_by,
    )
    return token, row


def _clean_machine_text(value: str) -> str:
    """제어문자 제거 + 앞뒤 공백 정리 — machine.name/os는 표시용
    메타데이터이므로 권한·스코프 판정에는 쓰지 않는다(계약 보안 불변식)."""
    return _CONTROL_CHARS_RE.sub("", value).strip()


def _machine_meta(machine: Any) -> tuple[str, str]:
    """미바인딩 enroll의 machine 페이로드 검증·정규화 → (name, os).

    계약(contracts/self-enroll.md): machine.name 1~128자·machine.os
    ≤64자 필수, 제어문자는 제거한다. 위반 시 EnrollMachineError —
    machine 자체가 없으면 field=machine.name(계약 명시)."""
    if machine is None:
        raise EnrollMachineError("machine.name", "machine.name is required")
    if not isinstance(machine, Mapping):
        raise EnrollMachineError("machine", "machine must be an object")
    raw_name = machine.get("name")
    if not isinstance(raw_name, str):
        raise EnrollMachineError("machine.name", "machine.name is required")
    name = _clean_machine_text(raw_name)
    if not name or len(name) > MACHINE_NAME_MAX:
        raise EnrollMachineError("machine.name", f"machine.name must be 1-{MACHINE_NAME_MAX} chars")
    raw_os = machine.get("os")
    if raw_os is None:
        raise EnrollMachineError("machine.os", "machine.os is required")
    if not isinstance(raw_os, str):
        raise EnrollMachineError("machine.os", "machine.os must be a string")
    os_name = _clean_machine_text(raw_os)
    if len(os_name) > MACHINE_OS_MAX:
        raise EnrollMachineError("machine.os", f"machine.os must be <= {MACHINE_OS_MAX} chars")
    return name, os_name


def _unique_machine_name(store: Store, organization_id: str, name: str) -> str:
    """조직 내 같은 표시명 머신이 있으면 '<name>-<random6>' 접미를 단다.

    machines.name에는 UNIQUE 제약이 없다 — 이름은 표시용이고 식별자는
    id다(계약). 충돌이 계속돼도 표시명이므로 마지막 후보를 그대로 쓴다."""
    candidate = name
    for _ in range(5):
        if store.get_machine_by_name(organization_id, candidate) is None:
            return candidate
        suffix = secrets.token_hex(3)  # random6 — hex 6자
        candidate = f"{name[:_MACHINE_NAME_BASE_MAX]}-{suffix}"
    return candidate


def _create_self_enrolled_machine(
    store: Store, organization_id: str, name: str, os_name: str
) -> dict[str, Any]:
    """미바인딩 enroll의 머신 자동 생성 — org는 토큰의 organization_id만
    사용한다(클라이언트가 보낸 org 주장은 받지 않는다 — 계약 보안 불변식).
    machine.name/os는 표시용 메타데이터로 권한·스코프 근거가 아니다."""
    unique_name = _unique_machine_name(store, organization_id, name)
    return store.create_machine(organization_id, unique_name, os=os_name)


def enroll_with_token(
    store: Store,
    plain_token: str,
    *,
    settings: Any = None,
    machine: Any = None,
) -> tuple[dict[str, Any], str] | None:
    """등록 토큰 소비 → 커넥터 자격증명 발급.

    반환: (connector 행, credential 평문) — 평문은 이 응답에 1회만
    포함되고 DB에는 해시만 남는다. 토큰이 무효·만료·이미 소비됐으면
    None (호출부는 401/404로 변환).

    machine: 미바인딩 토큰(machine_id NULL)일 때만 사용하는 클라이언트
    보고 메타데이터 {"name","os"} — 바인딩 토큰이면 완전히 무시한다.
    미바인딩인데 machine이 없거나 검증에 실패하면 EnrollMachineError를
    던진다(호출부는 422로 변환). 검증 실패는 tx 롤백으로 토큰을
    소비하지 않는다 — 페이로드 수정 후 같은 토큰으로 재시도할 수 있다.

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
        bound_machine_id = enrollment.get("machine_id")
        if bound_machine_id:
            machine_id = str(bound_machine_id)
        else:
            # 미바인딩 토큰 — 서버가 머신 행을 자동 생성하고 org는
            # 토큰 행의 organization_id만 신뢰한다.
            name, os_name = _machine_meta(machine)
            created = _create_self_enrolled_machine(
                store, str(enrollment["organization_id"]), name, os_name
            )
            machine_id = str(created["id"])
        credential_plain, _prefix, credential_hash = new_api_key()
        # 등록 시점의 recovery_epoch를 credential에 결합한다 — 복원으로
        # epoch가 상승하면 이 credential은 dispatch의 epoch 검사에서
        # 차단된다(빈 값='미기록'으로 두면 과거 세대 credential이 새
        # epoch의 command를 claim할 수 있다 — 15 §7).
        connector = store.create_connector(
            str(enrollment["organization_id"]),
            machine_id,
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
