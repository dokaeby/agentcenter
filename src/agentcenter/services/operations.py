"""변경 계획(operations) 서비스 — planned 생성·스캔 연계 (04 §3·§6, spec US5).

계약 (06_API §4.1, 07_DB §6):
- create_operation(store, *, organization_id, action, asset_version_id,
  expected_snapshot_id, targets, created_by):
  action ∈ {install,remove,enable,disable,disconnect} 외 422.
  expected_snapshot_id 필수 — 조직 스코프의 inventory_snapshots 행이어야
  한다. targets의 machine/client/project/scope를 서버에서 검증한 뒤
  operation_targets를 materialize한다. 각 target의
  expected_configuration_hash는 expected_snapshot의
  configuration_hash를 그대로 결합한다(T051 — 스냅샷이 기대 구성을
  고정하고 계획은 그 해시에 묶인다).
- plan_hash = action·asset_version(content_hash)·expected_snapshot
  (id+configuration_hash)·targets(machine/client/project/scope+
  expected_configuration_hash)·organization·created_by의 정규화 JSON
  SHA-256 — 계획 변경은 새 operation(승인 invalidated 원칙, 07 §6).
  재시도는 parent_operation_id를 가진 새 ID — 기존 행을 덮지 않는다.
- disconnect는 연결 설정 해제로만 계획된다 — 원격 서버 삭제·프로세스
  종료·토큰 폐기를 자동 의미하지 않는다(FR-015). 본 스펙에는 커넥터
  명령 경로가 없으므로 action enum 수용 이상의 의미를 부여하지 않는다.
- request_operation_scan(store, *, organization_id, operation_id):
  planned → scanning CAS 전이 + kind='operation_scan' job 접수(202).
  planned 외 상태에서는 invalid_state — 이미 scanning인 계획의 재스캔은
  중복 job을 만들지 않는다.
- evaluate_operation(store, settings, operation, job_id): scanning 중
  계획의 정책 평가 — 결정적 규칙만 사용(LLM 없음, FR-013).
    1. asset_version의 최신 유효 scan_reports를 재사용하거나
       (content_hash+RULE_SET_VERSION 일치, scan_report_matches — UT-014)
       없으면 scanner.execute_scan으로 새로 검사해 scan_reports에 기록.
    2. is_auto_apply_safe(report) — completed+complete+low만 통과.
       unknown·불완전·failed·timed_out은 절대 안전으로 변환하지 않는다.
    3. capability — action에 대해 support_level='verified_auto'인
       capability_records(조직+전역)가 없으면 deny-by-default로 차단.
       capability 판정의 세부(클라이언트 패밀리·버전 범위·OS 조합)는
       M3 범위 — 여기서는 action 수준 verified_auto 존재만 확인한다
       (spec US5 시나리오 2 "미검증 capability는 거부", constitution II).
  결과 awaiting_approval / blocked — 승인은 M3(approvals 원장 없음).
- 상태 전이는 change_operations.version CAS(update_change_operation_status)
  로만 수행 — 허용 전이 표는 04 §1.1/07 §6.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, NamedTuple

from ..store.db import Store
from ..store.util import _iso, _now
from ..workers.jobs import is_final_attempt
from .rules import RULE_SET_VERSION
from .scanner import (
    execute_scan,
    is_auto_apply_safe,
    scan_report_matches,
)

logger = logging.getLogger("agentcenter.services.operations")

JOB_KIND = "operation_scan"
"""jobs 큐 kind — POST /operations/{id}/scan이 만드는 계획 검사 job.

