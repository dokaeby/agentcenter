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
from typing import Any

from ..store.db import Store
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

# 06_API §4.1 — POST /operations action enum. merge_apply는 M4
# (merge-proposals) 범위라 본 스펙에서는 받지 않는다.
ACTIONS = frozenset({"install", "remove", "enable", "disable", "disconnect"})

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

_MAX_TARGETS = 200
_SCAN_REPORT_SCAN_LIMIT = 50


class OperationError(Exception):
    """operations 도메인 실패 — reason이 호출부의 오류 분류·로그 코드다.

    reason: validation_failed | not_found | invalid_state |
    version_conflict"""

    def __init__(self, reason: str, message: str = "") -> None:
        self.reason = reason
        super().__init__(message or reason)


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
) -> str:
    """plan_hash — 대상·권한·해시·scope 결합의 결정적 해시.

    승인 원장(M3)이 plan_hash로 계획을 결합하므로 동일 입력은 항상 같은
    해시여야 하고, 대상·구성 해시·행위자 중 하나라도 바뀌면 달라져야
    한다(07 §6 "승인은 계획 해시뿐 아니라 대상·권한·적용 범위·asset
    hash·예상 구성을 포함")."""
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
    payload = {
        "action": action,
        "asset_version_id": asset_version_id,
        "configuration_hash": configuration_hash,
        "content_hash": content_hash,
        "created_by": created_by,
        "expected_snapshot_id": expected_snapshot_id,
        "organization_id": organization_id,
        "targets": canonical_targets,
    }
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

    plan_hash = compute_plan_hash(
        organization_id=organization_id,
        action=action,
        asset_version_id=str(version.get("id") or ""),
        content_hash=str(version.get("content_hash") or ""),
        expected_snapshot_id=str(snapshot.get("id") or ""),
        configuration_hash=str(snapshot.get("configuration_hash") or ""),
        created_by=created_by,
        targets=materialized,
    )
    # operation 행과 targets는 하나의 tx — targets 삽입이 중간에 실패하면
    # target 없는 planned operation이 남아 scan·승인까지 도달할 수 있다.
    with store.tx():
        operation = store.create_change_operation(
            organization_id=organization_id,
            action=action,
            asset_version_id=str(version.get("id") or ""),
            merge_proposal_id=str(merge_proposal_id or "")[:200],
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
