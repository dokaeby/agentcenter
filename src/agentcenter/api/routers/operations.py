"""operations 라우터 — 변경 계획(operations) (06_API §4.1, spec US5).

- POST /api/v1/operations              — {action, asset_version_id,
    expected_snapshot_id, targets[], merge_proposal_id?},
    operator+ + Idempotency-Key → 201 planned + plan_hash + version.
- GET  /api/v1/operations              — viewer+, 조직·대상(machine_id/
    project_id)·상태 필터 + cursor(created_at,id DESC).
- GET  /api/v1/operations/{id}         — viewer+, 조직 스코프. 계획·
    targets·최신 스캔 요약 반환. 승인은 M3 — approvals는 빈 배열로
    명시한다(미구현을 숨기지 않음).
- POST /api/v1/operations/{id}/scan    — operator+ + Idempotency-Key,
    planned→scanning CAS + 202 {operation_id, job_id, status:"scanning"}.
    완료 시 operation_scan job이 정책 평가해 awaiting_approval/blocked로
    전이한다(M3 승인·apply·cancel·rollback은 범위 밖).
- conflict-checks·merge-proposals·approval-requests·apply·cancel·
  rollback — M3/M4 범위, 라우트를 만들지 않는다.

권한: 생성·스캔 operator+, 조회 viewer+ (api_key는 operator 취급 —
deps.py). 다른 조직의 operation·대상·스냅샷은 404로 존재를 숨긴다.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ...services.operations import (
    OPERATION_STATUSES,
    OperationError,
    create_operation,
    get_operation_or_error,
    request_scan,
)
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
    if exc.reason in ("invalid_state", "version_conflict"):
        return ctx.err(409, exc.reason, str(exc), request)
    return ctx.err(422, "validation_failed", str(exc), request)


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
        # 승인 원장은 M3 — 빈 배열로 존재를 명시한다(필드 생략으로
        # '승인 없음'과 '미구현'을 구분하지 않는다).
        resp["approvals"] = []
        resp["recovery"] = {"supported": False}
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
                return err
        try:
            result = request_scan(store, organization_id=scope.org_id, operation_id=operation_id)
        except OperationError as e:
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