payload는 jobs 컬럼(resource_id=operation_id, organization_id)에 담긴다
— jobs 테이블에 payload 컬럼이 없으므로 scan_reports.job_id와 달리
operation→job 역참조는 두지 않는다(응답의 job_id가 링크)."""

# 06_API §4.1 — POST /operations action enum. merge_apply는 spec 004
# (merge-proposals) 범위 — merge_proposal_id 필수이며 services.merge_apply가
# proposal 상태·diff kind·차단 limitation을 검증한다.
ACTIONS = frozenset({"install", "remove", "enable", "disable", "disconnect", "merge_apply"})

# 06_API §4.1 — "scope는 어댑터가 검증한 user, project, local, workspace
# 중 허용된 값". 빈 문자열은 미지정(어댑터가 후속 검증)으로 허용한다.
TARGET_SCOPES = frozenset({"user", "project", "local", "workspace"})

# 07_DB §6 / 04 §1.1 — 변경 상태 enum 정본.
OPERATION_STATUSES = frozenset(
    {
        "planned",
        "scanning",
        "awaiting_approval",
        "applying",
        "verifying",
        "completed",
        "blocked",
        "failed",
        "rollback_pending",
        "rolled_back",
        "partial",
        "cancelled",
    }
)

# US5가 실제로 구동하는 전이 — 나머지(applying 이후·승인·복구)는 M3.
_SCANNABLE_FROM = "planned"
_SCANNING_TO = frozenset({"awaiting_approval", "blocked", "failed"})

# 04 §1.1 / FR-002 — 변경 상태 기계의 허용 전이 표.
# planned→scanning→awaiting_approval→applying→verifying→completed가 정상
# 경로이고, 분기는 blocked/failed/cancelled/partial/rollback_pending/
# rolled_back이다. 표에 없는 전이는 invalid_state로 거부한다 —
# completed·rolled_back·cancelled는 종결 상태(재시도는 parent_operation_id를
# 가진 새 operation, 07 §6). rollback_pending→rolled_back 외 복구 분기는
# spec 003 US2 범위지만 허용 전이 자체는 상태 기계 계약에 포함한다.
OPERATION_TRANSITIONS: dict[str, frozenset[str]] = {
    "planned": frozenset({"scanning", "blocked", "cancelled"}),
    "scanning": frozenset({"awaiting_approval", "blocked", "failed", "cancelled"}),
    "awaiting_approval": frozenset({"applying", "blocked", "cancelled"}),
    # applying/verifying의 cancelled·rollback_pending은 US2 cancel이
    # '쓰기 0건이 증명된' 경우에만 cancelled를, 쓰기 증거가 있으나 결과가
    # 불명확한 경우에만 rollback_pending을 선택한다 — transition 표는
    # 허용 가능성만 열어두고 evidence 판정은 cancel_operation이 수행한다
    # (FR-010: 쓰기 후 cancelled 은폐 금지).
    "applying": frozenset(
        {"verifying", "partial", "failed", "blocked", "cancelled", "rollback_pending"}
    ),
    "verifying": frozenset(
        {"completed", "partial", "failed", "blocked", "cancelled", "rollback_pending"}
    ),
    "completed": frozenset(),
    "blocked": frozenset(),
    # failed는 적용 경로의 종결이지만 복구(rollback prepare)가 failed→
    # rollback_pending을 요구한다(06 §4.1, spec US2 AC-3).
    "failed": frozenset({"rollback_pending"}),
    "partial": frozenset({"rollback_pending"}),
    "rollback_pending": frozenset({"rolled_back", "failed", "partial"}),
    "rolled_back": frozenset(),
    "cancelled": frozenset(),
}

_MAX_TARGETS = 200
_SCAN_REPORT_SCAN_LIMIT = 50


class OperationError(Exception):
    """operations 도메인 실패 — reason이 호출부의 오류 분류·로그 코드다.

    reason: validation_failed | not_found | invalid_state |
    version_conflict"""

    def __init__(self, reason: str, message: str = "") -> None:
        self.reason = reason
        super().__init__(message or reason)


def is_lock_contention_error(exc: BaseException) -> bool:
    """재시도 가능한 잠금 경합 예외 판정 — PG deadlock(40P01)·SQLite busy.

    멀티 인스턴스 PG에서 행 잠금 순서가 얽혀 deadlock이 나면 트랜잭션은
    전체 롤백된다 — 도메인 오류로 변환해 409(재시도 가능)로 수렴시킨다.
    sqlstate는 psycopg 예외의 속성, SQLite는 메시지로 판정한다."""
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate == "40P01":
        return True
    text = str(exc).lower()
    return "deadlock" in text or "database is locked" in text


# ---------------------------------------------------------------------------
# 계획 생성 — 검증·plan_hash·target materialization
# ---------------------------------------------------------------------------


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_plan_hash(
    *,
    organization_id: str,
    action: str,
    asset_version_id: str,
    content_hash: str,
    expected_snapshot_id: str,
    configuration_hash: str,
    created_by: str,
    targets: list[dict[str, Any]],
    merge: dict[str, Any] | None = None,
) -> str:
    """plan_hash — 대상·권한·해시·scope 결합의 결정적 해시.

    승인 원장(M3)이 plan_hash로 계획을 결합하므로 동일 입력은 항상 같은
    해시여야 하고, 대상·구성 해시·행위자 중 하나라도 바뀌면 달라져야
    한다(07 §6 "승인은 계획 해시뿐 아니라 대상·권한·적용 범위·asset
    hash·예상 구성을 포함"). merge_apply는 merge 인자(services.merge_apply.
    merge_plan_binding 결과 — proposal_id·revision·candidate hash)를 함께
    결합해 PATCH로 revision이 오른 계획이 옛 승인에 재사용되지 않게 한다
    (spec 004 UT-031)."""
    canonical_targets = sorted(
        (
            {
                "machine_id": str(t.get("machine_id") or ""),
                "client_id": str(t.get("client_id") or ""),
                "project_id": str(t.get("project_id") or ""),
                "scope": str(t.get("scope") or ""),
                "expected_snapshot_id": str(t.get("expected_snapshot_id") or ""),
                "expected_configuration_hash": str(t.get("expected_configuration_hash") or ""),
            }
            for t in targets
        ),
        key=_canonical,
    )
    payload: dict[str, Any] = {
        "action": action,
        "asset_version_id": asset_version_id,
        "configuration_hash": configuration_hash,
        "content_hash": content_hash,
        "created_by": created_by,
        "expected_snapshot_id": expected_snapshot_id,
        "organization_id": organization_id,
        "targets": canonical_targets,
    }
    if merge:
        payload["merge_proposal"] = dict(merge)
    return _sha256_hex(_canonical(payload))


def _require_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OperationError("validation_failed", f"{field} is required")
    return value.strip()


def _resolve_asset_version(
    store: Store, organization_id: str, asset_version_id: str
) -> dict[str, Any]:
    """asset_version 존재 + 소속 조직 판정 — 교차 조직은 not_found로
    존재를 숨긴다(scans.py와 동일 규칙: asset_versions는 조직 컬럼이
    없어 소속 asset.organization_id로 판정)."""
    version = store.get_asset_version(asset_version_id)
    if version is None:
        raise OperationError("not_found", "asset version not found")
    asset = store.get_asset(str(version.get("asset_id") or ""))
    asset_org = str((asset or {}).get("organization_id") or "")
    if asset is None or asset_org not in ("", organization_id):
        # 공개 카탈로그 자산(org='')은 어느 조직의 계획 대상도 될 수 있다 —
        # GET /assets 노출·inventory 스냅샷 매핑과 같은 규칙. 그 외 조직
        # 자산은 존재를 숨기기 위해 not_found(교차 조직 404).
        raise OperationError("not_found", "asset version not found")
    return version


def _resolve_snapshot(store: Store, organization_id: str, snapshot_id: str) -> dict[str, Any]:
    snap = store.get_inventory_snapshot(snapshot_id)
    if snap is None or str(snap.get("organization_id") or "") != organization_id:
        raise OperationError("not_found", "inventory snapshot not found")
    return snap


def _resolve_target(
    store: Store,
    organization_id: str,
    raw: Any,
    *,
    expected_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """targets[] 1건 검증·materialize — operation_targets 행 필드 반환."""
    if not isinstance(raw, dict):
        raise OperationError("validation_failed", "each target must be an object")
    machine_id = _require_str(raw.get("machine_id"), "targets[].machine_id")
    machine = store.get_machine(machine_id)
    if machine is None or str(machine.get("organization_id") or "") != organization_id:
        raise OperationError("not_found", "target machine not found")

    client_id = ""
    raw_client = raw.get("client_id")
    if raw_client is not None and str(raw_client).strip():
        client_id = str(raw_client).strip()
        client = store.get_client_installation(client_id)
        if client is None or str(client.get("organization_id") or "") != organization_id:
            raise OperationError("not_found", "target client not found")
        # 클라이언트 설치는 특정 머신에 귀속 — 다른 머신의 대상을 가리키는
        # 조합은 계획 오류다.
        if str(client.get("machine_id") or "") != machine_id:
            raise OperationError("validation_failed", "client_id does not belong to machine_id")

    project_id = ""
    raw_project = raw.get("project_id")
    if raw_project is not None and str(raw_project).strip():
        project_id = str(raw_project).strip()
        project = store.get_project(project_id)
        if (
            project is None
            or str(project.get("organization_id") or "") != organization_id
            or str(project.get("status") or "") != "active"
        ):
            raise OperationError("not_found", "target project not found")

    scope = ""
    raw_scope = raw.get("scope")
    if raw_scope is not None and str(raw_scope).strip():
        scope = str(raw_scope).strip()
        if scope not in TARGET_SCOPES:
            raise OperationError(
                "validation_failed",
                f"scope must be one of {sorted(TARGET_SCOPES)}",
            )
    # project scope는 대상 프로젝트가 있어야 의미가 있다(06 §4.1 —
    # scope는 capability 계약으로 검증되는 어댑터 검증 값).
    if scope == "project" and not project_id:
        raise OperationError("validation_failed", "project scope requires project_id")

    return {
        "machine_id": machine_id,
        "client_id": client_id,
        "project_id": project_id,
        "scope": scope,
        "expected_snapshot_id": str(expected_snapshot.get("id") or ""),
        "expected_configuration_hash": str(expected_snapshot.get("configuration_hash") or ""),
        "status": "pending",
    }


def create_operation(
    store: Store,
    *,
    organization_id: str,
    action: str,
    asset_version_id: str,
    expected_snapshot_id: str,
    targets: Any,
    created_by: str,
    merge_proposal_id: str = "",
    parent_operation_id: str = "",
) -> dict[str, Any]:
    """POST /operations 본체 — 검증→plan_hash→planned operation+targets.

    반환: {"operation": change_operations 행, "targets": operation_targets
    행 목록}. 실패는 OperationError."""
    action = str(action or "").strip()
    if action not in ACTIONS:
        raise OperationError(
            "validation_failed",
            f"action must be one of {sorted(ACTIONS)}",
        )
    version = _resolve_asset_version(
        store, organization_id, _require_str(asset_version_id, "asset_version_id")
    )
    snapshot = _resolve_snapshot(
        store,
        organization_id,
        _require_str(expected_snapshot_id, "expected_snapshot_id"),
    )
    if not isinstance(targets, list) or not targets:
        raise OperationError("validation_failed", "targets must be a non-empty list")
    if len(targets) > _MAX_TARGETS:
        raise OperationError("validation_failed", f"targets exceeds {_MAX_TARGETS}")

    materialized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in targets:
        entry = _resolve_target(store, organization_id, raw, expected_snapshot=snapshot)
        # 동일 대상 중복은 한 행으로 접는다 — 부분 적용·명령 발행이 같은
        # 대상을 두 번 치지 않도록 계획 단계에서 정규화한다.
        key = _canonical(
            {
                "machine_id": entry["machine_id"],
                "client_id": entry["client_id"],
                "project_id": entry["project_id"],
                "scope": entry["scope"],
            }
        )
        if key in seen:
            continue
        seen.add(key)
        materialized.append(entry)

    # merge_apply — proposal 검증(ready·candidate 일치·diff kind·차단
    # limitation·원본 드리프트·공유 의존성) 후 plan_hash에 proposal
    # revision·후보 해시를 결합한다(spec 004 US3). 다른 action에
    # merge_proposal_id가 붙으면 거부 — 결합 필드가 해시에 반영되지 않는
    # 채 원장만 연결되는 것을 막는다.
    merge_binding: dict[str, Any] | None = None
    if action == "merge_apply":
        from . import merge_apply as merge_apply_svc  # 지연 import — 순환 방지

        if not str(merge_proposal_id or "").strip():
            raise OperationError(
                "validation_failed", "merge_apply requires merge_proposal_id"
            )
        covered = {str(t.get("machine_id") or "") for t in materialized}
        proposal = merge_apply_svc.validate_merge_apply(
            store,
            organization_id=organization_id,
            merge_proposal_id=str(merge_proposal_id),
            asset_version_id=str(version.get("id") or ""),
            expected_snapshot_id=str(snapshot.get("id") or ""),
            covered_machine_ids=covered,
        )
        merge_binding = merge_apply_svc.merge_plan_binding(store, proposal)
    elif str(merge_proposal_id or "").strip():
        raise OperationError(
            "validation_failed",
            "merge_proposal_id is only valid with action=merge_apply",
        )

    plan_hash = compute_plan_hash(
        organization_id=organization_id,
        action=action,
        asset_version_id=str(version.get("id") or ""),
        content_hash=str(version.get("content_hash") or ""),
        expected_snapshot_id=str(snapshot.get("id") or ""),
        configuration_hash=str(snapshot.get("configuration_hash") or ""),
        created_by=created_by,
        targets=materialized,
        merge=merge_binding,
    )
    # operation 행과 targets는 하나의 tx — targets 삽입이 중간에 실패하면
    # target 없는 planned operation이 남아 scan·승인까지 도달할 수 있다.
    with store.tx():
        operation = store.create_change_operation(
            organization_id=organization_id,
            action=action,
            asset_version_id=str(version.get("id") or ""),
            merge_proposal_id=str(merge_proposal_id or "")[:200],
            parent_operation_id=str(parent_operation_id or "")[:64],
            plan_hash=plan_hash,
            created_by=created_by,
        )
        target_rows = store.create_operation_targets(str(operation["id"]), materialized)
    return {"operation": operation, "targets": target_rows}


# ---------------------------------------------------------------------------
# 스캔 접수·정책 평가
# ---------------------------------------------------------------------------


def get_operation_or_error(store: Store, organization_id: str, operation_id: str) -> dict[str, Any]:
    """조직 스코프 operation 조회 — 없거나 다른 조직이면 not_found."""
    op = store.get_change_operation(operation_id)
    if op is None or str(op.get("organization_id") or "") != organization_id:
        raise OperationError("not_found", "operation not found")
    return op


def request_scan(store: Store, *, organization_id: str, operation_id: str) -> dict[str, Any]:
    """POST /operations/{id}/scan — planned→scanning CAS + job 접수.

    반환: {"operation": 갱신된 행, "job": jobs 행}."""
    op = get_operation_or_error(store, organization_id, operation_id)
    if str(op.get("status") or "") != _SCANNABLE_FROM:
        raise OperationError(
            "invalid_state",
            f"operation scan requires status=planned, got {op.get('status')}",
        )
    # 상태 전이 CAS와 job 생성은 하나의 tx — CAS만 커밋되고 job 생성이
    # 실패하면 operation이 scanning에 갇혀 재시도도 409가 된다
    # (request_scan은 status==planned만 받는다). 내부 tx()는 savepoint
    # 중첩이라 update_change_operation_status의 자체 tx와 합쳐진다.
    with store.tx():
        updated = store.update_change_operation_status(
            operation_id,
            expected_version=int(op.get("version") or 0),
            status="scanning",
        )
        if updated is None:
            raise OperationError("version_conflict", "operation was modified concurrently")
        # DEFER: 조직별 동시 스캔 job 수 제한(레이트 리밋)은 스펙 결정이
        # 필요해 보류 — job 생성 지점에 주석만 남긴다(리뷰 지적).
        job = store.create_job(
            JOB_KIND,
            organization_id=organization_id,
            resource_id=operation_id,
        )
    return {"operation": updated, "job": job}


def _latest_matching_scan_report(
    store: Store, organization_id: str, version: dict[str, Any]
) -> dict[str, Any] | None:
    """content_hash·rule_version이 현재 입력과 결합된 최신 완료 스캔.

    scan_report_matches가 status=completed도 요구하므로 queued/running/
    failed/timed_out 행은 재사용 후보가 아니다 — 목록은 최신순이라 첫
    매치가 최신 유효 결과다(UT-014: 해시·규칙이 다르면 재사용 금지)."""
    content_hash = str(version.get("content_hash") or "")
    for row in store.list_scan_reports(
        organization_id,
        asset_version_id=str(version.get("id") or ""),
        limit=_SCAN_REPORT_SCAN_LIMIT,
    ):
        if scan_report_matches(row, content_hash=content_hash, rule_version=RULE_SET_VERSION):
            return row
    return None


def _run_asset_scan(
    store: Store,
    settings: Any,
    *,
    organization_id: str,
    version: dict[str, Any],
    job_id: str,
) -> dict[str, Any]:
    """스캔 실행 → scan_reports 기록 — 실패도 행으로 보존(04 §6).

    execute_scan의 도메인 실패(failed/timed_out)는 ScanOutcomeData로
    돌아오므로 그대로 기록한다. 예상 못한 예외는 failed 보고서로 남기고
    blocked 평가로 수렴시킨다 — 스캔 인프라 오류가 계획을 scanning에
    영구 방치하지 않게 한다."""
    try:
        outcome = execute_scan(store, settings, organization_id=organization_id, version=version)
    except Exception:
        logger.exception(
            "operation scan asset scan failed org=%s version=%s",
            organization_id,
            version.get("id"),
        )
        report = store.create_scan_report(
            organization_id=organization_id,
            asset_version_id=str(version.get("id") or ""),
            content_hash=str(version.get("content_hash") or ""),
            rule_version=RULE_SET_VERSION,
            status="failed",
            risk="unknown",
            completeness="unknown",
            job_id=job_id,
        )
        return report
    report = store.create_scan_report(
        organization_id=organization_id,
        asset_version_id=str(version.get("id") or ""),
        content_hash=str(version.get("content_hash") or ""),
        rule_version=RULE_SET_VERSION,
        status=outcome.status,
        risk=outcome.risk,
        completeness=outcome.completeness,
        findings=outcome.findings,
        uninspected=outcome.uninspected,
        job_id=job_id,
    )
    return report


def _capability_verified(store: Store, organization_id: str, action: str) -> bool:
    """action 수준 verified_auto capability 존재 여부 — deny-by-default.

    조직 레코드가 전역을 덮어쓰는 것은 list_capability_records의 계약.
    세부 매칭(client_family·version_range·os·asset_type)은 M3 capability
    평가 범위 — US5는 '검증된 자동 변경 능력이 전혀 없음'을 차단한다."""
    for rec in store.list_capability_records(
        organization_id=organization_id,
        action=action,
        include_global=True,
    ):
        # support_level='verified_auto'만으로는 부족 — 검증 근거
        # (verified_at)가 기록된 레코드만 자동 변경 가능으로 인정한다
        # (deny-by-default, constitution II). upsert_capability_record는
        # verified=True일 때만 verified_at을 채운다.
        if (
            str(rec.get("support_level") or "") == "verified_auto"
            and str(rec.get("verified_at") or "").strip()
        ):
            return True
    return False


def evaluate_operation(
    store: Store,
    settings: Any,
    operation: dict[str, Any],
    *,
    job_id: str = "",
) -> dict[str, Any]:
    """scanning 계획의 정책 평가 — awaiting_approval / blocked 결정.

    반환: {"status", "reasons", "scan_report_id"}. 스캔이 실패·미완전·
    고위험이거나 검증된 capability가 없으면 blocked — 어떤 경로도
    unknown/failed/timed_out을 안전으로 변환하지 않는다(04 §6, UT-013)."""
    organization_id = str(operation.get("organization_id") or "")
    action = str(operation.get("action") or "")
    version_id = str(operation.get("asset_version_id") or "")
    reasons: list[str] = []

    version = store.get_asset_version(version_id)
    if version is None:
        return {
            "status": "failed",
            "reasons": ["asset_version_missing"],
            "scan_report_id": "",
        }

    report = _latest_matching_scan_report(store, organization_id, version)
    if report is None:
        report = _run_asset_scan(
            store,
            settings,
            organization_id=organization_id,
            version=version,
            job_id=job_id,
        )
    report_id = str(report.get("id") or "")

    scan_safe = is_auto_apply_safe(report)
    if not scan_safe:
        reasons.append(
            "scan_not_safe:"
            f"status={report.get('status')},risk={report.get('risk')},"
            f"completeness={report.get('completeness')}"
        )
    capability_ok = _capability_verified(store, organization_id, action)
    if not capability_ok:
        reasons.append("capability_unverified")

    status = "awaiting_approval" if (scan_safe and capability_ok) else "blocked"
    return {"status": status, "reasons": reasons, "scan_report_id": report_id}


def finalize_operation_scan(
    store: Store,
    settings: Any,
    operation: dict[str, Any],
    *,
    job_id: str = "",
) -> dict[str, Any]:
    """scanning → awaiting_approval|blocked|failed CAS 전이 + 감사.

    이미 scanning이 아니면(취소·중복 처리) 평가 없이 현재 행을 반환한다.
    CAS 실패(동시 전이) 시 최신 행을 다시 읽어 결과를 반환한다."""
    if str(operation.get("status") or "") != "scanning":
        return operation
    result = evaluate_operation(store, settings, operation, job_id=job_id)
    status = str(result["status"])
    if status not in _SCANNING_TO:
        # 평가 계약 위반 시 fail-closed — 임의 상태를 쓰지 않는다.
        status = "blocked"
    updated = store.update_change_operation_status(
        str(operation["id"]),
        expected_version=int(operation.get("version") or 0),
        status=status,
    )
    if updated is None:
        fresh = store.get_change_operation(str(operation["id"]))
        if fresh is not None:
            return fresh
        return operation
    store.audit(
        str(operation.get("organization_id") or ""),
        "system",
        # actor_id는 행위 주체 식별자 — 이 평가는 operation_scan job을
        # 실행한 워커이므로 job id를 남긴다(없으면 worker 식별).
        f"job:{job_id}" if job_id else "worker",
        "operation_scan_evaluated",
        {
            "operation_id": operation.get("id"),
            "job_id": job_id,
            "scan_report_id": result.get("scan_report_id") or "",
            "reasons": result.get("reasons") or [],
        },
        decision=status,
        reason=";".join(result.get("reasons") or []),
        operation_id=str(operation.get("id") or "") or None,
    )
    return updated


# ---------------------------------------------------------------------------
# 상태 전이 헬퍼 — spec 003 US1 apply 경로와 US2 복구가 공용으로 사용
# ---------------------------------------------------------------------------


def transition_operation(
    store: Store,
    operation: dict[str, Any],
    to_status: str,
    *,
    audit_action: str = "",
    actor_type: str = "system",
    actor_id: str = "",
    decision: str = "",
    reason: str = "",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """OPERATION_TRANSITIONS 허용 표 + version CAS 상태 전이.

    - 현재 상태가 표에 없거나 to_status가 허용 집합 밖이면
      OperationError("invalid_state") — 임의 상태 기록을 차단한다.
    - CAS는 store.update_change_operation_status(expected_version=현재
      version) — 동시 전이는 version_conflict로 실패한다.
    - 같은 상태로의 전이는 버전 증가 없이 현재 행을 그대로 반환한다
      (멱등 재진입 — 호출부가 중복 처리를 결정).
    - audit_action이 주어지면 전이와 같은 흐름에서 store.audit를 남긴다
      (별도 tx — 감사 실패가 전이를 되돌리지는 않되, 호출부는 audit을
      전이 전에 기록하고 싶으면 직접 store.audit를 사용할 것)."""
    current = str(operation.get("status") or "")
    target = str(to_status or "")
    if target == current:
        return operation
    if target not in OPERATION_TRANSITIONS.get(current, frozenset()):
        raise OperationError(
            "invalid_state",
            f"operation transition {current} -> {target} is not allowed",
        )
    updated = store.update_change_operation_status(
        str(operation.get("id") or ""),
        expected_version=int(operation.get("version") or 0),
        status=target,
    )
    if updated is None:
        raise OperationError("version_conflict", "operation was modified concurrently")
    if audit_action:
        store.audit(
            str(updated.get("organization_id") or operation.get("organization_id") or ""),
            actor_type,
            actor_id,
            audit_action,
            {
                "operation_id": updated.get("id"),
                "from_status": current,
                "to_status": target,
                "plan_hash": updated.get("plan_hash") or "",
                **(details or {}),
            },
            decision=decision or target,
            reason=reason,
            operation_id=str(updated.get("id") or "") or None,
        )
    return updated


def try_transition_operation(
    store: Store,
    operation: dict[str, Any],
    to_status: str,
    **kwargs: Any,
) -> dict[str, Any] | None:
    """transition_operation의 비차단 변형 — 허용되지 않은 전이·CAS 충돌이면
    None을 반환하고 원래 행을 유지한다. apply 실패 경로처럼 '전이 가능하면
    blocked로 내리고, 아니면 현 상태 유지'가 필요한 곳에서 사용한다."""
    try:
        return transition_operation(store, operation, to_status, **kwargs)
    except OperationError:
        return None


