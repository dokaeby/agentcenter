"""machines 라우터 — 머신 목록·등록·조회·수정 (06_API §2).

- GET /api/v1/machines: viewer+, cursor 페이지네이션(created_at,id ASC).
- POST /api/v1/machines: operator+ + Idempotency-Key. project_ids는 같은
  조직의 active 프로젝트만 허용 — 다른 조직·미존재 id는 존재를 숨기기 위해
  404 not_found로 응답한다(§1 "다른 조직의 자원 조회는 404").
- GET /api/v1/machines/{machine_id}: viewer+, 조직 스코프 밖이면 404.
- PATCH /api/v1/machines/{machine_id}: operator+ + Idempotency-Key,
  expected_version CAS — 충돌 시 409 version_conflict.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..deps import org_resource, principal_id, require_org
from ..idempotency import IdempotencyGuard
from ..pagination import cursor_decode, next_cursor

_NAME_MAX = 200
_FIELD_MAX = 128  # os/os_version/device_type 상한
_LIMIT_DEFAULT = 50
_LIMIT_MAX = 200


def _machine_json(row: dict[str, Any]) -> dict[str, Any]:
    scope = row.get("project_scope")
    return {
        "id": row["id"],
        "organization_id": row.get("organization_id") or "",
        "name": row.get("name") or "",
        "os": row.get("os") or "",
        "os_version": row.get("os_version") or "",
        "device_type": row.get("device_type") or "",
        "project_scope": list(scope) if isinstance(scope, list) else [],
        "version": row.get("version"),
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


def _valid_str(
    value: Any, *, field: str, max_len: int, allow_empty: bool, request: Request, ctx: Any
) -> tuple[str | None, JSONResponse | None]:
    if not isinstance(value, str):
        return None, ctx.err(
            422, "validation_failed", f"{field} must be a string", request, details={"field": field}
        )
    v = value.strip()
    if (not allow_empty and not v) or len(v) > max_len:
        return None, ctx.err(
            422,
            "validation_failed",
            f"{field} must be {'1..' if not allow_empty else '0..'}{max_len} characters",
            request,
            details={"field": field},
        )
    return v, None


def _validate_project_ids(
    store: Any, org_id: str, value: Any, request: Request, ctx: Any
) -> tuple[list[str] | None, JSONResponse | None]:
    """project_ids 검증 — 같은 조직의 active 프로젝트만 허용.

    다른 조직·미존재·비활성 프로젝트 id는 리소스 존재를 숨기기 위해
    404 not_found로 통일한다(§1 교차 조직 404 규칙)."""
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        return None, ctx.err(
            422,
            "validation_failed",
            "project_ids must be a list of strings",
            request,
            details={"field": "project_ids"},
        )
    ids: list[str] = []
    seen: set[str] = set()
    for pid in value:
        pid = pid.strip()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        proj = org_resource(store, org_id, "project", pid)
        if proj is None or str(proj.get("status") or "") != "active":
            return None, ctx.err(404, "not_found", "project not found", request)
        ids.append(pid)
    return ids, None


def _begin_guard(request: Request, store: Any, scope: Any, body: bytes) -> Any:
    return IdempotencyGuard.begin(
        request,
        store,
        principal_id=principal_id(scope),
        route=f"{request.method} {request.url.path}",
        body=body,
    )


def register(app: FastAPI, ctx: Any) -> None:
    @app.get("/api/v1/machines")
    def list_machines(request: Request) -> Any:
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
        rows = store.list_machines(scope.org_id, limit=limit + 1, cursor=cursor)
        page = rows[:limit]
        nc = next_cursor(
            rows,
            limit,
            key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")),
        )
        return {"items": [_machine_json(r) for r in page], "next_cursor": nc}

    @app.post("/api/v1/machines")
    async def create_machine(request: Request) -> Any:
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
        name, err = _valid_str(
            payload.get("name"),
            field="name",
            max_len=_NAME_MAX,
            allow_empty=False,
            request=request,
            ctx=ctx,
        )
        if err is not None:
            guard.release()
            return err
        os_v, err = _valid_str(
            payload.get("os", ""),
            field="os",
            max_len=_FIELD_MAX,
            allow_empty=True,
            request=request,
            ctx=ctx,
        )
        if err is not None:
            guard.release()
            return err
        os_ver, err = _valid_str(
            payload.get("os_version", ""),
            field="os_version",
            max_len=_FIELD_MAX,
            allow_empty=True,
            request=request,
            ctx=ctx,
        )
        if err is not None:
            guard.release()
            return err
        device_type = payload.get("device_type", "desktop")
        device_type, err = _valid_str(
            device_type,
            field="device_type",
            max_len=_FIELD_MAX,
            allow_empty=False,
            request=request,
            ctx=ctx,
        )
        if err is not None:
            guard.release()
            return err
        project_ids: list[str] = []
        if "project_ids" in payload:
            validated, err = _validate_project_ids(
                store, scope.org_id, payload.get("project_ids"), request, ctx
            )
            if err is not None:
                guard.release()
                return err
            assert validated is not None
            project_ids = validated
        row = store.create_machine(
            scope.org_id,
            name or "",
            os=os_v or "",
            os_version=os_ver or "",
            device_type=device_type or "desktop",
            project_scope=project_ids,
        )
        resp = _machine_json(row)
        ctx._audit(
            request,
            "machine_created",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={"machine_id": row["id"], "name": name, "project_count": len(project_ids)},
        )
        guard.store_response(status=201, payload=resp, resource_id=str(row["id"]))
        return JSONResponse(status_code=201, content=resp)

    @app.get("/api/v1/machines/{machine_id}")
    def get_machine(request: Request, machine_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        row = org_resource(store, scope.org_id, "machine", machine_id)
        if row is None:
            return ctx.err(404, "not_found", "machine not found", request)
        return _machine_json(row)

    @app.patch("/api/v1/machines/{machine_id}")
    async def update_machine(request: Request, machine_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        # 조직 스코프 확인을 CAS보다 먼저 — 다른 조직 리소스는 404.
        existing = org_resource(store, scope.org_id, "machine", machine_id)
        if existing is None:
            return ctx.err(404, "not_found", "machine not found", request)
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
        expected = payload.get("expected_version")
        if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "expected_version is required and must be a positive integer",
                request,
                details={"field": "expected_version"},
            )
        kwargs: dict[str, Any] = {}
        changed: list[str] = []
        if "name" in payload:
            v, err = _valid_str(
                payload.get("name"),
                field="name",
                max_len=_NAME_MAX,
                allow_empty=False,
                request=request,
                ctx=ctx,
            )
            if err is not None:
                guard.release()
                return err
            kwargs["name"] = v
            changed.append("name")
        if "os" in payload:
            v, err = _valid_str(
                payload.get("os"),
                field="os",
                max_len=_FIELD_MAX,
                allow_empty=True,
                request=request,
                ctx=ctx,
            )
            if err is not None:
                guard.release()
                return err
            kwargs["os"] = v
            changed.append("os")
        if "os_version" in payload:
            v, err = _valid_str(
                payload.get("os_version"),
                field="os_version",
                max_len=_FIELD_MAX,
                allow_empty=True,
                request=request,
                ctx=ctx,
            )
            if err is not None:
                guard.release()
                return err
            kwargs["os_version"] = v
            changed.append("os_version")
        if "device_type" in payload:
            v, err = _valid_str(
                payload.get("device_type"),
                field="device_type",
                max_len=_FIELD_MAX,
                allow_empty=False,
                request=request,
                ctx=ctx,
            )
            if err is not None:
                guard.release()
                return err
            kwargs["device_type"] = v
            changed.append("device_type")
        if "project_ids" in payload:
            ids, err = _validate_project_ids(
                store, scope.org_id, payload.get("project_ids"), request, ctx
            )
            if err is not None:
                guard.release()
                return err
            assert ids is not None
            kwargs["project_scope"] = ids
            changed.append("project_scope")
        row = store.update_machine(machine_id, expected_version=expected, **kwargs)
        if row is None:
            # 존재는 위에서 확인 — CAS 실패는 version 충돌.
            guard.release()
            return ctx.err(
                409,
                "version_conflict",
                "machine was modified by someone else; reload and retry",
                request,
                details={"machine_id": machine_id, "expected_version": expected},
            )
        resp = _machine_json(row)
        ctx._audit(
            request,
            "machine_updated",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={"machine_id": machine_id, "fields": changed, "version": row.get("version")},
        )
        guard.store_response(status=200, payload=resp, resource_id=machine_id)
        return resp
