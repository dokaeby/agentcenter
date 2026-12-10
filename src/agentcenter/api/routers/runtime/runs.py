"""Runs — POST/GET /api/v1/runtime/runs, 이벤트·취소·재개·faithfulness 채점.

runs 모듈은 judge(eval.judge)를 직접 임포트한다 — monkeypatch 경로는
agentcenter.api.routers.runtime.runs.faithfulness_score / rubric_score다.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ....eval.judge import faithfulness_score, rubric_score
from ....llm.provider import OpenAICompatProvider
from ....runtime.conversation.setup import PERSONAL_TOOLS
from ....runtime.models import RunCreateIn
from ...deps import principal_id, require_org
from ..observability._common import _event_view
from ._common import (
    _LIMIT_MAX,
    _audit,
    _begin_guard,
    _gather_eval_inputs,
    _json_body,
    _model_error,
    _parse_limit,
    _q,
    _runtime_service,
    _svc_error,
)


def register(app: FastAPI, ctx: Any) -> None:
    # ---- Runs ----

    @app.post("/api/v1/runtime/runs", status_code=202)
    async def create_run(request: Request) -> Any:
        store = request.app.state.store
        settings = request.app.state.settings
        scope, denied = require_org(request, ctx, store, min_role="viewer")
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
                return guard.error(request, ctx, 404, "not_found", "agent definition not found")
            # viewer는 본인 대화 조회 도구만 가진 에이전트만 시작할 수 있다.
            # 도구의 실제 소유자 검사도 실행 시점에 다시 수행한다.
            if scope.role != "operator":
                raw_tools = agent.get("tools")
                try:
                    tools = json.loads(raw_tools) if isinstance(raw_tools, str) else raw_tools
                except (TypeError, ValueError):
                    tools = []
                if (
                    scope.kind != "session"
                    or agent.get("name") != "Conversation Assistant"
                    or not isinstance(tools, list)
                    or not tools
                    or not set(tools) <= PERSONAL_TOOLS
                ):
                    return guard.error(request, ctx, 403, "forbidden", "agent requires operator")
            elif scope.kind == "api_key" and agent.get("name") == "Conversation Assistant":
                return guard.error(
                    request, ctx, 403, "forbidden", "personal agent requires user session"
                )
            # session_id가 오면 같은 조직의 runtime session이어야 한다.
            session_id = (model.session_id or "").strip() or None
            if session_id is not None:
                session = svc.get_session(store, scope.org_id, session_id)
                if session is None:
                    return guard.error(request, ctx, 404, "not_found", "session not found")
                if scope.role != "operator" and str(
                    session.get("created_by") or ""
                ) != principal_id(scope):
                    return guard.error(request, ctx, 404, "not_found", "session not found")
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
        if run is None or (
            scope.role != "operator" and str(run.get("created_by") or "") != principal_id(scope)
        ):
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
        if (
            run is None
            or str(run.get("organization_id") or "") != scope.org_id
            or (
                scope.role != "operator" and str(run.get("created_by") or "") != principal_id(scope)
            )
        ):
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
            row = svc.cancel_run(store, scope.org_id, run_id, actor=principal_id(scope))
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
            row = svc.resume_run(store, scope.org_id, run_id, actor=principal_id(scope))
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

        answer, context, task = _gather_eval_inputs(store, scope.org_id, run_id, run)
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
        try:
            rubric = await asyncio.to_thread(
                rubric_score, provider, task=task, answer=answer, context=context
            )
        except Exception as e:
            rubric = {"error": type(e).__name__}
        resp = {
            "run_id": run_id,
            "score": result.get("score"),
            "supported_lines": verdict.get("supported_lines") or [],
            "unsupported_lines": verdict.get("unsupported_lines") or [],
            "reason": verdict.get("reason") or "",
            "rubric": rubric,
        }
        _audit(
            request,
            ctx,
            "runtime_run_evaluated",
            scope,
            {
                "run_id": run_id,
                "score": resp["score"],
                "rubric_score": rubric.get("weighted_score"),
                "rubric_passed": rubric.get("passed"),
            },
        )
        guard.store_response(status=200, payload=resp, resource_id=run_id)
        return resp
