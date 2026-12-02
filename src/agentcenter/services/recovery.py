# mypy: disable-error-code="attr-defined"
"""복구(rollback) prepare/execute — spec 003 US2 (FR-011/FR-012/FR-013,
06_API §4.1, 07_DB §6).

계약:
- mode=prepare: 외부 쓰기 0회. 대상별 before_ref·현재 구성 해시를 고정한
  불변 복원 계획을 artifact(artifact_refs + blob 저장소)로 만들고,
  복원 계획의 정규화 JSON SHA-256을 ``rollback_plan_hash``로 계산해
  purpose='rollback' pending 승인에 결합한다(07 §6 — 별도 컬럼 없이
  approvals.plan_hash가 결합면). 원 작업은 rollback_pending으로 전이.
- mode=execute: approval_id·plan_hash·expected_version을 검증한 뒤에만
  복원 command를 발행한다. 복원 command는 apply와 같은
  claim→authorize-write→results 프로토콜을 탄다 — command.action은
  'rollback', payload_hash는 rollback_plan_hash, authorization_ref는
  승인 id. 재조회 증거가 확인될 때까지 operation은 rollback_pending에
  머물고, 전원 검증 시 results 계층이 rolled_back으로 전이한다
  (services.results._finalize_operation).
- 복원 계획 artifact가 만료·삭제·누락되면 restore_impossible으로
  prepare/execute 모두 차단한다 — 존재하지 않는 복원 데이터를 승인만으로
  대신하지 않는다(spec US2 AC-6).
- apply 승인은 purpose 분리로 rollback에 재사용할 수 없다(UT-023).
  사전 승인된 제한 복구는 scope_snapshot.limited_recovery에 명시된
  대상·해시·유효기간이 계획과 일치할 때만 허용한다(FR-012).
- recovery_epoch는 복원 계획에 결합된다 — epoch가 오른 뒤의 옛 계획은
  execute에서 recovery_epoch_mismatch로 거부돼 재prepare를 요구한다
  (IT-023: 과거 세대 승인·명령 재생 차단).

복원 command의 UNIQUE 제약 참고: commands는 (connector_id,
operation_target_id) UNIQUE라 apply command가 있는 대상에는 두 번째
command를 만들 수 없다. 따라서 execute는 복원 전용 operation_targets
행(같은 operation 소속)을 대상별로 새로 만들고 그 행에 command를
발행한다 — 원래 target 행의 apply 결과·before/after_ref는 불변 보존되고,
복원 결과는 복원 target 행의 result/before_ref/after_ref에 기록된다
(07 §6 operation_targets '부분 결과·복원 증거').
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import timedelta
from typing import Any

from ..adapters.capability import capability_allows_write
from ..artifacts.base import ArtifactNotFound, create_ref
from ..artifacts.local import LocalArtifactStore
from ..ops import recovery_epoch as epoch_ctl
from ..store.db import Store
from ..store.util import _iso, _now
from . import approvals as approval_svc
from .dispatch import _active_connector_for_machine
from .operations import (
    OperationError,
    get_operation_or_error,
    is_lock_contention_error,
    is_restore_target_row,
    transition_operation,
)

logger = logging.getLogger("agentcenter.services.recovery")

# rollback prepare가 허용되는 operation 상태 — partial/failed는 적용 결과가
# 확정된 복구 대상, rollback_pending은 재prepare(계획 drift 시 재승인).
_PREPARE_STATUSES = frozenset({"partial", "failed", "rollback_pending"})

# 결과가 기록돼 실제 쓰기·변경이 있었을 가능성이 있는 target 상태.
_REPORTED_TARGET_STATUSES = frozenset({"succeeded", "failed", "unverified"})

_ROLLBACK_COMMAND_ACTION = "rollback"
_PLAN_MEDIA_TYPE = "application/vnd.agentcenter.rollback-plan+json"


class RecoveryError(Exception):
    """recovery 도메인 실패 — reason이 라우터의 오류 분류·로그 코드다.

    reason: validation_failed | not_found | invalid_state |
    version_conflict | approval_missing | approval_invalid |
    approval_expired | approval_decided | plan_hash_mismatch |
    restore_impossible | recovery_epoch_mismatch | scope_changed |
    unsupported_capability | connector_revoked | artifact_unavailable"""

    def __init__(
        self, reason: str, message: str = "", *, details: dict[str, Any] | None = None
    ) -> None:
        self.reason = reason
        self.details = details or {}
        super().__init__(message or reason)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_epoch(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def _current_configuration_hash(
    store: Store, organization_id: str, machine_id: str
) -> str:
    """대상 머신의 최신 인벤토리 스냅샷 configuration_hash — 복원 계획의
    '현재 구성 해시'다. 스냅샷이 없으면 빈 문자열(미관측 — 안전으로
    위장하지 않는다)."""
    rows = store.list_inventory_snapshots(
        organization_id, machine_id=machine_id, limit=1
    )
    if not rows:
        return ""
    return str(rows[0].get("configuration_hash") or "")


def _artifact_ref_problems(
    store: Store,
    organization_id: str,
    before_ref: str,
    now_iso: str,
) -> list[str]:
    """before_ref가 artifact 참조('artifact:<id>')이면 artifact_refs 행의
    존재·삭제·보존 기한을 검증한다. 스킴이 없는 ref는 커넥터 관리 증거로
    간주해 통과시킨다(서버가 검증할 수 없는 외부 증거는 존재 자체를
    지어내지 않는다 — 복원 가능성은 snapshot/before_ref 존재로 판정)."""
    ref = before_ref.strip()
    if not ref.startswith("artifact:"):
        return []
    artifact_id = ref.split(":", 1)[1].strip()
    if not artifact_id:
        return ["artifact_ref_empty"]
    row = store.get_artifact_ref(artifact_id)
    if row is None or str(row.get("organization_id") or "") != organization_id:
        return ["artifact_missing"]
    if row.get("deleted_at"):
        return ["artifact_deleted"]
    retention = str(row.get("retention_until") or "")
    if retention and retention <= now_iso:
        return ["artifact_expired"]
    return []


def _restore_evidence_problems(
    store: Store,
    organization_id: str,
    target: dict[str, Any],
    now_iso: str,
) -> list[str]:
    """대상 1건의 복원 증거 검증 — 문제가 있으면 사유 코드 목록."""
    problems: list[str] = []
    snapshot_id = str(target.get("expected_snapshot_id") or "")
    if snapshot_id:
        snap = store.get_inventory_snapshot(snapshot_id)
        if snap is None or str(snap.get("organization_id") or "") != organization_id:
            problems.append("snapshot_missing")
    before_ref = str(target.get("before_ref") or "").strip()
    reported = str(target.get("status") or "") in _REPORTED_TARGET_STATUSES
    if reported and not before_ref:
        # 쓰기·변경이 기록된 대상에 before 증거가 없으면 복원 근거를
        # 만들 수 없다 — 미실행 대상은 before_ref 없이도 '현재=기대'를
        # 재조회로 확인하는 복원이 가능하다.
        problems.append("before_ref_missing")
    problems.extend(_artifact_ref_problems(store, organization_id, before_ref, now_iso))
    return problems


def _build_restore_plan(
    store: Store,
    settings: Any,
    operation: dict[str, Any],
    targets: list[dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    """복원 계획 본문 + rollback_plan_hash 생성 — 무결성 검증 포함.

    반환: (plan 문서, plan hash). 복원 불가 대상이 하나라도 있으면
    RecoveryError('restore_impossible') — prepare 자체를 차단한다."""
    organization_id = str(operation.get("organization_id") or "")
    now_iso = _iso(_now()) or ""
    entries: list[dict[str, Any]] = []
    unrestorable: list[dict[str, Any]] = []
    for t in sorted(targets, key=lambda r: str(r.get("id") or "")):
        problems = _restore_evidence_problems(store, organization_id, t, now_iso)
        if problems:
            unrestorable.append(
                {
                    "target_id": str(t.get("id") or ""),
                    "machine_id": str(t.get("machine_id") or ""),
                    "problems": problems,
                }
            )
            continue
        entries.append(
            {
                "target_id": str(t.get("id") or ""),
                "machine_id": str(t.get("machine_id") or ""),
                "client_id": str(t.get("client_id") or ""),
                "project_id": str(t.get("project_id") or ""),
                "scope": str(t.get("scope") or ""),
                "expected_snapshot_id": str(t.get("expected_snapshot_id") or ""),
                "restore_configuration_hash": str(
                    t.get("expected_configuration_hash") or ""
                ),
                "before_ref": str(t.get("before_ref") or ""),
                "current_configuration_hash": _current_configuration_hash(
                    store, organization_id, str(t.get("machine_id") or "")
                ),
            }
        )
    if unrestorable:
        raise RecoveryError(
            "restore_impossible",
            "rollback plan cannot be built: restore evidence missing or expired",
            details={"unrestorable_targets": unrestorable},
        )
    plan = {
        "v": 1,
        "kind": "rollback_plan",
        "organization_id": organization_id,
        "operation_id": str(operation.get("id") or ""),
        "source_plan_hash": str(operation.get("plan_hash") or ""),
        "action": str(operation.get("action") or ""),
        "recovery_epoch": _parse_epoch(epoch_ctl.current_epoch(settings)),
        "targets": entries,
    }
    return plan, _sha256_hex(_canonical(plan))


def _store_plan_artifact(
    store: Store,
    settings: Any,
    organization_id: str,
    plan: dict[str, Any],
    plan_hash: str,
    *,
    retention_until: str,
) -> dict[str, Any]:
    """복원 계획을 불변 artifact로 고정 — blob 저장 + artifact_refs 행.

    문서에는 계산된 rollback_plan_hash를 함께 싣는다(실행 시 재계산
    대조용). 저장 실패는 artifact_unavailable — prepare를 진행시키지
    않는다(복원 계획 없는 rollback_pending은 실행 불가 상태를 만든다)."""
    doc = dict(plan)
    doc["rollback_plan_hash"] = plan_hash
    data = (json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    try:
        astore = LocalArtifactStore(
            getattr(settings, "artifact_root", None) or "data/artifacts"
        )
        put = astore.put(organization_id, data, media_type=_PLAN_MEDIA_TYPE)
    except (ArtifactNotFound, OSError, ValueError) as e:
        raise RecoveryError(
            "artifact_unavailable", f"rollback plan artifact store failed: {e}"
        ) from e
    try:
        return create_ref(
            store,
            organization_id,
            put,
            media_type=_PLAN_MEDIA_TYPE,
            retention_until=retention_until or None,
        )
    except store._integrity_errors as e:
        # 동일 내용(content-addressed)의 동시 prepare — 기존 ref를 재사용.
        existing = store.get_artifact_ref_by_key(str(put.get("storage_key") or ""))
        if existing is not None:
            return existing
        raise RecoveryError(
            "artifact_unavailable", "rollback plan artifact ref conflict"
        ) from e


def _find_pending_rollback_approval(
    store: Store, organization_id: str, operation_id: str, plan_hash: str
) -> dict[str, Any] | None:
    """동일 plan_hash의 생존 pending rollback 승인 — prepare 재호출이
    중복 pending을 만들지 않게 한다(request_approval과 같은 수렴 규칙)."""
    for row in store.list_approvals(
        organization_id, operation_id=operation_id, decision="pending", limit=100
    ):
        if (
            str(row.get("purpose") or "") == "rollback"
            and str(row.get("plan_hash") or "") == plan_hash
            and not approval_svc.approval_is_expired(row)
        ):
            return row
    return None


def prepare_rollback(
    store: Store,
    settings: Any,
    *,
    organization_id: str,
    operation_id: str,
    requested_by: str = "",
) -> dict[str, Any]:
    """POST /operations/{id}/rollback mode=prepare 본체 — 외부 쓰기 0회.

    순서: 복원 증거 검증 → 계획·해시 → artifact 고정 → 원 작업
    rollback_pending CAS → purpose=rollback pending 승인 생성(승인의
    plan_hash=rollback_plan_hash, expected_version=전이 후 version).

    반환: {"operation","approval","rollback_plan_hash","artifact",
    "reused"}. 실패는 RecoveryError."""
    try:
        op = get_operation_or_error(store, organization_id, operation_id)
    except OperationError as e:
        raise RecoveryError(e.reason, str(e)) from e
    status = str(op.get("status") or "")
    if status not in _PREPARE_STATUSES:
        raise RecoveryError(
            "invalid_state",
            f"rollback prepare requires status in {sorted(_PREPARE_STATUSES)}, "
            f"got {status}",
        )
    # 복원 target 행(kind='rollback_target')은 이전 execute가 만든 산출물 —
    # 계획 대상이 아니므로 제외한다. 포함하면 _plan_targets_current의
    # '계획↔현재' 대조에서 복원 행 id가 current에 없어 plan_hash_mismatch로
    # 재prepare가 영구 실패한다.
    targets = [
        t
        for t in store.list_operation_targets(
            organization_id, operation_id=str(op.get("id") or ""), limit=500
        )
        if not _is_restore_target_row(t)
    ]
    if not targets:
        raise RecoveryError("invalid_state", "operation has no targets")

    plan, plan_hash = _build_restore_plan(store, settings, op, targets)

    # 승인 TTL만큼 artifact 보존 — 승인 만료 후에도 명시적으로 만료된
    # 복원 계획은 execute에서 restore_impossible으로 차단된다.
    try:
        ttl_hours = int(getattr(settings, "approval_ttl_hours", 24) or 24)
    except (TypeError, ValueError):
        ttl_hours = 24
    expires_at = _iso(_now() + timedelta(hours=max(1, ttl_hours))) or ""
    artifact = _store_plan_artifact(
        store,
        settings,
        organization_id,
        plan,
        plan_hash,
        retention_until=expires_at,
    )

    # 상태 전이 CAS + 승인 생성은 op 행 잠금 아래 단일 tx로 — 같은
    # operation의 동시 prepare가 pending 승인을 중복 생성하지 못하게
    # 한다(spec 003 fix-diff R3). PG는 SELECT ... FOR UPDATE가 행 락을
    # 잡고, SQLite는 BEGIN IMMEDIATE가 같은 직렬화를 제공한다 — 후행
    # 트랜잭션은 선행 커밋을 본 뒤 pending 재조회를 수행한다.
    with store.tx(immediate=True):
        locked_op = store.get_change_operation_for_update(str(op.get("id") or ""))
        if (
            locked_op is None
            or str(locked_op.get("organization_id") or "") != organization_id
        ):
            raise RecoveryError("not_found", "operation not found")
        locked_status = str(locked_op.get("status") or "")
        if locked_status not in _PREPARE_STATUSES:
            raise RecoveryError(
                "invalid_state",
                f"rollback prepare requires status in {sorted(_PREPARE_STATUSES)}, "
                f"got {locked_status}",
            )
        # 상태 전이 CAS — partial/failed→rollback_pending, 이미
        # rollback_pending이면 같은 상태 조기 반환(버전 불변).
        # 동시 prepare 경합의 version_conflict·invalid_state는
        # OperationError로 새어 500이 되지 않게 RecoveryError(409)로 변환.
        try:
            updated = transition_operation(
                store,
                locked_op,
                "rollback_pending",
                audit_action="operation_rollback_prepared",
                actor_type="user",
                actor_id=requested_by or "operator",
                reason="rollback_prepare",
                details={
                    "rollback_plan_hash": plan_hash,
                    "artifact_id": str(artifact.get("id") or ""),
                },
            )
        except OperationError as e:
            raise RecoveryError(e.reason, str(e)) from e
        # 동일 계획의 생존 pending 승인을 잠금 안에서 재조회 — tx 밖
        # 판독은 동시 prepare 사이에 stale해 중복 pending을 만들 수 있다.
        existing = _find_pending_rollback_approval(
            store, organization_id, str(updated.get("id") or op.get("id") or ""), plan_hash
        )
        if existing is not None:
            approval = existing
            reused = True
        else:
            scope_snapshot = {
                "kind": "rollback_plan",
                "rollback_plan_hash": plan_hash,
                "artifact_id": str(artifact.get("id") or ""),
                "storage_key": str(artifact.get("storage_key") or ""),
                "source_plan_hash": str(op.get("plan_hash") or ""),
                "source_operation_version": int(op.get("version") or 0),
                "plan": plan,
            }
            approval = store.create_approval(
                organization_id=organization_id,
                operation_id=str(updated.get("id") or op.get("id") or ""),
                purpose="rollback",
                plan_hash=plan_hash,
                expected_version=int(updated.get("version") or 0),
                requested_by=requested_by,
                expires_at=expires_at,
                scope_snapshot=scope_snapshot,
            )
            reused = False
    logger.info(
        "rollback prepared op=%s plan_hash=%s approval=%s reused=%s",
        op.get("id"),
        plan_hash,
        approval.get("id"),
        reused,
    )
    return {
        "operation": updated,
        "approval": approval,
        "rollback_plan_hash": plan_hash,
        "artifact": artifact,
        "reused": reused,
    }


def _load_rollback_plan(
    store: Store,
    settings: Any,
    approval: dict[str, Any],
    plan_hash: str,
) -> dict[str, Any]:
    """승인 scope_snapshot의 artifact_id로 복원 계획을 로드·검증한다.

    검증: artifact_refs 존재·미삭제·보존 기한 내·조직 일치 → blob 본문
    sha256 대조 → 문서 내 rollback_plan_hash가 승인 plan_hash와 일치.
    어느 하나라도 실패하면 restore_impossible — execute를 차단한다."""
    scope = approval_svc._parse_json_obj(approval.get("scope_snapshot"))
    artifact_id = str(scope.get("artifact_id") or "")
    if not artifact_id:
        raise RecoveryError(
            "restore_impossible", "rollback approval has no plan artifact binding"
        )
    ref = store.get_artifact_ref(artifact_id)
    organization_id = str(approval.get("organization_id") or "")
    now_iso = _iso(_now()) or ""
    if (
        ref is None
        or str(ref.get("organization_id") or "") != organization_id
        or ref.get("deleted_at")
        or (str(ref.get("retention_until") or "") and str(ref.get("retention_until")) <= now_iso)
    ):
        raise RecoveryError(
            "restore_impossible",
            "rollback plan artifact is missing, deleted or expired",
            details={"artifact_id": artifact_id},
        )
    try:
        astore = LocalArtifactStore(
            getattr(settings, "artifact_root", None) or "data/artifacts"
        )
        data = astore.read(organization_id, str(ref.get("storage_key") or ""))
    except (ArtifactNotFound, OSError, ValueError) as e:
        raise RecoveryError(
            "restore_impossible", f"rollback plan artifact unreadable: {e}"
        ) from e
    if hashlib.sha256(data).hexdigest() != str(ref.get("sha256") or ""):
        raise RecoveryError(
            "restore_impossible", "rollback plan artifact hash mismatch"
        )
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise RecoveryError(
            "restore_impossible", "rollback plan artifact is not valid JSON"
        ) from e
    if not isinstance(doc, dict):
        raise RecoveryError("restore_impossible", "rollback plan artifact malformed")
    doc_hash = str(doc.get("rollback_plan_hash") or "")
    if doc_hash != plan_hash or plan_hash != str(approval.get("plan_hash") or ""):
        raise RecoveryError(
            "plan_hash_mismatch",
            "rollback plan artifact does not match the approved plan_hash",
        )
    return doc


def _verify_limited_recovery_scope(
    approval: dict[str, Any], plan: dict[str, Any], now_iso: str
) -> None:
    """사전 승인된 제한 복구 범위 검증 (FR-012, UT-023).

    scope_snapshot.limited_recovery가 있으면 그 범위 안에서만 execute를
    허용한다 — 명시된 plan_hash·허용 대상·유효기간이 현재 계획과
    일치해야 한다. 없으면 일반 승인(prepare가 만든 전체 범위 계획)으로
    간주해 추가 제한을 두지 않는다."""
    scope = approval_svc._parse_json_obj(approval.get("scope_snapshot"))
    limited = scope.get("limited_recovery")
    if not isinstance(limited, dict) or not limited:
        return
    bound_hash = str(limited.get("plan_hash") or "")
    approval_hash = str(approval.get("plan_hash") or "")
    if bound_hash and bound_hash != approval_hash:
        raise RecoveryError(
            "approval_invalid",
            "limited recovery scope plan_hash does not match approval",
        )
    valid_until = str(limited.get("valid_until") or "")
    if valid_until and valid_until <= now_iso:
        raise RecoveryError(
            "approval_expired", "limited recovery scope has expired"
        )
    allowed = limited.get("target_ids")
    if isinstance(allowed, list) and allowed:
        plan_targets = {
            str(t.get("target_id") or "") for t in plan.get("targets") or []
        }
        allowed_set = {str(a) for a in allowed}
        if not plan_targets <= allowed_set:
            raise RecoveryError(
                "approval_invalid",
                "rollback plan targets exceed the approved limited scope",
                details={"outside_scope": sorted(plan_targets - allowed_set)},
            )


def _is_restore_target_row(target: dict[str, Any]) -> bool:
    """복원 단계에서 execute가 만든 operation_targets 행 판별 — result
    JSON의 kind='rollback_target' 마커. 원 apply target과 구분해 계획
    대조·결과 분류가 복원 행만 보게 한다. 판정 본체는
    services.operations.is_restore_target_row."""
    return is_restore_target_row(target)


def _restore_targets_by_source(
    targets: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """operation_targets 목록에서 복원 target 행을 source_target_id
    기준으로 색인한다 — result JSON이 str/파싱 실패여도 안전하게
    건너뛴다(복원 행이 아니면 키가 없다)."""
    by_source: dict[str, dict[str, Any]] = {}
    for t in targets:
        res = t.get("result")
        if isinstance(res, str):
            try:
                res = json.loads(res)
            except (TypeError, ValueError):
                res = {}
        if isinstance(res, dict) and res.get("kind") == "rollback_target":
            by_source[str(res.get("source_target_id") or "")] = t
    return by_source


def _plan_targets_current(
    store: Store,
    organization_id: str,
    operation_id: str,
    plan: dict[str, Any],
) -> list[dict[str, Any]]:
    """계획 대상 ↔ 현재 operation_targets 대조 — 계획 후 대상 집합이나
    기대 구성이 바뀌었으면 재prepare를 요구한다(06 §4.1 '변경 대상이나
    복원할 백업이 달라지면 다시 준비·승인'). 복원 target 행은 계획의
    대상이 아니므로 비교에서 제외한다."""
    current = {
        str(t.get("id") or ""): t
        for t in store.list_operation_targets(
            organization_id, operation_id=operation_id, limit=500
        )
        if not _is_restore_target_row(t)
    }
    matched: list[dict[str, Any]] = []
    for entry in plan.get("targets") or []:
        if not isinstance(entry, dict):
            continue
        tid = str(entry.get("target_id") or "")
        row = current.get(tid)
        if row is None:
            raise RecoveryError(
                "plan_hash_mismatch",
                "rollback plan target no longer exists — re-prepare required",
            )
        if str(row.get("expected_configuration_hash") or "") != str(
            entry.get("restore_configuration_hash") or ""
        ):
            raise RecoveryError(
                "plan_hash_mismatch",
                "target expected configuration changed since rollback prepare",
            )
        matched.append(row)
    if {str(t.get("id") or "") for t in matched} != set(current):
        raise RecoveryError(
            "plan_hash_mismatch",
            "operation targets changed since rollback prepare — re-prepare required",
        )
    return matched


def _restore_target_specs(
    plan: dict[str, Any],
    entries: list[dict[str, Any]],
    original: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """복원 전용 operation_targets 행 스펙 — plans 항목(복원 계획의
    target 엔트리)으로부터 생성한다.

    commands의 (connector_id, operation_target_id) UNIQUE 때문에 apply
    command가 있는 원 target에는 복원 command를 발행할 수 없다 — 복원
    단계는 별도 target 행에 기록하고, 원 행의 apply 결과·before/after_ref는
    불변 보존한다. 생성된 행의 before_ref에는 '복원 전 상태 참조'(원
    target의 after_ref, 없으면 계획의 before_ref)를 넣어 복원 evidence
    사슬을 잇고, result에 source_target_id·rollback_plan_hash를 남겨
    복원 행을 식별한다."""
    specs: list[dict[str, Any]] = []
    for entry in entries:
        src = original.get(str(entry.get("target_id") or "")) or {}
        specs.append(
            {
                "machine_id": str(entry.get("machine_id") or ""),
                "client_id": str(entry.get("client_id") or ""),
                "project_id": str(entry.get("project_id") or ""),
                "scope": str(entry.get("scope") or ""),
                "expected_snapshot_id": str(entry.get("expected_snapshot_id") or ""),
                "expected_configuration_hash": str(
                    entry.get("restore_configuration_hash") or ""
                ),
                "status": "pending",
                # 복원 전 상태 = 원 target의 적용 결과 after_ref(없으면
                # 계획의 before_ref) — restore target의 before_ref다.
                "before_ref": str(src.get("after_ref") or entry.get("before_ref") or ""),
                "result": {
                    "kind": "rollback_target",
                    "source_target_id": str(entry.get("target_id") or ""),
                    "rollback_plan_hash": str(plan.get("rollback_plan_hash") or ""),
                },
                # spec 003 fix-diff R1 — 부분 UNIQUE
                # (operation_id, rollback_source_target_id)가 PG 다중
                # 인스턴스의 동시 execute로 같은 원본 target에 복원
                # target이 중복 생성되는 것을 DB 차원에서 차단한다.
                "rollback_source_target_id": str(entry.get("target_id") or ""),
            }
        )
    return specs


def _recheck_rollback_capability(
    store: Store,
    organization_id: str,
    operation: dict[str, Any],
    plan: dict[str, Any],
) -> None:
    """복원 대상별 capability 재검증 — apply의 _recheck_capability와 같은
    규칙(verified_auto+evidence만 허용, FR-005). 승인~execute 사이에
    capability가 회수·만료됐으면 쓰기 전 read-only 단계에서 차단한다
    (spec 003 fix-diff R4 — writegrants의 action-level 재검증보다 강한
    client/version/os/asset_type 조합 판정).

    조합: client=client_installation.provider_family 또는 client_name,
    version=client_version, os=machine.os, asset_type=원 operation의
    asset asset_type, action=원 operation.action — 복원 쓰기도 원래
    변경 작업과 같은 capability 자연키를 요구한다(복원 전용 action
    레코드는 없다)."""
    action = str(operation.get("action") or "")
    version = store.get_asset_version(str(operation.get("asset_version_id") or ""))
    asset = store.get_asset(str((version or {}).get("asset_id") or ""))
    asset_type = str((asset or {}).get("asset_type") or "")
    for entry in plan.get("targets") or []:
        if not isinstance(entry, dict):
            continue
        machine_id = str(entry.get("machine_id") or "")
        machine = store.get_machine(machine_id) if machine_id else None
        client_id = str(entry.get("client_id") or "")
        client = (
            store.get_client_installation(client_id) if client_id else None
        )
        client_family = ""
        client_version = ""
        if client is not None:
            client_family = str(
                client.get("provider_family") or client.get("client_name") or ""
            )
            client_version = str(client.get("client_version") or "")
        allowed, why = capability_allows_write(
            store,
            organization_id,
            client=client_family,
            version=client_version,
            os_name=str((machine or {}).get("os") or ""),
            asset_type=asset_type,
            action=action,
        )
        if not allowed:
            raise RecoveryError(
                "unsupported_capability",
                f"capability check failed for rollback target "
                f"{entry.get('target_id')}: {why}",
                details={
                    "target_id": str(entry.get("target_id") or ""),
                    "reason": why,
                },
            )


def execute_rollback(
    store: Store,
    settings: Any,
    *,
    organization_id: str,
    operation_id: str,
    approval_id: str,
    plan_hash: str,
    expected_version: int,
    actor_id: str = "",
    request_id: str = "",
) -> dict[str, Any]:
    """POST /operations/{id}/rollback mode=execute 본체.

    검증: status=rollback_pending → 승인 purpose=rollback·decision=
    approved·미만료·plan_hash·expected_version 결합 → 복원 계획 artifact
    존재·무결성 → 제한 복구 범위 → 대상·epoch·connector 재검증 → 단일 tx로
    복원 target + command + outbox + 감사 커밋. 모든 검증은 쓰기 전
    read-only — 실패 시 외부 쓰기 0회.

    반환: {"operation","approval","commands","restore_targets",
    "rollback_plan_hash"}. 실패는 RecoveryError."""
    try:
        op = get_operation_or_error(store, organization_id, operation_id)
    except OperationError as e:
        raise RecoveryError(e.reason, str(e)) from e
    if str(op.get("status") or "") != "rollback_pending":
        raise RecoveryError(
            "invalid_state",
            f"rollback execute requires status=rollback_pending, "
            f"got {op.get('status')}",
        )
    approval_id = str(approval_id or "").strip()
    plan_hash = str(plan_hash or "").strip()
    if not approval_id:
        raise RecoveryError("validation_failed", "approval_id is required")
    if not plan_hash:
        raise RecoveryError("validation_failed", "plan_hash is required")

    store.expire_stale_approvals(organization_id=organization_id)
    try:
        approval = approval_svc.get_approval_or_error(
            store, organization_id, approval_id
        )
    except approval_svc.ApprovalError as e:
        raise RecoveryError(e.reason, str(e)) from e
    if str(approval.get("operation_id") or "") != str(op.get("id") or ""):
        raise RecoveryError("approval_invalid", "approval belongs to another operation")
    if str(approval.get("purpose") or "") != "rollback":
        raise RecoveryError(
            "approval_invalid", "approval purpose is not rollback"
        )
    decision = str(approval.get("decision") or "")
    if decision == "expired" or approval_svc.approval_is_expired(approval):
        raise RecoveryError("approval_expired", "rollback approval has expired")
    if decision != "approved":
        raise RecoveryError(
            "approval_invalid",
            f"rollback approval decision is {decision or 'pending'}, not approved",
        )
    if str(approval.get("plan_hash") or "") != plan_hash:
        raise RecoveryError(
            "plan_hash_mismatch",
            "plan_hash does not match the rollback approval",
        )
    try:
        given_version = int(expected_version)
    except (TypeError, ValueError):
        raise RecoveryError(
            "validation_failed", "expected_version must be an integer"
        ) from None
    if given_version != int(approval.get("expected_version") or 0):
        raise RecoveryError(
            "version_conflict",
            "expected_version does not match the rollback approval",
        )
    if int(approval.get("expected_version") or 0) != int(op.get("version") or 0):
        raise RecoveryError(
            "version_conflict",
            "operation version changed since rollback approval",
        )

    # 복원 계획 artifact 로드·무결성 — 만료·삭제·누락·변조는 명시 차단.
    plan = _load_rollback_plan(store, settings, approval, plan_hash)
    # 계획이 현재 운영 복구 세대와 다르면(복원 후 epoch 상승) 재prepare 요구.
    plan_epoch = _parse_epoch(plan.get("recovery_epoch"))
    # 체크 시점에 제어 저장소 재조회 — settings 스냅샷은 복원 후 bump를 놓친다.
    current_epoch = _parse_epoch(epoch_ctl.current_epoch(settings))
    if plan_epoch != current_epoch:
        raise RecoveryError(
            "recovery_epoch_mismatch",
            "rollback plan belongs to a different recovery epoch — "
            "re-prepare required",
        )
    now_iso = _iso(_now()) or ""
    _verify_limited_recovery_scope(approval, plan, now_iso)
    _plan_targets_current(
        store, organization_id, str(op.get("id") or ""), plan
    )
    # 승인~execute 사이 capability 회수·만료 재검증 — 쓰기 전 차단(R4).
    _recheck_rollback_capability(store, organization_id, op, plan)

    # 대상별 connector·scope 재검증 — apply와 같은 규칙(머신 조직·귀속·
    # 활성 connector·recovery_epoch). 실패는 쓰기 전 read-only 차단.
    connectors: dict[str, dict[str, Any]] = {}
    for entry in plan.get("targets") or []:
        if not isinstance(entry, dict):
            continue
        machine_id = str(entry.get("machine_id") or "")
        if machine_id in connectors:
            continue
        connector = _active_connector_for_machine(store, organization_id, machine_id)
        if connector is None:
            raise RecoveryError(
                "connector_revoked",
                "no active connector for rollback target machine",
                details={"machine_id": machine_id},
            )
        conn_epoch = str(connector.get("recovery_epoch") or "").strip()
        if conn_epoch and conn_epoch != str(current_epoch):
            raise RecoveryError(
                "recovery_epoch_mismatch",
                "connector recovery_epoch does not match current epoch",
                details={"machine_id": machine_id},
            )
        connectors[machine_id] = connector

    # ---- 원자 커밋: 복원 target + command + outbox + 감사 ----
    command_ids: list[str] = []
    commands: list[dict[str, Any]] = []
    restore_targets: list[dict[str, Any]] = []
    # BEGIN IMMEDIATE — 복원 target 생성과 command 발행의 read-then-write
    # 경합(동시 execute)을 직렬화한다. PG는 op 행 FOR UPDATE가 같은
    # 직렬화를 제공한다 — tx 첫 문장에서 op를 잠그고 status/version/
    # 승인을 재검증해, 검증~커밋 사이에 cancel·재prepare·승인 번복이
    # 끼어든 stale execute를 차단한다(spec 003 fix-diff R1/R2-b).
    try:
        with store.tx(immediate=True):
            locked_op = store.get_change_operation_for_update(
                str(op.get("id") or "")
            )
            if (
                locked_op is None
                or str(locked_op.get("organization_id") or "") != organization_id
            ):
                raise RecoveryError("not_found", "operation not found")
            if str(locked_op.get("status") or "") != "rollback_pending":
                raise RecoveryError(
                    "invalid_state",
                    "operation left rollback_pending before execute commit",
                )
            if int(locked_op.get("version") or 0) != given_version:
                raise RecoveryError(
                    "version_conflict",
                    "operation version changed during rollback execute",
                )
            # 승인 상태도 잠금 안에서 재판독 — decide·expire와의 경합을
            # 좁힌다(승인 행 자체는 op 잠금과 무관하게 갱신될 수 있으나
            # 문장 시점 스냅샷이 검증~커밋 창을 최소화한다).
            fresh_approval = store.get_approval(approval_id)
            fresh_decision = str((fresh_approval or {}).get("decision") or "")
            if (
                fresh_approval is None
                or fresh_decision != "approved"
                or approval_svc.approval_is_expired(fresh_approval)
                or str((fresh_approval or {}).get("plan_hash") or "") != plan_hash
            ):
                raise RecoveryError(
                    "approval_invalid",
                    "rollback approval is no longer valid at commit time",
                )
            # 복원 target은 '아직 없는' 상태에서만 생성 — 같은 plan의 재실행
            # (응답 유실 후 재시도)은 result.kind='rollback_target'로 기존 행을
            # 찾아 재사용한다. 원 target 행은 건드리지 않는다.
            existing_targets = store.list_operation_targets(
                organization_id,
                operation_id=str(op.get("id") or ""),
                limit=1000,
            )
            restore_by_source = _restore_targets_by_source(existing_targets)
            plan_entries = [
                e for e in (plan.get("targets") or []) if isinstance(e, dict)
            ]
            original_by_id = {
                str(t.get("id") or ""): t for t in existing_targets
            }
            # 부분 UNIQUE(operation_id, rollback_source_target_id) 경합 —
            # 동시 execute가 같은 원본 target의 복원 행을 동시에 INSERT하면
            # 패자는 integrity error를 받는다. 롤백 후 승자의 행을 다시 읽어
            # 재사용 판정으로 수렴시킨다(R1 — 중복 복원 target 0건).
            for _attempt in range(2):
                missing_entries = [
                    e
                    for e in plan_entries
                    if str(e.get("target_id") or "") not in restore_by_source
                ]
                if not missing_entries:
                    break
                specs = _restore_target_specs(plan, missing_entries, original_by_id)
                try:
                    # 중첩 tx = PG savepoint — 부분 UNIQUE 충돌이 바깥
                    # tx 전체를 abort시키지 않고 savepoint까지만 롤백된다.
                    with store.tx():
                        created = store.create_operation_targets(
                            str(op.get("id") or ""), specs
                        )
                except store._integrity_errors:
                    # 승자 커밋을 반영한 최신 target 목록으로 재구성.
                    existing_targets = store.list_operation_targets(
                        organization_id,
                        operation_id=str(op.get("id") or ""),
                        limit=1000,
                    )
                    restore_by_source = _restore_targets_by_source(existing_targets)
                    original_by_id = {
                        str(t.get("id") or ""): t for t in existing_targets
                    }
                    continue
                for t in created:
                    res = t.get("result")
                    if isinstance(res, str):
                        try:
                            res = json.loads(res)
                        except (TypeError, ValueError):
                            res = {}
                    if isinstance(res, dict):
                        restore_by_source[
                            str(res.get("source_target_id") or "")
                        ] = t
                break
            else:
                raise RecoveryError(
                    "invalid_state",
                    "rollback restore targets could not be materialized",
                )
            # plans 대상 순서대로 복원 target을 확정한다.
            restore_targets = [
                restore_by_source[str(e.get("target_id") or "")]
                for e in plan_entries
                if str(e.get("target_id") or "") in restore_by_source
            ]
            if len(restore_targets) != len(plan_entries):
                raise RecoveryError(
                    "invalid_state",
                    "rollback restore targets could not be materialized",
                )

            for rt in restore_targets:
                res = rt.get("result")
                if isinstance(res, str):
                    try:
                        res = json.loads(res)
                    except (TypeError, ValueError):
                        res = {}
                source_target_id = str((res or {}).get("source_target_id") or "")
                plan_entry = next(
                    (
                        e
                        for e in plan_entries
                        if str(e.get("target_id") or "") == source_target_id
                    ),
                    {},
                )
                connector = connectors.get(str(plan_entry.get("machine_id") or ""))
                if connector is None:
                    raise RecoveryError(
                        "connector_revoked",
                        "no active connector for rollback target",
                        details={"target_id": rt.get("id")},
                    )
                # commands UNIQUE는 (connector_id, operation_target_id) —
                # 같은 restore target에 connector만 다른 command를 또 만들
                # 수 있다(재execute·재enroll 경합의 중복 복원 쓰기). 따라서
                # INSERT 전에 target 기준 기존 command를 connector 무관하게
                # 조회해 재사용한다.
                existing_cmd = store.get_command_by_target(
                    organization_id, str(rt.get("id") or "")
                )
                if existing_cmd is not None:
                    cmd = existing_cmd
                else:
                    try:
                        # 중첩 tx = PG savepoint — UNIQUE 충돌이 바깥 tx를
                        # abort시키지 않게 해 아래 재조회가 가능하게 한다.
                        with store.tx():
                            cmd = store.create_command(
                                organization_id=organization_id,
                                operation_target_id=str(rt.get("id") or ""),
                                connector_id=str(connector.get("id") or ""),
                                action=_ROLLBACK_COMMAND_ACTION,
                                payload_hash=plan_hash,
                                authorization_ref=str(approval.get("id") or ""),
                                recovery_epoch=current_epoch,
                                status="queued",
                            )
                    except store._integrity_errors:
                        # 동일 복원 target의 command가 이미 있다 — 재실행 재사용.
                        raced = store.get_command_by_target(
                            organization_id, str(rt.get("id") or "")
                        )
                        if raced is None:
                            raise
                        cmd = raced
                commands.append(cmd)
                command_ids.append(str(cmd.get("id") or ""))

            store.enqueue_outbox(
                str(op.get("id") or ""),
                "operation.rollback_executing",
                organization_id=organization_id,
                payload_ref=json.dumps(
                    {
                        "operation_id": op.get("id"),
                        "approval_id": approval.get("id"),
                        "rollback_plan_hash": plan_hash,
                        "command_ids": command_ids,
                    },
                    ensure_ascii=False,
                ),
            )
            store.audit(
                organization_id,
                "system",
                actor_id or "recovery",
                "operation_rollback_executed",
                {
                    "operation_id": op.get("id"),
                    "approval_id": approval.get("id"),
                    "rollback_plan_hash": plan_hash,
                    "command_ids": command_ids,
                    "restore_target_ids": [
                        str(t.get("id") or "") for t in restore_targets
                    ],
                    "recovery_epoch": current_epoch,
                    "request_id": request_id,
                },
                decision="rollback_pending",
                operation_id=str(op.get("id") or "") or None,
                request_id=request_id,
            )
    except Exception as e:
        if is_lock_contention_error(e):
            # PG deadlock(40P01)·SQLite busy — tx는 롤백됐다. 409로
            # 변환해 재시도에 맡긴다(복원 target·command 미생성).
            raise RecoveryError(
                "version_conflict",
                "concurrent modification deadlock — retry the rollback execute",
            ) from e
        raise
    logger.info(
        "rollback executed op=%s approval=%s commands=%d",
        op.get("id"),
        approval.get("id"),
        len(commands),
    )
    return {
        "operation": op,
        "approval": approval,
        "commands": commands,
        "restore_targets": restore_targets,
        "rollback_plan_hash": plan_hash,
    }