# ---------------------------------------------------------------------------
# US2 — 취소 분류·재시도 (FR-010, spec US2 AC-1/2/7)
# ---------------------------------------------------------------------------

# 쓰기 전 단계 — cancel은 곧바로 cancelled가 될 수 있다.
_PRE_WRITE_STATUSES = frozenset({"planned", "scanning", "awaiting_approval"})
# 쓰기 가능 단계 — cancel은 증거 기반 분류가 필요하다.
_WRITE_PHASE_STATUSES = frozenset({"applying", "verifying"})
# operation_targets.status 중 '결과가 기록된' 분류 — _TARGET_REPORTED와
# 같은 어휘(results.py와 동기화).
_TARGET_REPORTED = frozenset({"succeeded", "failed", "unverified"})
# 재시도 가능한 종결·중단 상태 — completed·rolled_back·cancelled?
# cancelled도 재시도 대상이다(사용자가 다시 시도하는 정상 경로).
_RETRYABLE_STATUSES = frozenset({"failed", "partial", "cancelled", "blocked"})


def is_restore_target_row(target: dict[str, Any]) -> bool:
    """복원 단계에서 execute가 만든 operation_targets 행 판별 — result
    JSON의 kind='rollback_target' 마커. 원 apply target과 구분해 계획
    대조·결과 분류가 복원 행만 보게 한다(recovery·results 공용)."""
    res = target.get("result")
    if isinstance(res, str):
        try:
            res = json.loads(res)
        except (TypeError, ValueError):
            return False
    return isinstance(res, dict) and res.get("kind") == "rollback_target"


