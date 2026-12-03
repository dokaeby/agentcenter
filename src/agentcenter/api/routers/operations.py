"""operations 라우터 — 변경 계획(operations) (06_API §4.1, spec US5).

- POST /api/v1/operations              — {action, asset_version_id,
    expected_snapshot_id, targets[], merge_proposal_id?},
    operator+ + Idempotency-Key → 201 planned + plan_hash + version.
- GET  /api/v1/operations              — viewer+, 조직·대상(machine_id/
    project_id)·상태 필터 + cursor(created_at,id DESC).
- GET  /api/v1/operations/{id}         — viewer+, 조직 스코프. 계획·
    targets·최신 스캔 요약·승인 목록 반환.
- POST /api/v1/operations/{id}/scan    — operator+ + Idempotency-Key,
    planned→scanning CAS + 202 {operation_id, job_id, status:"scanning"}.
    완료 시 operation_scan job이 정책 평가해 awaiting_approval/blocked로
    전이한다.
- POST /api/v1/operations/{id}/approval-requests — operator+ +
    Idempotency-Key, awaiting_approval → purpose·plan_hash 결합 pending
    승인 201(동일 조건 생존 pending은 200 재사용).
- POST /api/v1/operations/{id}/apply  — operator+ + Idempotency-Key,
    expected_version 필수. 승인·capability·snapshot·scope·connector를
    재검사한 뒤 단일 tx로 awaiting_approval→applying CAS + commands +
    outbox를 커밋, 202 {status:"applying", commands:[...]}.
- POST /api/v1/operations/{id}/cancel — operator+ + Idempotency-Key.
    쓰기 전 cancelled·미발행 명령 회수, 쓰기 후에는 증거 기반
    partial/failed/rollback_pending 분류(cancelled 은폐 금지, FR-010).
- POST /api/v1/operations/{id}/rollback — operator+ + Idempotency-Key.
    mode=prepare(외부 쓰기 0, 복원 계획 artifact+rollback_plan_hash+
    purpose=rollback pending 승인, 원 작업 rollback_pending) /
    mode=execute(approval_id·plan_hash·expected_version 검증 후 복원
    command 발행, 202 rollback_pending) — 06 §4.1, FR-011.
- POST /api/v1/operations/{id}/retry — operator+ + Idempotency-Key.
    failed/partial/cancelled/blocked 작업의 재시도 — parent_operation_id를
    가진 새 planned operation(201), 원 작업·승인 기록 불변.

권한: 생성·스캔 operator+, 조회 viewer+ (api_key는 operator 취급 —
deps.py). 다른 조직의 operation·대상·스냅샷은 404로 존재를 숨긴다.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ...services import audit as audit_svc
from ...services.approvals import (
    APPROVAL_PURPOSES,
    ApprovalError,
    approval_to_json,
    request_approval,
)
from ...services.dispatch import DispatchError, apply_operation
from ...services.operations import (
    OPERATION_STATUSES,
    OperationError,
    cancel_operation,
    create_operation,
    get_operation_or_error,
    request_scan,
    retry_operation,
)
from ...services.recovery import RecoveryError, execute_rollback, prepare_rollback
from ..deps import principal_id, require_org
from ..idempotency import IdempotencyGuard
from ..pagination import cursor_decode, next_cursor

_LIMIT_DEFAULT = 50
_LIMIT_MAX = 200


def _json_obj_field(raw: Any) -> Any:
    """store JSON TEXT 컬럼 → 파싱값. 파싱 실패는 원문 대신 None."""
    if raw is None or isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _operation_json(row: dict[str, Any]) -> dict[str, Any]:
    # DEFER(계약 편차): nullable 계약 필드를 ""로 반환한다 — NULL과
    # 빈 문자열 구분이 필요한 클라이언트는 후속 스펙에서 조정(리뷰 지적).
    return {
        "id": row.get("id"),
        "organization_id": row.get("organization_id") or "",
        "action": row.get("action") or "",
        "asset_version_id": row.get("asset_version_id") or "",
        "merge_proposal_id": row.get("merge_proposal_id") or "",
        "parent_operation_id": row.get("parent_operation_id") or "",
        "plan_hash": row.get("plan_hash") or "",
        "status": row.get("status") or "",
        "version": row.get("version"),
        "created_by": row.get("created_by") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _target_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "operation_id": row.get("operation_id") or "",
        "machine_id": row.get("machine_id") or "",
        "client_id": row.get("client_id") or "",
        "project_id": row.get("project_id") or "",
        "scope": row.get("scope") or "",
        "expected_snapshot_id": row.get("expected_snapshot_id") or "",
        "expected_configuration_hash": row.get("expected_configuration_hash") or "",
        "status": row.get("status") or "",
        "before_ref": row.get("before_ref") or "",
        "after_ref": row.get("after_ref") or "",
        "result": _json_obj_field(row.get("result")),
        "created_at": row.get("created_at"),
    }


def _scan_brief(store: Any, organization_id: str, asset_version_id: str) -> dict[str, Any] | None:
    """계획 자산 버전의 최신 스캔 요약 — GET /operations/{id}의 '검사'
    자리. 스캔 행이 없으면 None(미검사를 안전으로 위장하지 않는다)."""
    if not asset_version_id:
        return None
    rows = store.list_scan_reports(organization_id, asset_version_id=asset_version_id, limit=1)
    if not rows:
        return None
    row = rows[0]
    return {
        "id": row.get("id"),
        "status": row.get("status") or "",
        "risk": row.get("risk") or "",
        "completeness": row.get("completeness") or "",
        "rule_version": row.get("rule_version") or "",
        "created_at": row.get("created_at"),
    }


def _op_error(request: Request, ctx: Any, exc: OperationError) -> JSONResponse:
    if exc.reason == "not_found":
        return ctx.err(404, "not_found", str(exc), request)
    if exc.reason in (
        "invalid_state",
        "version_conflict",
        "proposal_not_ready",
        "proposal_blocked",
        "shared_dependency",
    ):
        return ctx.err(409, exc.reason, str(exc), request)
    return ctx.err(422, "validation_failed", str(exc), request)


def _approval_error(request: Request, ctx: Any, exc: ApprovalError) -> JSONResponse:
    if exc.reason == "not_found":
        return ctx.err(404, "not_found", str(exc), request)
    if exc.reason == "validation_failed":
        return ctx.err(422, "validation_failed", str(exc), request)
    return ctx.err(409, exc.reason, str(exc), request)


def _dispatch_error(request: Request, ctx: Any, exc: DispatchError) -> JSONResponse:
    if exc.reason == "not_found":
        return ctx.err(404, "not_found", str(exc), request)
    if exc.reason == "validation_failed":
        return ctx.err(422, "validation_failed", str(exc), request)
    # invalid_state·version_conflict·approval_*·plan_hash_mismatch·
    # configuration_drift·scope_changed·unsupported_capability·
    # connector_revoked·recovery_epoch_mismatch 등 — 모두 409 계약.
    return ctx.err(409, exc.reason, str(exc), request, details=exc.details or None)


def _recovery_error(request: Request, ctx: Any, exc: RecoveryError) -> JSONResponse:
    if exc.reason == "not_found":
        return ctx.err(404, "not_found", str(exc), request)
    if exc.reason == "validation_failed":
        return ctx.err(422, "validation_failed", str(exc), request, details=exc.details or None)
    if exc.reason == "artifact_unavailable":
        return ctx.err(503, exc.reason, str(exc), request, details=exc.details or None)
    # invalid_state·version_conflict·approval_*·plan_hash_mismatch·
    # restore_impossible·recovery_epoch_mismatch·scope_changed·
    # unsupported_capability·connector_revoked·approval_expired 등 — 409.
    return ctx.err(409, exc.reason, str(exc), request, details=exc.details or None)


def _command_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "operation_target_id": row.get("operation_target_id") or "",
        "connector_id": row.get("connector_id") or "",
        "action": row.get("action") or "",
        "payload_hash": row.get("payload_hash") or "",
        "status": row.get("status") or "",
        "fencing_token": row.get("fencing_token"),
        "recovery_epoch": row.get("recovery_epoch"),
        "lease_owner": row.get("lease_owner"),
        "lease_until": row.get("lease_until"),
        "result_ref": row.get("result_ref") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _parse_limit(request: Request, ctx: Any) -> tuple[int, JSONResponse | None]:
    raw = request.query_params.get("limit", "")
    if not raw:
        return _LIMIT_DEFAULT, None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 0, ctx.err(422, "invalid_limit", "limit must be an integer", request)
    if n < 1:
        return 0, ctx.err(422, "invalid_limit", "limit must be >= 1", request)
    return min(n, _LIMIT_MAX), None


def _parse_cursor(request: Request, ctx: Any) -> tuple[tuple[str, str] | None, JSONResponse | None]:
    raw = request.query_params.get("cursor", "")
    if not raw:
        return None, None
    decoded = cursor_decode(raw, parts=2)
    if decoded is None:
        return None, ctx.err(422, "invalid_cursor", "cursor is malformed", request)
    return (decoded[0], decoded[1]), None


def _parse_body(
    request: Request, body: bytes, ctx: Any
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, ctx.err(
            422, "validation_failed", "request body must be a JSON object", request
        )
    if not isinstance(payload, dict):
        return None, ctx.err(
            422, "validation_failed", "request body must be a JSON object", request
        )
    return payload, None


def _begin_guard(request: Request, store: Any, scope: Any, body: bytes) -> Any:
    return IdempotencyGuard.begin(
        request,
        store,
        principal_id=principal_id(scope),
        route=f"{request.method} {request.url.path}",
        body=body,
    )


def _operation_list_item(
    row: dict[str, Any], targets_by_op: dict[str, list[dict[str, Any]]]
) -> dict[str, Any]:
    """목록 항목 — 계획 필드 + 파생 expected_snapshot_id(모든 target이
    같은 스냅샷을 공유하므로 첫 target 값)와 target_count."""
    item = _operation_json(row)
    targets = targets_by_op.get(str(row.get("id") or ""), [])
    item["expected_snapshot_id"] = (
        str(targets[0].get("expected_snapshot_id") or "") if targets else ""
    )
    item["target_count"] = len(targets)
    return item


def register(app: FastAPI, ctx: Any) -> None:
    @app.post("/api/v1/operations")
    async def create_operation_route(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = _begin_guard(request, store, scope, body)
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        payload, err = _parse_body(request, body, ctx)
        if err is not None:
            guard.release()
            return err
        assert payload is not None
        try:
            result = create_operation(
                store,
                organization_id=scope.org_id,
                action=str(payload.get("action") or ""),
                asset_version_id=str(payload.get("asset_version_id") or ""),
                expected_snapshot_id=str(payload.get("expected_snapshot_id") or ""),
                targets=payload.get("targets"),
                created_by=principal_id(scope),
                merge_proposal_id=str(payload.get("merge_proposal_id") or ""),
            )
        except OperationError as e:
            guard.release()
            return _op_error(request, ctx, e)
        operation = result["operation"]
        targets = result["targets"]
        resp = _operation_json(operation)
        resp["expected_snapshot_id"] = (
            str(targets[0].get("expected_snapshot_id") or "") if targets else ""
        )
        resp["targets"] = [_target_json(t) for t in targets]
        ctx._audit(
            request,
            "operation_created",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={
                "operation_id": operation.get("id"),
                "action": operation.get("action"),
                "plan_hash": operation.get("plan_hash"),
                "target_count": len(targets),
            },
            operation_id=str(operation.get("id") or "") or None,
        )
        guard.store_response(status=201, payload=resp, resource_id=str(operation["id"]))
        return JSONResponse(status_code=201, content=resp)

    @app.get("/api/v1/operations")
    def list_operations(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, err = _parse_limit(request, ctx)
        if err is not None:
            return err
        cursor, err = _parse_cursor(request, ctx)
        if err is not None:
            return err
        status = (request.query_params.get("status") or "").strip()
        if status and status not in OPERATION_STATUSES:
            return ctx.err(
                422,
                "validation_failed",
                f"status must be one of {sorted(OPERATION_STATUSES)}",
                request,
                details={"field": "status"},
            )
        action = (request.query_params.get("action") or "").strip()
        machine_id = (request.query_params.get("machine_id") or "").strip()
        project_id = (request.query_params.get("project_id") or "").strip()
        if machine_id or project_id:
            rows = store.list_change_operations_by_target(
                scope.org_id,
                machine_id=machine_id,
                project_id=project_id,
                status=status,
                action=action,
                limit=limit + 1,
                cursor=cursor,
            )
        else:
            rows = store.list_change_operations(
                scope.org_id,
                status=status,
                action=action,
                limit=limit + 1,
                cursor=cursor,
            )
        page = rows[:limit]
        nc = next_cursor(
            rows,
            limit,
            key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")),
        )
        targets = store.list_operation_targets_for_operations(
            scope.org_id, [str(r.get("id") or "") for r in page]
        )
        by_op: dict[str, list[dict[str, Any]]] = {}
        for t in targets:
            by_op.setdefault(str(t.get("operation_id") or ""), []).append(t)
        return {
            "items": [_operation_list_item(r, by_op) for r in page],
            "next_cursor": nc,
        }

    @app.get("/api/v1/operations/{operation_id}")
    def get_operation(operation_id: str, request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        try:
            op = get_operation_or_error(store, scope.org_id, operation_id)
        except OperationError as e:
            return _op_error(request, ctx, e)
        targets = store.list_operation_targets(scope.org_id, operation_id=operation_id, limit=500)
        resp = _operation_json(op)
        resp["expected_snapshot_id"] = (
            str(targets[0].get("expected_snapshot_id") or "") if targets else ""
        )
        resp["targets"] = [_target_json(t) for t in targets]
        resp["scan"] = _scan_brief(store, scope.org_id, str(op.get("asset_version_id") or ""))
        # 승인 원장(spec 003) — 최신순 목록. 없으면 빈 배열로 '승인 없음'을
        # 명시한다(필드 생략으로 미구현과 구분하지 않는다).
        approvals = store.list_approvals(
            scope.org_id, operation_id=operation_id, limit=50
        )
        resp["approvals"] = [approval_to_json(a) for a in approvals]
        # 복구 가능 여부 — partial/failed/rollback_pending에서만 rollback
        # prepare가 의미를 가진다(services.recovery._PREPARE_STATUSES).
        resp["recovery"] = {
            "supported": str(op.get("status") or "")
            in ("partial", "failed", "rollback_pending")
        }
        return resp

    @app.post("/api/v1/operations/{operation_id}/scan")
    async def scan_operation(operation_id: str, request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = _begin_guard(request, store, scope, body)
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        # 본문은 선택 — 스캔 요청은 파라미터를 받지 않는다(계약 §4.1).
        # JSON이 아닌 본문은 무시하지 않고 422로 거부해 클라이언트 오류를
        # 숨기지 않는다.
        if body.strip():
            _, err = _parse_body(request, body, ctx)
            if err is not None:
                guard.release()
                return err
        try:
            result = request_scan(store, organization_id=scope.org_id, operation_id=operation_id)
        except OperationError as e:
            guard.release()
            return _op_error(request, ctx, e)
        operation = result["operation"]
        job = result["job"]
        resp = {
            "operation_id": operation.get("id"),
            "job_id": job.get("id"),
            # 06 §1 비동기 계약 — 202는 resource_id/resource_type/status_url을
            # 포함한다. 스캔 대상 리소스는 operation 자체(전이 결과는
            # GET /operations/{id}의 status로 관측).
            "resource_id": str(operation.get("id") or ""),
            "resource_type": "operation",
            "status_url": f"/api/v1/operations/{operation.get('id')}",
            "status": "scanning",
        }
        ctx._audit(
            request,
            "operation_scan_queued",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={
                "operation_id": operation.get("id"),
                "job_id": job.get("id"),
                "plan_hash": operation.get("plan_hash"),
            },
            operation_id=str(operation.get("id") or "") or None,
        )
        guard.store_response(status=202, payload=resp, resource_id=str(operation.get("id")))
        return JSONResponse(status_code=202, content=resp)

    @app.post("/api/v1/operations/{operation_id}/approval-requests")
    async def request_operation_approval(operation_id: str, request: Request) -> Any:
        """승인 요청 생성 — awaiting_approval 계획에 purpose·plan_hash 결합
        pending 승인(201). 동일 조건의 생존 pending은 재사용(200) —
        중복 승인 요청이 원장에 쌓이지 않는다."""
        store = request.app.state.store
        settings = request.app.state.settings
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = _begin_guard(request, store, scope, body)
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        purpose = "apply"
        if body.strip():
            payload, err = _parse_body(request, body, ctx)
            if err is not None:
                guard.release()
                return err
            assert payload is not None
            raw_purpose = str(payload.get("purpose") or "apply").strip()
            if raw_purpose not in APPROVAL_PURPOSES:
                guard.release()
                return ctx.err(
                    422,
                    "validation_failed",
                    f"purpose must be one of {sorted(APPROVAL_PURPOSES)}",
                    request,
                    details={"field": "purpose"},
                )
            purpose = raw_purpose
        try:
            approval, created = request_approval(
                store,
                settings,
                organization_id=scope.org_id,
                operation_id=operation_id,
                purpose=purpose,
                requested_by=principal_id(scope),
            )
        except ApprovalError as e:
            guard.release()
            return _approval_error(request, ctx, e)
        resp = approval_to_json(approval)
        resp["created"] = created
        audit_svc.record(
            store,
            request,
            "approval_requested",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={
                "approval_id": approval.get("id"),
                "operation_id": approval.get("operation_id"),
                "purpose": approval.get("purpose"),
                "plan_hash": approval.get("plan_hash"),
                "expected_version": approval.get("expected_version"),
                "expires_at": approval.get("expires_at"),
                "reused": not created,
            },
            operation_id=str(approval.get("operation_id") or "") or None,
        )
        guard.store_response(
            status=201 if created else 200,
            payload=resp,
            resource_id=str(approval.get("id") or ""),
        )
        return JSONResponse(status_code=201 if created else 200, content=resp)

    @app.post("/api/v1/operations/{operation_id}/apply")
    async def apply_operation_route(operation_id: str, request: Request) -> Any:
        """apply — 유효 승인·capability·snapshot·권한 재검사 후 202 applying.

        body: {approval_id?, plan_hash?, expected_version} — expected_version은
        필수(06 §4.1 'apply 요청은 expected_version을 받는다'). CAS·명령
        원장·outbox는 services.dispatch.apply_operation의 단일 tx에서
        원자 커밋된다(FR-005)."""
        store = request.app.state.store
        settings = request.app.state.settings
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = _begin_guard(request, store, scope, body)
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        payload, err = _parse_body(request, body, ctx)
        if err is not None:
            guard.release()
            return err
        assert payload is not None
        expected_version = payload.get("expected_version")
        if expected_version is None:
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "expected_version is required",
                request,
                details={"field": "expected_version"},
            )
        try:
            expected_version = int(expected_version)
        except (TypeError, ValueError):
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "expected_version must be an integer",
                request,
                details={"field": "expected_version"},
            )
        try:
            result = apply_operation(
                store,
                settings,
                organization_id=scope.org_id,
                operation_id=operation_id,
                expected_version=expected_version,
                approval_id=str(payload.get("approval_id") or ""),
                plan_hash=str(payload.get("plan_hash") or ""),
                actor_id=principal_id(scope),
                request_id=str(getattr(request.state, "request_id", "") or ""),
            )
        except DispatchError as e:
            # 거부된 apply도 감사에 남긴다 — decision=denied + 오류 코드.
            audit_svc.record(
                store,
                request,
                "operation_apply_denied",
                organization_id=scope.org_id,
                actor_type=scope.kind,
                actor_id=principal_id(scope),
                decision="denied",
                reason=e.reason,
                details={
                    "operation_id": operation_id,
                    "approval_id": str(payload.get("approval_id") or ""),
                    "error": str(e),
                    **e.details,
                },
                operation_id=operation_id,
            )
            guard.release()
            return _dispatch_error(request, ctx, e)
        operation = result["operation"]
        approval = result["approval"]
        commands = result["commands"]
        resp = {
            "operation_id": operation.get("id"),
            # 06 §1 비동기 계약 — 202는 resource_id/resource_type/status_url.
            "resource_id": str(operation.get("id") or ""),
            "resource_type": "operation",
            "status_url": f"/api/v1/operations/{operation.get('id')}",
            "status": "applying",
            "approval_id": approval.get("id"),
            "commands": [_command_json(c) for c in commands],
        }
        guard.store_response(
            status=202, payload=resp, resource_id=str(operation.get("id"))
        )
        return JSONResponse(status_code=202, content=resp)

    @app.post("/api/v1/operations/{operation_id}/cancel")
    async def cancel_operation_route(operation_id: str, request: Request) -> Any:
        """cancel — 쓰기 전 cancelled, 쓰기 후 증거 기반 분류 (FR-010).

        본문은 선택 — 취소 사유는 reason 필드로 받되 상태 판정에는 쓰지
        않는다. JSON이 아닌 본문은 422."""
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = _begin_guard(request, store, scope, body)
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        reason = ""
        if body.strip():
            payload, err = _parse_body(request, body, ctx)
            if err is not None:
                guard.release()
                return err
            assert payload is not None
            reason = str(payload.get("reason") or "")[:500]
        try:
            result = cancel_operation(
                store,
                organization_id=scope.org_id,
                operation_id=operation_id,
                actor_id=principal_id(scope),
                request_id=str(getattr(request.state, "request_id", "") or ""),
            )
        except OperationError as e:
            guard.release()
            return _op_error(request, ctx, e)
        operation = result["operation"]
        resp = {
            "operation_id": operation.get("id"),
            "status": operation.get("status"),
            "classification": result.get("classification"),
            "commands_cancelled": result.get("commands_cancelled"),
            "version": operation.get("version"),
        }
        ctx._audit(
            request,
            "operation_cancelled",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            decision=str(operation.get("status") or ""),
            reason=reason,
            details={
                "operation_id": operation.get("id"),
                "classification": result.get("classification"),
                "commands_cancelled": result.get("commands_cancelled"),
            },
            operation_id=str(operation.get("id") or "") or None,
        )
        guard.store_response(status=200, payload=resp, resource_id=str(operation.get("id")))
        return JSONResponse(status_code=200, content=resp)

    @app.post("/api/v1/operations/{operation_id}/rollback")
    async def rollback_operation_route(operation_id: str, request: Request) -> Any:
        """rollback — mode=prepare/execute (06 §4.1, FR-011).

        prepare: {mode:"prepare"} → 복원 계획 artifact·rollback_plan_hash·
        purpose=rollback pending 승인 생성, 외부 쓰기 0회, 202
        rollback_pending.
        execute: {mode:"execute", approval_id, plan_hash, expected_version}
        → 별도 Idempotency-Key 아래 승인·해시·버전 검증 후 복원 command
        발행, 202 rollback_pending(재조회 확인까지 상태 유지)."""
        store = request.app.state.store
        settings = request.app.state.settings
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = _begin_guard(request, store, scope, body)
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        payload, err = _parse_body(request, body, ctx)
        if err is not None:
            guard.release()
            return err
        assert payload is not None
        mode = str(payload.get("mode") or "").strip()
        if mode not in ("prepare", "execute"):
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "mode must be 'prepare' or 'execute'",
                request,
                details={"field": "mode"},
            )
        try:
            if mode == "prepare":
                result = prepare_rollback(
                    store,
                    settings,
                    organization_id=scope.org_id,
                    operation_id=operation_id,
                    requested_by=principal_id(scope),
                )
                operation = result["operation"]
                approval = result["approval"]
                resp = {
                    "operation_id": operation.get("id"),
                    "status": operation.get("status"),
                    "mode": "prepare",
                    "rollback_plan_hash": result.get("rollback_plan_hash"),
                    "artifact_id": (result.get("artifact") or {}).get("id"),
                    "approval": approval_to_json(approval),
                    "reused": result.get("reused"),
                }
                audit_action = "rollback_prepared"
            else:
                expected_version = payload.get("expected_version")
                if expected_version is None:
                    guard.release()
                    return ctx.err(
                        422,
                        "validation_failed",
                        "expected_version is required for mode=execute",
                        request,
                        details={"field": "expected_version"},
                    )
                try:
                    expected_version = int(expected_version)
                except (TypeError, ValueError):
                    guard.release()
                    return ctx.err(
                        422,
                        "validation_failed",
                        "expected_version must be an integer",
                        request,
                        details={"field": "expected_version"},
                    )
                result = execute_rollback(
                    store,
                    settings,
                    organization_id=scope.org_id,
                    operation_id=operation_id,
                    approval_id=str(payload.get("approval_id") or ""),
                    plan_hash=str(payload.get("plan_hash") or ""),
                    expected_version=expected_version,
                    actor_id=principal_id(scope),
                    request_id=str(getattr(request.state, "request_id", "") or ""),
                )
                operation = result["operation"]
                approval = result["approval"]
                resp = {
                    "operation_id": operation.get("id"),
                    # 06 §1 비동기 계약 — 202는 resource_id/resource_type/status_url.
                    "resource_id": str(operation.get("id") or ""),
                    "resource_type": "operation",
                    "status_url": f"/api/v1/operations/{operation.get('id')}",
                    "status": "rollback_pending",
                    "mode": "execute",
                    "rollback_plan_hash": result.get("rollback_plan_hash"),
                    "approval_id": approval.get("id"),
                    "commands": [_command_json(c) for c in result.get("commands") or []],
                }
                audit_action = "rollback_executed"
        except RecoveryError as e:
            # 거부된 rollback 시도도 감사에 남긴다 — decision=denied.
            audit_svc.record(
                store,
                request,
                "operation_rollback_denied",
                organization_id=scope.org_id,
                actor_type=scope.kind,
                actor_id=principal_id(scope),
                decision="denied",
                reason=e.reason,
                details={
                    "operation_id": operation_id,
                    "mode": mode,
                    "approval_id": str(payload.get("approval_id") or ""),
                    "error": str(e),
                    **e.details,
                },
                operation_id=operation_id,
            )
            guard.release()
            return _recovery_error(request, ctx, e)
        audit_svc.record(
            store,
            request,
            audit_action,
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={
                "operation_id": operation_id,
                "mode": mode,
                "approval_id": approval.get("id"),
                "plan_hash": approval.get("plan_hash"),
                "rollback_plan_hash": resp.get("rollback_plan_hash"),
            },
            operation_id=operation_id,
        )
        guard.store_response(
            status=202, payload=resp, resource_id=str(operation.get("id"))
        )
        return JSONResponse(status_code=202, content=resp)

    @app.post("/api/v1/operations/{operation_id}/retry")
    async def retry_operation_route(operation_id: str, request: Request) -> Any:
        """retry — 실패·중단 작업을 parent_operation_id로 연결된 새
        planned operation으로 재시도 (07 §6 '재시도는 새 ID')."""
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = _begin_guard(request, store, scope, body)
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        if body.strip():
            _, err = _parse_body(request, body, ctx)
            if err is not None:
                guard.release()
                return err
        try:
            result = retry_operation(
                store,
                organization_id=scope.org_id,
                operation_id=operation_id,
                created_by=principal_id(scope),
                request_id=str(getattr(request.state, "request_id", "") or ""),
            )
        except OperationError as e:
            guard.release()
            return _op_error(request, ctx, e)
        operation = result["operation"]
        targets = result["targets"]
        resp = _operation_json(operation)
        resp["expected_snapshot_id"] = (
            str(targets[0].get("expected_snapshot_id") or "") if targets else ""
        )
        resp["targets"] = [_target_json(t) for t in targets]
        ctx._audit(
            request,
            "operation_retried",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={
                "operation_id": operation.get("id"),
                "parent_operation_id": operation.get("parent_operation_id"),
                "plan_hash": operation.get("plan_hash"),
                "target_count": len(targets),
            },
            operation_id=str(operation.get("id") or "") or None,
        )
        guard.store_response(status=201, payload=resp, resource_id=str(operation["id"]))
        return JSONResponse(status_code=201, content=resp)
