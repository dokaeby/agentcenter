"""runtime 라우터 — spec 012 Agent Runtime Module API surface.

contracts/runtime-api.md 기준:

- Agent definitions: POST/GET /api/v1/runtime/agents,
  GET/PATCH/DELETE /api/v1/runtime/agents/{id} — PATCH는 version 증가,
  DELETE는 soft delete(enabled=false).
- Tools: POST/GET /api/v1/runtime/tools, PATCH /api/v1/runtime/tools/{id}.
  side_effect=write이면 requires_approval을 강제 true로 올린다.
- Sessions & runs: POST/GET /api/v1/runtime/sessions,
  GET /api/v1/runtime/sessions/{id}/messages,
  POST /api/v1/runtime/runs(202 + Idempotency-Key),
  GET /api/v1/runtime/runs/{id}, GET /api/v1/runtime/runs/{id}/events,
  POST /api/v1/runtime/runs/{id}/cancel, POST /api/v1/runtime/runs/{id}/resume.
- Corpus: POST/GET /api/v1/runtime/corpus/documents,
  DELETE /api/v1/runtime/corpus/documents/{id}.
- Faithfulness eval: POST /api/v1/runtime/runs/{id}/evaluate — run의 최종
  답변을 claims=[answer]로, run 이벤트 payload의 retrieval context를
  context로 eval/judge.fauthfulness_score에 전달한다.

권한: GET은 viewer+, 변경은 operator+ (require_org min_role).
모든 조직 데이터는 scope.org_id로 스코프 — 본문의 org_id는 신뢰하지 않는다
(constitution II). 변경 POST/PATCH/DELETE는 Idempotency-Key 필수.

런타임 서비스 경계: 데이터 접근은 전부 agentcenter.runtime.service에
위임한다(엔진·스토어 구현은 spec 012 병렬 작업). 이 모듈은 service를
핸들러 안에서 지연 임포트한다 — 패키지가 아직 없는 통합 중간 상태에서도
앱 기동·비런타임 경로가 깨지지 않게 하기 위함.

가정하는 service API(통합 시 service 구현이 이 시그니처에 맞춘다 —
모두 store를 첫 인자로 받고 조직 스코프는 organization_id/org_id 키워드):

- create_agent_definition(store, *, organization_id, actor, **fields) -> dict
- list_agent_definitions(store, organization_id, *, enabled=None,
  limit, cursor) -> list[dict]
- get_agent_definition(store, organization_id, agent_id) -> dict | None
- update_agent_definition(store, organization_id, agent_id, *, actor,
  **fields) -> dict | None          (version 증가·충돌 시 예외)
- delete_agent_definition(store, organization_id, agent_id, *, actor)
  -> dict | None                    (soft delete)
- create_tool / list_tools / get_tool / update_tool — 동일 패턴.
- create_session(store, *, organization_id, agent_id, title, actor) -> dict
- list_sessions(store, organization_id, *, agent_id=None, limit, cursor)
- get_session(store, organization_id, session_id) -> dict | None
- list_session_messages(store, organization_id, session_id, *,
  limit, cursor) -> list[dict]
- start_run(store, settings, *, org_id, agent_id, task, session_id=None,
  actor) -> dict                    (run_id/session_id/status 포함)
- get_run(store, organization_id, run_id) -> dict | None
- cancel_run / resume_run(store, organization_id, run_id, *, actor)
  -> dict                            (상태 충돌 시 예외)
- create_corpus_document(store, *, organization_id, actor, title,
  source_ref, content) -> dict      (id/chunk_count 포함)
- list_corpus_documents(store, organization_id, *, limit, cursor)
- delete_corpus_document(store, organization_id, document_id, *, actor)
  -> bool

service 예외 규약: 상태 충돌·미존재는 status(HTTP int)·code(str) 속성을
가진 예외로 던진다(예: RuntimeConflict(status=409, code="conflict")).
속성이 없으면 예외 클래스명 휴리스틱으로 매핑하고, 판별 불가면 재발생시켜
500 internal_error로 둔다(임의 상태를 지어내지 않는다).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...eval.judge import faithfulness_score
from ...llm.provider import OpenAICompatProvider
from ..deps import principal_id, require_org
from ..idempotency import IdempotencyGuard
from ..pagination import (
    LIMIT_MAX as _LIMIT_MAX,
)
from ..pagination import (
    cursor_decode,
    next_cursor,
)
from ..pagination import (
    parse_limit as _parse_limit,
)
from ..pagination import (
    query_param as _q,
)
from .observability._common import _event_view

# ---- 요청 모델 (runtime.models 통합 전 라우터 로컬 정의) ----
# contracts/runtime-api.md의 요청 스키마와 동일 — 통합 시
# agentcenter.runtime.models로 이관하고 여기서는 re-export만 남긴다.


class AgentDefinitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    system_prompt: str = Field(min_length=1, max_length=20000)
    model: str = Field(min_length=1, max_length=200)
    tools: list[str] = Field(default_factory=list, max_length=100)
    step_budget: int = Field(default=10, ge=1, le=100)
    memory_policy: Literal["none", "session"] = "session"
    graph: dict[str, Any] | None = None


class AgentDefinitionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    system_prompt: str | None = Field(default=None, min_length=1, max_length=20000)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    tools: list[str] | None = Field(default=None, max_length=100)
    step_budget: int | None = Field(default=None, ge=1, le=100)
    memory_policy: Literal["none", "session"] | None = None
    graph: dict[str, Any] | None = None


class ToolIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    executor: str = Field(min_length=1, max_length=200)
    executor_config: dict[str, Any] = Field(default_factory=dict)
    permission_scope: str = Field(min_length=1, max_length=200)
    requires_approval: bool = False
    side_effect: Literal["read", "write"] = "read"


class ToolPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    input_schema: dict[str, Any] | None = None
    executor: str | None = Field(default=None, min_length=1, max_length=200)
    executor_config: dict[str, Any] | None = None
    permission_scope: str | None = Field(default=None, min_length=1, max_length=200)
    requires_approval: bool | None = None
    side_effect: Literal["read", "write"] | None = None


class SessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=128)
    title: str = Field(default="", max_length=500)


class RunCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    task: str = Field(min_length=1, max_length=50000)


class CorpusDocumentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    source_ref: str = Field(default="", max_length=1000)
    content: str = Field(min_length=1, max_length=2_000_000)


def _runtime_service() -> Any:
    """agentcenter.runtime.service 지연 임포트 — 모듈 독스트링 참조."""
    from ...runtime import service as svc

    return svc


def _begin_guard(request: Request, store: Any, scope: Any, body: bytes) -> Any:
    return IdempotencyGuard.begin(
        request,
        store,
        principal_id=principal_id(scope),
        route=f"{request.method} {request.url.path}",
        body=body,
    )


async def _json_body(
    request: Request, ctx: Any, guard: Any
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """본문 JSON object 파싱 — 실패 시 guard 해제 후 422."""
    body = await request.body()
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        guard.release()
        return None, ctx.err(
            422, "validation_failed", "request body must be a JSON object", request
        )
    if not isinstance(payload, dict):
        guard.release()
        return None, ctx.err(
            422, "validation_failed", "request body must be a JSON object", request
        )
    return payload, None


def _model_error(
    request: Request, ctx: Any, exc: ValidationError, guard: Any
) -> JSONResponse:
    """Pydantic 검증 실패 → 422. guard가 있으면 pending claim 해제."""
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(p) for p in first.get("loc") or ()) or "body"
    msg = str(first.get("msg") or "invalid request body")
    if guard is not None:
        return guard.error(request, ctx, 422, "validation_failed", f"{field}: {msg}")
    return ctx.err(
        422, "validation_failed", f"{field}: {msg}", request, details={"field": field}
    )


def _svc_error(request: Request, ctx: Any, exc: Exception, guard: Any) -> JSONResponse:
    """service 예외 → HTTP 매핑. 모듈 독스트링의 예외 규약 참조."""
    status = getattr(exc, "status", None)
    code = getattr(exc, "code", None)
    if not isinstance(status, int):
        status = getattr(exc, "http_status", None)
    if not isinstance(code, str) or not code:
        code = type(exc).__name__
    if not isinstance(status, int):
        name = type(exc).__name__.lower()
        if "notfound" in name or "not_found" in name:
            status, code = 404, "not_found"
        elif "conflict" in name or "invalidstate" in name or "invalid_state" in name:
            status, code = 409, "conflict"
        elif "validation" in name:
            status, code = 422, "validation_failed"
        else:
            # 판별 불가 — claim만 해제하고 상위 500 핸들러로 재발생.
            if guard is not None:
                guard.release()
            raise exc
    message = str(exc) or code
    if guard is not None:
        return guard.error(request, ctx, status, code, message)
    return ctx.err(status, code, message, request)


def _page_cursor(rows: list[dict[str, Any]], limit: int) -> str | None:
    return next_cursor(
        rows,
        limit,
        key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")),
    )


def _list_params(
    request: Request, ctx: Any
) -> tuple[int, tuple[str, str] | None, JSONResponse | None]:
    """limit + (정렬키,id) 2파트 커서 파싱 — list 엔드포인트 공통."""
    limit, err = _parse_limit(request, ctx, max_limit=_LIMIT_MAX)
    if err is not None:
        return 0, None, err
    raw = _q(request, "cursor", 4096)
    cursor: tuple[str, str] | None = None
    if raw:
        dec = cursor_decode(raw, parts=2)
        if dec is None:
            return 0, None, ctx.err(422, "invalid_cursor", "cursor is malformed", request)
        cursor = (dec[0], dec[1])
    return limit, cursor, None


def _audit(
    request: Request,
    ctx: Any,
    action: str,
    scope: Any,
    details: dict[str, Any],
) -> None:
    ctx._audit(
        request,
        action,
        organization_id=scope.org_id,
        actor_type=scope.kind,
        actor_id=principal_id(scope),
        details=details,
    )


def register(app: FastAPI, ctx: Any) -> None:
    # ---- Agent definitions ----

    @app.post("/api/v1/runtime/agents", status_code=201)
    async def create_agent(request: Request) -> Any:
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
        payload, err = await _json_body(request, ctx, guard)
        if err is not None:
            return err
        assert payload is not None
        try:
            model = AgentDefinitionIn.model_validate(payload)
        except ValidationError as e:
            return _model_error(request, ctx, e, guard)
        try:
            svc = _runtime_service()
            row = svc.create_agent_definition(
                store,
                organization_id=scope.org_id,
                actor=principal_id(scope),
                **model.model_dump(),
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        resp = dict(row) if isinstance(row, dict) else {"id": str(row)}
        _audit(request, ctx, "runtime_agent_created", scope, {"agent_id": resp.get("id")})
        guard.store_response(status=201, payload=resp, resource_id=str(resp.get("id") or ""))
        return JSONResponse(status_code=201, content=resp)

    @app.get("/api/v1/runtime/agents")
    def list_agents(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, cursor, err = _list_params(request, ctx)
        if err is not None:
            return err
        enabled_raw = _q(request, "enabled", 8).lower()
        enabled: bool | None = None
        if enabled_raw in ("1", "true", "yes"):
            enabled = True
        elif enabled_raw in ("0", "false", "no"):
            enabled = False
        elif enabled_raw:
            return ctx.err(
                422,
                "validation_failed",
                "enabled must be one of true/false",
                request,
                details={"field": "enabled"},
            )
        try:
            svc = _runtime_service()
            rows = svc.list_agent_definitions(
                store,
                scope.org_id,
                enabled=enabled,
                limit=limit + 1,
                cursor=cursor,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, None)
        items = [dict(r) for r in rows[:limit]]
        return {"items": items, "next_cursor": _page_cursor(rows, limit)}

    @app.get("/api/v1/runtime/agents/{agent_id}")
    def get_agent(request: Request, agent_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        try:
            svc = _runtime_service()
            row = svc.get_agent_definition(store, scope.org_id, agent_id)
        except Exception as e:
            return _svc_error(request, ctx, e, None)
        if row is None:
            return ctx.err(404, "not_found", "agent definition not found", request)
        return dict(row)

    @app.patch("/api/v1/runtime/agents/{agent_id}")
    async def update_agent(request: Request, agent_id: str) -> Any:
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
        payload, err = await _json_body(request, ctx, guard)
        if err is not None:
            return err
        assert payload is not None
        try:
            model = AgentDefinitionPatch.model_validate(payload)
        except ValidationError as e:
            return _model_error(request, ctx, e, guard)
        fields = model.model_dump(exclude_unset=True)
        try:
            svc = _runtime_service()
            row = svc.update_agent_definition(
                store,
                scope.org_id,
                agent_id,
                actor=principal_id(scope),
                **fields,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        if row is None:
            return guard.error(request, ctx, 404, "not_found", "agent definition not found")
        resp = dict(row)
        _audit(
            request,
            ctx,
            "runtime_agent_updated",
            scope,
            {"agent_id": agent_id, "fields": sorted(fields.keys())},
        )
        guard.store_response(status=200, payload=resp, resource_id=agent_id)
        return resp

    @app.delete("/api/v1/runtime/agents/{agent_id}")
    async def delete_agent(request: Request, agent_id: str) -> Any:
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
        try:
            svc = _runtime_service()
            deleted = svc.delete_agent_definition(
                store, scope.org_id, agent_id, actor=principal_id(scope)
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        if not deleted:
            return guard.error(request, ctx, 404, "not_found", "agent definition not found")
        resp = {"id": agent_id, "deleted": True}
        _audit(request, ctx, "runtime_agent_deleted", scope, {"agent_id": agent_id})
        guard.store_response(status=200, payload=resp, resource_id=agent_id)
        return resp

    # ---- Tools ----

    @app.post("/api/v1/runtime/tools", status_code=201)
    async def create_tool(request: Request) -> Any:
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
        payload, err = await _json_body(request, ctx, guard)
        if err is not None:
            return err
        assert payload is not None
        try:
            model = ToolIn.model_validate(payload)
        except ValidationError as e:
            return _model_error(request, ctx, e, guard)
        fields = model.model_dump()
        # 계약: side_effect=write이면 requires_approval 강제 true.
        if fields["side_effect"] == "write":
            fields["requires_approval"] = True
        if not isinstance(fields["input_schema"], dict):
            return guard.error(
                request,
                ctx,
                422,
                "validation_failed",
                "input_schema must be a JSON Schema object",
            )
        try:
            svc = _runtime_service()
            row = svc.create_tool(
                store,
                organization_id=scope.org_id,
                actor=principal_id(scope),
                **fields,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        resp = dict(row) if isinstance(row, dict) else {"id": str(row)}
        _audit(request, ctx, "runtime_tool_created", scope, {"tool_id": resp.get("id")})
        guard.store_response(status=201, payload=resp, resource_id=str(resp.get("id") or ""))
        return JSONResponse(status_code=201, content=resp)

    @app.get("/api/v1/runtime/tools")
    def list_tools(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, cursor, err = _list_params(request, ctx)
        if err is not None:
            return err
        enabled_raw = _q(request, "enabled", 8).lower()
        enabled: bool | None = None
        if enabled_raw in ("1", "true", "yes"):
            enabled = True
        elif enabled_raw in ("0", "false", "no"):
            enabled = False
        elif enabled_raw:
            return ctx.err(
                422,
                "validation_failed",
                "enabled must be one of true/false",
                request,
                details={"field": "enabled"},
            )
        try:
            svc = _runtime_service()
            rows = svc.list_tools(
                store,
                scope.org_id,
                enabled=enabled,
                limit=limit + 1,
                cursor=cursor,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, None)
        items = [dict(r) for r in rows[:limit]]
        return {"items": items, "next_cursor": _page_cursor(rows, limit)}

    @app.patch("/api/v1/runtime/tools/{tool_id}")
    async def update_tool(request: Request, tool_id: str) -> Any:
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
        payload, err = await _json_body(request, ctx, guard)
        if err is not None:
            return err
        assert payload is not None
        try:
            model = ToolPatch.model_validate(payload)
        except ValidationError as e:
            return _model_error(request, ctx, e, guard)
        fields = model.model_dump(exclude_unset=True)
        # 부분 수정 결과 side_effect=write + requires_approval=false 조합을
        # 방지 — 최종 상태 기준으로 강제한다. 현재 값은 get_tool으로 확인.
        if "side_effect" in fields or "requires_approval" in fields:
            try:
                svc = _runtime_service()
                current = svc.get_tool(store, scope.org_id, tool_id)
            except Exception as e:
                return _svc_error(request, ctx, e, guard)
            if current is None:
                return guard.error(
                    request, ctx, 404, "not_found", "tool not found"
                )
            merged_effect = fields.get(
                "side_effect", current.get("side_effect") or "read"
            )
            if merged_effect == "write":
                fields["requires_approval"] = True
        try:
            svc = _runtime_service()
            row = svc.update_tool(
                store,
                scope.org_id,
                tool_id,
                actor=principal_id(scope),
                **fields,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        if row is None:
            return guard.error(request, ctx, 404, "not_found", "tool not found")
        resp = dict(row)
        _audit(
            request,
            ctx,
            "runtime_tool_updated",
            scope,
            {"tool_id": tool_id, "fields": sorted(fields.keys())},
        )
        guard.store_response(status=200, payload=resp, resource_id=tool_id)
        return resp

    # ---- Sessions ----

    @app.post("/api/v1/runtime/sessions", status_code=201)
    async def create_session(request: Request) -> Any:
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
        payload, err = await _json_body(request, ctx, guard)
        if err is not None:
            return err
        assert payload is not None
        try:
            model = SessionIn.model_validate(payload)
        except ValidationError as e:
            return _model_error(request, ctx, e, guard)
        try:
            svc = _runtime_service()
            # agent 존재·조직 스코프 확인 — 다른 조직 agent_id는 404로 숨긴다.
            agent = svc.get_agent_definition(store, scope.org_id, model.agent_id)
            if agent is None:
                return guard.error(
                    request, ctx, 404, "not_found", "agent definition not found"
                )
            row = svc.create_session(
                store,
                organization_id=scope.org_id,
                agent_id=model.agent_id,
                title=model.title,
                actor=principal_id(scope),
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        resp = dict(row) if isinstance(row, dict) else {"id": str(row)}
        _audit(
            request,
            ctx,
            "runtime_session_created",
            scope,
            {"session_id": resp.get("id"), "agent_id": model.agent_id},
        )
        guard.store_response(status=201, payload=resp, resource_id=str(resp.get("id") or ""))
        return JSONResponse(status_code=201, content=resp)

    @app.get("/api/v1/runtime/sessions")
    def list_sessions(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, cursor, err = _list_params(request, ctx)
        if err is not None:
            return err
        agent_id = _q(request, "agent_id", 128)
        try:
            svc = _runtime_service()
            rows = svc.list_sessions(
                store,
                scope.org_id,
                agent_id=agent_id or None,
                limit=limit + 1,
                cursor=cursor,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, None)
        items = [dict(r) for r in rows[:limit]]
        return {"items": items, "next_cursor": _page_cursor(rows, limit)}

    @app.get("/api/v1/runtime/sessions/{session_id}/messages")
    def list_session_messages(request: Request, session_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, cursor, err = _list_params(request, ctx)
        if err is not None:
            return err
        try:
            svc = _runtime_service()
            session = svc.get_session(store, scope.org_id, session_id)
            if session is None:
                return ctx.err(404, "not_found", "session not found", request)
            rows = svc.list_session_messages(
                store,
                scope.org_id,
                session_id,
                limit=limit + 1,
                cursor=cursor,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, None)
        items = [dict(r) for r in rows[:limit]]
        return {"items": items, "next_cursor": _page_cursor(rows, limit)}

    # ---- Runs ----

    @app.post("/api/v1/runtime/runs", status_code=202)
    async def create_run(request: Request) -> Any:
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
        payload, err = await _json_body(request, ctx, guard)
        if err is not None:
            return err
        assert payload is not None
        try:
            model = RunCreateIn.model_validate(payload)
        except ValidationError as e:
            return _model_error(request, ctx, e, guard)
        try:
            svc = _runtime_service()
            # agent 존재·조직 스코프 확인.
            agent = svc.get_agent_definition(store, scope.org_id, model.agent_id)
            if agent is None:
                return guard.error(
                    request, ctx, 404, "not_found", "agent definition not found"
                )
            # session_id가 오면 같은 조직의 runtime session이어야 한다.
            session_id = (model.session_id or "").strip() or None
            if session_id is not None:
                session = svc.get_session(store, scope.org_id, session_id)
                if session is None:
                    return guard.error(
                        request, ctx, 404, "not_found", "session not found"
                    )
            run = svc.start_run(
                store,
                settings,
                org_id=scope.org_id,
                agent_id=model.agent_id,
                task=model.task,
                session_id=session_id,
                actor=principal_id(scope),
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        run_d = dict(run) if isinstance(run, dict) else {}
        resp = {
            "run_id": run_d.get("run_id") or run_d.get("id") or "",
            "session_id": run_d.get("session_id") or session_id or "",
            "status": run_d.get("status") or "queued",
        }
        _audit(
            request,
            ctx,
            "runtime_run_started",
            scope,
            {
                "run_id": resp["run_id"],
                "agent_id": model.agent_id,
                "session_id": resp["session_id"],
            },
        )
        guard.store_response(status=202, payload=resp, resource_id=resp["run_id"])
        return JSONResponse(status_code=202, content=resp)

    @app.get("/api/v1/runtime/runs/{run_id}")
    def get_run(request: Request, run_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        try:
            svc = _runtime_service()
            run = svc.get_run(store, scope.org_id, run_id)
        except Exception as e:
            return _svc_error(request, ctx, e, None)
        if run is None:
            return ctx.err(404, "not_found", "run not found", request)
        return dict(run)

    @app.get("/api/v1/runtime/runs/{run_id}/events")
    def list_run_events(request: Request, run_id: str) -> Any:
        """run의 step events — 기존 observability events 테이블과 동일
        스키마·커서(receive_cursor DESC keyset)."""
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        # runs 행은 org 스코프로 확인 — 다른 조직 run_id는 404.
        run = store.get_run(run_id)
        if run is None or str(run.get("organization_id") or "") != scope.org_id:
            return ctx.err(404, "not_found", "run not found", request)
        limit, err = _parse_limit(request, ctx, max_limit=_LIMIT_MAX)
        if err is not None:
            return err
        raw_cursor = _q(request, "cursor", 64)
        before_cursor: int | None = None
        if raw_cursor:
            try:
                before_cursor = int(raw_cursor)
                if before_cursor < 0:
                    raise ValueError
            except ValueError:
                return ctx.err(
                    422,
                    "invalid_cursor",
                    "cursor must be a receive_cursor integer",
                    request,
                )
        rows = store.list_events(
            scope.org_id,
            resolved_run_id=run_id,
            before_cursor=before_cursor,
            limit=limit + 1,
        )
        page = rows[:limit]
        nc = None
        if len(rows) > limit and page:
            nc = str(page[-1].get("receive_cursor") or "")
        return {"items": [_event_view(r) for r in page], "next_cursor": nc}

    @app.post("/api/v1/runtime/runs/{run_id}/cancel")
    async def cancel_run(request: Request, run_id: str) -> Any:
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
        try:
            svc = _runtime_service()
            row = svc.cancel_run(
                store, scope.org_id, run_id, actor=principal_id(scope)
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        if row is None:
            return guard.error(request, ctx, 404, "not_found", "run not found")
        resp = dict(row)
        _audit(
            request,
            ctx,
            "runtime_run_cancelled",
            scope,
            {"run_id": run_id, "status": resp.get("status")},
        )
        guard.store_response(status=200, payload=resp, resource_id=run_id)
        return resp

    @app.post("/api/v1/runtime/runs/{run_id}/resume")
    async def resume_run(request: Request, run_id: str) -> Any:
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
        try:
            svc = _runtime_service()
            row = svc.resume_run(
                store, scope.org_id, run_id, actor=principal_id(scope)
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        if row is None:
            return guard.error(request, ctx, 404, "not_found", "run not found")
        resp = dict(row)
        _audit(
            request,
            ctx,
            "runtime_run_resumed",
            scope,
            {"run_id": run_id, "status": resp.get("status")},
        )
        guard.store_response(status=200, payload=resp, resource_id=run_id)
        return resp

    # ---- Faithfulness eval ----

    @app.post("/api/v1/runtime/runs/{run_id}/evaluate")
    async def evaluate_run(request: Request, run_id: str) -> Any:
        """run의 최종 답변 + retrieval context로 faithfulness 채점.

        context는 run 이벤트 payload의 retrieval 필드와 세션의 tool
        메시지에서 best-effort로 수집한다 — 런타임이 아직 context를
        기록하지 않으면 빈 문자열로 judge를 호출한다(신뢰도 낮음을
        reason이 아니라 score=None 경로로 정직하게 보고)."""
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

        run = store.get_run(run_id)
        if run is None or str(run.get("organization_id") or "") != scope.org_id:
            return guard.error(request, ctx, 404, "not_found", "run not found")

        answer, context = _gather_eval_inputs(store, scope.org_id, run_id, run)
        if not answer:
            return guard.error(
                request,
                ctx,
                422,
                "validation_failed",
                "run has no final answer to evaluate",
            )

        judge_model = str(
            getattr(settings, "llm_judge_model", "") or getattr(settings, "llm_model", "") or ""
        )
        if not judge_model:
            return guard.error(
                request,
                ctx,
                503,
                "llm_not_configured",
                "no judge model configured (llm_judge_model/llm_model)",
            )
        try:
            provider = OpenAICompatProvider(settings, model=judge_model)
            result = await asyncio.to_thread(
                faithfulness_score, provider, context=context, claims=[answer]
            )
        except Exception as e:
            return guard.error(
                request, ctx, 502, "judge_failed", f"faithfulness judge failed: {type(e).__name__}"
            )
        if result.get("error") or result.get("score") is None:
            return guard.error(
                request,
                ctx,
                502,
                "judge_failed",
                str(result.get("error") or "faithfulness judge returned no score"),
            )
        verdict = result.get("verdict") or {}
        resp = {
            "run_id": run_id,
            "score": result.get("score"),
            "supported_lines": verdict.get("supported_lines") or [],
            "unsupported_lines": verdict.get("unsupported_lines") or [],
            "reason": verdict.get("reason") or "",
        }
        _audit(
            request,
            ctx,
            "runtime_run_evaluated",
            scope,
            {"run_id": run_id, "score": resp["score"]},
        )
        guard.store_response(status=200, payload=resp, resource_id=run_id)
        return resp

    # ---- Corpus (RAG) ----

    @app.post("/api/v1/runtime/corpus/documents", status_code=201)
    async def create_corpus_document(request: Request) -> Any:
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
        payload, err = await _json_body(request, ctx, guard)
        if err is not None:
            return err
        assert payload is not None
        try:
            model = CorpusDocumentIn.model_validate(payload)
        except ValidationError as e:
            return _model_error(request, ctx, e, guard)
        try:
            svc = _runtime_service()
            row = svc.create_corpus_document(
                store,
                organization_id=scope.org_id,
                actor=principal_id(scope),
                title=model.title,
                source_ref=model.source_ref,
                content=model.content,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        resp = dict(row) if isinstance(row, dict) else {"id": str(row)}
        _audit(
            request,
            ctx,
            "runtime_corpus_document_created",
            scope,
            {"document_id": resp.get("id"), "source_ref": model.source_ref},
        )
        guard.store_response(status=201, payload=resp, resource_id=str(resp.get("id") or ""))
        return JSONResponse(status_code=201, content=resp)

    @app.get("/api/v1/runtime/corpus/documents")
    def list_corpus_documents(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, cursor, err = _list_params(request, ctx)
        if err is not None:
            return err
        try:
            svc = _runtime_service()
            rows = svc.list_corpus_documents(
                store,
                scope.org_id,
                limit=limit + 1,
                cursor=cursor,
            )
        except Exception as e:
            return _svc_error(request, ctx, e, None)
        items = [dict(r) for r in rows[:limit]]
        return {"items": items, "next_cursor": _page_cursor(rows, limit)}

    @app.delete("/api/v1/runtime/corpus/documents/{document_id}")
    async def delete_corpus_document(request: Request, document_id: str) -> Any:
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
        try:
            svc = _runtime_service()
            deleted = svc.delete_corpus_document(
                store, scope.org_id, document_id, actor=principal_id(scope)
            )
        except Exception as e:
            return _svc_error(request, ctx, e, guard)
        if not deleted:
            return guard.error(
                request, ctx, 404, "not_found", "corpus document not found"
            )
        resp = {"id": document_id, "deleted": True}
        _audit(
            request,
            ctx,
            "runtime_corpus_document_deleted",
            scope,
            {"document_id": document_id},
        )
        guard.store_response(status=200, payload=resp, resource_id=document_id)
        return resp


# ---- eval 입력 수집 (best-effort) ----

# run 이벤트 payload에서 retrieval context로 인정하는 키 — 런타임이
# 어떤 이름으로 기록하든 커버하기 위한 후보 목록(contracts/runtime-api.md
# "Event payload 규약"에는 retrieval 전용 type이 없으므로 tool_result/
# state_transition payload의 부분 문자열도 수집한다).
_CONTEXT_KEYS = (
    "retrieval_context",
    "retrieved_chunks",
    "retrieval_results",
    "context",
    "chunks",
)
_ANSWER_KEYS = ("answer", "final_answer", "text", "output")
_ANSWER_TYPES = ("runtime.final_answer", "runtime.answer", "runtime.completed")


def _payload_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _gather_eval_inputs(
    store: Any, org_id: str, run_id: str, run: dict[str, Any]
) -> tuple[str, str]:
    """(final answer, retrieval context) best-effort 수집.

    1) runs/events(최신 200건) — payload의 context 키와 answer 키 스캔.
    2) runtime session의 assistant/tool 메시지 — run_id가 일치하는 행만.
       service.list_session_messages는 선택적 — 없으면 건너뛴다."""
    answer = ""
    context_parts: list[str] = []
    try:
        events = store.list_run_events(org_id, run_id, limit=200)
    except Exception:
        events = []
    for ev in reversed(events):
        payload_raw = ev.get("payload")
        try:
            if isinstance(payload_raw, str):
                payload = json.loads(payload_raw)
            else:
                payload = payload_raw or {}
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            continue
        etype = str(ev.get("type") or "")
        # context 수집 — 키 이름 후보 + type 이름에 retrieval이 들어간 행.
        for key in _CONTEXT_KEYS:
            v = payload.get(key)
            if v:
                context_parts.append(_payload_text(v))
        if "retriev" in etype.lower() or "rag" in etype.lower():
            for k, v in payload.items():
                if k not in _CONTEXT_KEYS and isinstance(v, (str, list, dict)) and v:
                    context_parts.append(_payload_text(v))
        # answer 수집 — 아직 못 찾았을 때만, 최신 이벤트부터.
        if not answer:
            if etype in _ANSWER_TYPES:
                for key in _ANSWER_KEYS:
                    v = payload.get(key)
                    if isinstance(v, str) and v.strip():
                        answer = v.strip()
                        break
            if not answer:
                for key in _ANSWER_KEYS:
                    v = payload.get(key)
                    if isinstance(v, str) and v.strip() and key in ("answer", "final_answer"):
                        answer = v.strip()
                        break
    # runtime session 메시지 — service가 있으면 run의 세션에서 보강.
    session_id = str(run.get("session_id") or "")
    if session_id:
        try:
            svc = _runtime_service()
            msgs = svc.list_session_messages(
                store, org_id, session_id, limit=500, cursor=None
            )
        except Exception:
            msgs = []
        run_msgs = [
            m
            for m in msgs
            if isinstance(m, dict) and str(m.get("run_id") or "") in ("", run_id)
        ]
        for m in reversed(run_msgs):
            role = str(m.get("role") or "")
            content = str(m.get("content") or "").strip()
            if not content:
                continue
            if role == "assistant" and not answer:
                answer = content
            elif role == "tool":
                context_parts.append(content)
            if answer and context_parts:
                break
    # 중복 제거 보존 순서.
    seen: set[str] = set()
    uniq: list[str] = []
    for part in context_parts:
        if part not in seen:
            seen.add(part)
            uniq.append(part)
    return answer, "\n\n".join(uniq)[:32000]