def operation_covered_machine_ids(
    store: Store, organization_id: str, operation_id: str
) -> set[str]:
    """operation의 모든 target 머신 — 공유 의존성 판정에서 '이번에 함께
    처리되는 머신'을 제외하기 위한 집합. 복원 target 행은 원 apply
    대상의 머신과 같으므로 포함해도 무해하지만, 판정 일관성을 위해
    apply target만 센다."""
    covered: set[str] = set()
    for t in store.list_operation_targets(
        organization_id, operation_id=operation_id, limit=500
    ):
        if is_restore_target_row(t):
            continue
        mid = str(t.get("machine_id") or "")
        if mid:
            covered.add(mid)
    return covered


def shared_dependency_survivors(
    store: Store,
    organization_id: str,
    operation: dict[str, Any],
    covered_machine_ids: set[str],
) -> list[str]:
    """remove/disconnect 대상 자산의 공유 의존성 잔존 머신 목록.

    operation의 asset_version_id가 같은 operation 대상 머신 집합 밖의
    머신 최신 설치 목록에 남아 있으면 그 머신 id를 반환한다 — 비어
    있지 않으면 '잔존 공유 의존성 있는 삭제'로 쓰기·grant·결과 반영
    경로가 공유 의존성 검사를 공유한다(FR-016, IT-020).
    '현재 설치' 해석은 services.inventory.current_inventory_items의
    머신별 최신 스냅샷 규칙을 재사용한다."""
    asset_version_id = str(operation.get("asset_version_id") or "")
    if not asset_version_id:
        return []
    from .inventory import current_inventory_items

    survivors: list[str] = []
    for item in current_inventory_items(store, organization_id):
        if str(item.get("asset_version_id") or "") != asset_version_id:
            continue
        machine_id = str(item.get("machine_id") or "")
        if machine_id and machine_id not in covered_machine_ids:
            survivors.append(machine_id)
    return survivors


def _operation_commands(
    store: Store, organization_id: str, targets: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """operation 대상별 최신 command 행 — (connector_id,target) UNIQUE라
    대상당 최대 1행이 apply 경로의 계약이다."""
    commands: list[dict[str, Any]] = []
    for t in targets:
        cmd = store.get_command_by_target(organization_id, str(t.get("id") or ""))
        if cmd is not None:
            commands.append(cmd)
    return commands


def _has_write_evidence(
    store: Store,
    organization_id: str,
    targets: list[dict[str, Any]],
    commands: list[dict[str, Any]],
) -> bool:
    """'쓰기 0건' 반증 — 하나라도 있으면 cancelled로 분류할 수 없다.

    증거: ① 결과가 기록된 target(succeeded/failed/unverified) ② 완료된
    command ③ 발급된 write grant(command_write_authorizations 행 존재).
    queued/running command 자체는 쓰기 증거가 아니다 — claim·grant 없이는
    커넥터가 authorize-write를 통과할 수 없다(17 §4의 잔여 경합 창은
    grant 발급 이후 물리 쓰기 구간 — 별도 문서화된 한계)."""
    for t in targets:
        if str(t.get("status") or "") in _TARGET_REPORTED:
            return True
    for cmd in commands:
        if str(cmd.get("status") or "") == "completed":
            return True
        grants = store.list_for_command(
            organization_id, str(cmd.get("id") or ""), limit=500
        )
        if grants:
            return True
    return False


class _InflightCancelResult(NamedTuple):
    """_cancel_inflight_commands 결과 — 취소 집계 + CAS 성패 명세.

    reclaimed_ids: 이번 tx에서 queued→cancelled 또는 running→cancelled
    CAS가 실제 성공한 command id — 이 집합의 grant만 revoke 대상이다
    (CAS 실패 command는 재claim됐거나 이미 종료 — 새 fence의 grant를
    건드리면 안 된다).
    cas_failed_ids: 읽은 시점엔 queued/running이었으나 CAS가 실패한
    command id — 그 사이 commit된 results·재claim이 있다는 뜻이므로
    호출부는 증거를 재조회해 fail-closed로 분류해야 한다."""

    cancelled: int
    reclaimed_ids: frozenset[str]
    cas_failed_ids: frozenset[str]


def _cancel_inflight_commands(
    store: Store,
    *,
    organization_id: str,
    commands: list[dict[str, Any]],
    actor_id: str,
    reason: str,
) -> _InflightCancelResult:
    """미완료 command 회수 — queued는 직접 cancelled, running은 현재
    fencing_token CAS로 cancelled. 종료된 command는 건드리지 않는다
    (terminal 기록 불변)."""
    cancelled = 0
    reclaimed: set[str] = set()
    cas_failed: set[str] = set()
    now_iso = _iso(_now()) or ""
    for cmd in commands:
        status = str(cmd.get("status") or "")
        cid = str(cmd.get("id") or "")
        if status == "queued":
            with store.tx():
                cur = store._conn.execute(
                    "UPDATE commands SET status='cancelled', updated_at=?"
                    " WHERE id=? AND status='queued'",
                    (now_iso, cid),
                )
            if int(getattr(cur, "rowcount", 0) or 0) > 0:
                cancelled += 1
                reclaimed.add(cid)
            else:
                # 읽기~CAS 사이 상태 변화(claim·종료 커밋) — 증거 재조회 대상.
                cas_failed.add(cid)
        elif status == "running":
            # finish_command의 fence CAS — 그 사이 재claim됐거나 이미
            # 종료됐으면 실패한다. 실패를 집계하지 않으면 stale 증거로
            # cancelled가 커밋될 수 있다(C1).
            if store.finish_command(
                cid,
                fencing_token=int(cmd.get("fencing_token") or 0),
                status="cancelled",
            ):
                cancelled += 1
                reclaimed.add(cid)
            else:
                cas_failed.add(cid)
    # 회수에 성공한 command의 미소비 grant만 폐기 — command가 cancelled라
    # authorize-write는 어차피 stale_fence로 거부되지만 원장 상태를
    # revoked로 맞춰 '발급됐지만 쓰기 불가'를 명시한다. CAS 실패 command의
    # grant는 건드리지 않는다 — 재claim된 새 fence의 정상 grant를 revoked로
    # 만들면 안 된다(H1).
    for cid in reclaimed:
        store.revoke_unfinished_write_authorizations(organization_id, cid)
    if cancelled or actor_id:
        logger.info(
            "operation cancel reclaimed %d in-flight commands actor=%s reason=%s",
            cancelled,
            actor_id,
            reason,
        )
    return _InflightCancelResult(
        cancelled=cancelled,
        reclaimed_ids=frozenset(reclaimed),
        cas_failed_ids=frozenset(cas_failed),
    )


def _classify_post_write_cancel(
    targets: list[dict[str, Any]],
) -> str:
    """쓰기 증거가 있는 cancel의 목표 상태 — cancelled는 절대 반환하지
    않는다(FR-010: 쓰기 후 cancelled 은폐 금지).

    - 결과 미기록 target만 남은 경우( grant 발급 후 결과 없음) →
      rollback_pending — 쓰기 여부가 불명확하므로 복구 판단이 필요.
    - 전원 보고 + 전원 실패/미검증 → failed.
    - 그 외(일부 성공·일부 실패·일부 미실행 혼합) → partial."""
    if not targets:
        return "rollback_pending"
    reported = [t for t in targets if str(t.get("status") or "") in _TARGET_REPORTED]
    if not reported:
        return "rollback_pending"
    if len(reported) == len(targets) and all(
        str(t.get("status") or "") in ("failed", "unverified") for t in reported
    ):
        return "failed"
    return "partial"


def cancel_operation(
    store: Store,
    *,
    organization_id: str,
    operation_id: str,
    actor_id: str = "",
    request_id: str = "",
) -> dict[str, Any]:
    """POST /operations/{id}/cancel 본체 (FR-010, 06 §4.1).

    - planned/scanning/awaiting_approval → cancelled + 미발행 command 회수
      + 미종결 승인 invalidated.
    - applying/verifying → 쓰기 증거가 0이면 cancelled, 있으면
      partial/failed/rollback_pending으로 분류 — 어떤 경로도 쓰기 후
      상태를 cancelled로 기록하지 않는다.
    - 그 외 상태(completed/blocked/failed/partial/rollback_pending/
      rolled_back/cancelled)는 invalid_state — 종결·복구 진행 중 작업의
      재취소는 의미가 없다.

    반환: {"operation", "classification", "commands_cancelled"}."""
    op = get_operation_or_error(store, organization_id, operation_id)
    status = str(op.get("status") or "")
    targets = store.list_operation_targets(
        organization_id, operation_id=str(op.get("id") or ""), limit=500
    )
    commands = _operation_commands(store, organization_id, targets)

    if status in _PRE_WRITE_STATUSES:
        n = _cancel_inflight_commands(
            store,
            organization_id=organization_id,
            commands=commands,
            actor_id=actor_id,
            reason="pre_write_cancel",
        ).cancelled
        # 승인 원장도 정리 — cancelled 작업의 pending/approved 승인이
        # 나중에 다른 경로로 쓰기에 쓰이지 않게 한다(승인 CAS는
        # decision='pending' 조건이라 동시 결정과 직렬화된다).
        from . import approvals as approval_svc  # 지연 import — 순환 방지

        approval_svc.invalidate_approvals_for_operation(
            store,
            organization_id=organization_id,
            operation_id=str(op.get("id") or ""),
            actor_id=actor_id or "cancel",
        )
        updated = transition_operation(
            store,
            op,
            "cancelled",
            audit_action="operation_cancelled",
            actor_type="user",
            actor_id=actor_id or "operator",
            reason="pre_write_cancel",
            details={
                "commands_cancelled": n,
                "request_id": request_id,
            },
        )
        return {
            "operation": updated,
            "classification": "cancelled",
            "commands_cancelled": n,
        }

    if status in _WRITE_PHASE_STATUSES:
        # 증거 스냅샷·command 회수·상태 전이를 하나의 즉시 tx로 묶는다 —
        # 읽기와 cancelled CAS 사이에 커밋된 results가 'cancelled인데
        # target succeeded' 모순을 만들지 않게 tx 안에서 대상을 다시
        # 읽고 분류한다(BEGIN IMMEDIATE로 writers를 직렬화).
        # 잠금 순서는 command→grant→operation — results.submit_results의
        # tx(command→target→grant→operation)와 같은 순서를 따라 PG
        # 다중 인스턴스 deadlock을 피한다. 잔여 경합은 40P01을 409로 변환.
        try:
            with store.tx(immediate=True):
                targets = store.list_operation_targets(
                    organization_id, operation_id=str(op.get("id") or ""), limit=500
                )
                commands = _operation_commands(store, organization_id, targets)
                zero_writes = not _has_write_evidence(
                    store, organization_id, targets, commands
                )
                cancel_result = _cancel_inflight_commands(
                    store,
                    organization_id=organization_id,
                    commands=commands,
                    actor_id=actor_id,
                    reason="post_write_cancel",
                )
                n = cancel_result.cancelled
                # 증거는 command CAS 이후에 항상 재조회한다 — 첫 스냅샷은
                # 행 잠금 전에 읽은 것이라, CAS 성공/실패와 무관하게 사이에
                # 커밋된 grant INSERT·results를 놓칠 수 있다. command CAS가
                # 행 잠금을 잡은 뒤의 재조회는 그 이전 커밋을 보고 이후
                # 시도는 FOR UPDATE/UPDATE 대기로 직렬화된다.
                targets = store.list_operation_targets(
                    organization_id,
                    operation_id=str(op.get("id") or ""),
                    limit=500,
                )
                commands = _operation_commands(store, organization_id, targets)
                zero_writes = not _has_write_evidence(
                    store, organization_id, targets, commands
                )
                if zero_writes:
                    # 쓰기 0건이 증명된 applying/verifying — cancelled 허용.
                    # (grant 미발급·결과 미기록·완료 command 없음)
                    updated = transition_operation(
                        store,
                        op,
                        "cancelled",
                        audit_action="operation_cancelled",
                        actor_type="user",
                        actor_id=actor_id or "operator",
                        reason="zero_write_cancel",
                        details={
                            "commands_cancelled": n,
                            "request_id": request_id,
                        },
                    )
                    return {
                        "operation": updated,
                        "classification": "cancelled",
                        "commands_cancelled": n,
                    }
                classification = _classify_post_write_cancel(targets)
                updated = transition_operation(
                    store,
                    op,
                    classification,
                    audit_action="operation_cancel_classified",
                    actor_type="user",
                    actor_id=actor_id or "operator",
                    reason="post_write_cancel",
                    details={
                        "classification": classification,
                        "commands_cancelled": n,
                        "request_id": request_id,
                    },
                )
                return {
                    "operation": updated,
                    "classification": classification,
                    "commands_cancelled": n,
                }
        except Exception as e:
            if is_lock_contention_error(e):
                # PG deadlock·SQLite busy — tx는 이미 롤백됐다. 409로
                # 변환해 클라이언트 재시도에 맡긴다(상태는 미변경).
                raise OperationError(
                    "version_conflict",
                    "concurrent modification deadlock — retry the cancel",
                ) from e
            raise

    raise OperationError(
        "invalid_state",
        f"operation in status={status} cannot be cancelled",
    )


def retry_operation(
    store: Store,
    *,
    organization_id: str,
    operation_id: str,
    created_by: str = "",
    request_id: str = "",
) -> dict[str, Any]:
    """실패·중단 작업의 재시도 — parent_operation_id를 가진 새 planned
    operation 생성 (07 §6 '재시도는 새 ID', spec US2 AC-7, IT-015).

    - 원 작업은 terminal/blocked/partial/cancelled 상태여야 한다 —
      진행 중(completed 제외 적용 단계) 작업의 재시도는 invalid_state.
    - 원 작업의 pending/approved 승인은 invalidated — 이전 승인이 새
      계획에 재사용되지 않는다(FR-003).
    - 원 작업의 행·targets·commands·감사 기록은 변경하지 않는다
      (종료 기록 불변).
    - 새 operation은 동일 action·asset_version·대상·스냅샷으로 planned
      부터 다시 시작한다 — 스캔·승인·apply 전 과정을 재거친다.

    반환: create_operation과 같은 {"operation", "targets"} +
    "parent_operation_id"."""
    op = get_operation_or_error(store, organization_id, operation_id)
    status = str(op.get("status") or "")
    if status not in _RETRYABLE_STATUSES:
        raise OperationError(
            "invalid_state",
            f"operation in status={status} cannot be retried",
        )
    old_targets = store.list_operation_targets(
        organization_id, operation_id=str(op.get("id") or ""), limit=500
    )
    if not old_targets:
        raise OperationError("invalid_state", "operation has no targets to retry")
    snapshot_id = str(old_targets[0].get("expected_snapshot_id") or "")
    target_specs = [
        {
            "machine_id": t.get("machine_id"),
            "client_id": t.get("client_id"),
            "project_id": t.get("project_id"),
            "scope": t.get("scope"),
        }
        for t in old_targets
    ]
    # 기존 승인은 새 계획이 생기기 전에 무효화 — 실패 작업의 승인이
    # 재시도된 계획에 잘못 결합되지 않게 한다.
    from . import approvals as approval_svc  # 지연 import — 순환 방지

    invalidated = approval_svc.invalidate_approvals_for_operation(
        store,
        organization_id=organization_id,
        operation_id=str(op.get("id") or ""),
        actor_id=created_by or "retry",
    )
    result = create_operation(
        store,
        organization_id=organization_id,
        action=str(op.get("action") or ""),
        asset_version_id=str(op.get("asset_version_id") or ""),
        expected_snapshot_id=snapshot_id,
        targets=target_specs,
        created_by=created_by or str(op.get("created_by") or ""),
        merge_proposal_id=str(op.get("merge_proposal_id") or ""),
        parent_operation_id=str(op.get("id") or ""),
    )
    store.audit(
        organization_id,
        "user" if created_by else "system",
        created_by or "retry",
        "operation_retried",
        {
            "operation_id": result["operation"].get("id"),
            "parent_operation_id": op.get("id"),
            "parent_status": status,
            "invalidated_approvals": invalidated,
            "request_id": request_id,
        },
        decision="planned",
        operation_id=str(result["operation"].get("id") or "") or None,
        request_id=request_id,
    )
    return result


# ---------------------------------------------------------------------------
# job 핸들러 — workers/jobs.py 자기등록
# ---------------------------------------------------------------------------


def handle_job(store: Store, settings: Any, job: dict[str, Any]) -> None:
    """kind='operation_scan' 핸들러 — 계획 검사 job → 상태 전이.

    resource_id는 operation_id. scanning이 아닌 작업(이미 전이됨·
    취소됨)은 재처리하지 않는다. 도메인 실패는 blocked/failed로 기록하고
    정상 반환 — 예상 못한 예외만 던져 dispatcher 재시도/failed에 맡긴다."""
    operation_id = str(job.get("resource_id") or "")
    operation = store.get_change_operation(operation_id)
    if operation is None:
        raise ValueError(f"change operation not found for job {job.get('id')}")
    job_org = str(job.get("organization_id") or "")
    op_org = str(operation.get("organization_id") or "")
    if job_org and op_org and job_org != op_org:
        raise ValueError(f"operation {operation_id} org mismatch for job {job.get('id')}")

    try:
        finalized = finalize_operation_scan(
            store, settings, operation, job_id=str(job.get("id") or "")
        )
    except Exception:
        # 예상 못한 예외 — 재시도 여지가 있으면 scanning으로 두고 dispatcher
        # 재시에 맡긴다. 마지막 시도면 계획이 scanning으로 영구 방치되지
        # 않게 best-effort로 failed 전이한 뒤 재발생시킨다.
        if is_final_attempt(job):
            try:
                fresh = store.get_change_operation(operation_id)
                if fresh is not None and str(fresh.get("status") or "") == "scanning":
                    store.update_change_operation_status(
                        operation_id,
                        expected_version=int(fresh.get("version") or 0),
                        status="failed",
                    )
            except Exception:
                logger.warning(
                    "operation %s final-failure mark failed", operation_id, exc_info=True
                )
        raise
    logger.info(
        "operation scan job=%s operation=%s status=%s",
        job.get("id"),
        operation_id,
        finalized.get("status"),
    )


# 모듈 import 시 자기등록 — workers/jobs.py의 ensure_domain_handlers_
# registered가 이 모듈을 lazy import하면 kind='operation_scan'이 활성화된다.
from ..workers.jobs import register_handler  # noqa: E402

register_handler(JOB_KIND, handle_job)
