"""observability 라우터 — 관제·이력 조회 + 수동 등록 (spec 005 US3/US4/US5).

- GET  /api/v1/agents — viewer+, machine/client/provider/registration_mode/
  connection_state 필터, (created_at,id) ASC 커서 페이지.
  connection_state는 저장값이 아니라 connectors.last_seen_at으로 매 요청
  재계산한다(읽기 경로의 단일 진실 — 30/90/300초 경계는 서버 수신 시각).
- GET  /api/v1/runs — viewer+, session/project/machine/status/model/시간 필터,
  (last_observed_at,id) DESC 커서 페이지.
- GET  /api/v1/runs/{run_id} — run + session + agent + usage + 이벤트 이력.
  다른 조직 리소스는 404(존재 비공개).
- GET  /api/v1/sessions — viewer+, agent/project/client_name/status
  (active|ended — ended_at 파생) 필터, (updated_at,id) DESC 커서 페이지.
  agents 조인 + run_count 포함.
- GET  /api/v1/events — viewer+, run/machine/type/session 필터,
  receive_cursor DESC 커서 페이지.
- GET  /api/v1/events/stream — 권한 필터된 SSE. Last-Event-ID(또는 ?cursor=)
  이후 receive_cursor ASC로 스트리밍. 보존 기간 밖 커서는 410 cursor_expired.
- POST /api/v1/manual-agents — operator+, 수동 등록(201).
- PATCH /api/v1/manual-agents/{agent_id} — operator+, expected_version CAS.

모든 조회는 require_org로 조직 스코프를 강제하고, 대상 리소스의
organization_id가 다르면 404를 반환한다(교차 조직 존재 비공개).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import MAX_PREC, Decimal, InvalidOperation, Overflow, localcontext
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ...services import agents as agents_svc
from ...services import connection as conn_svc
from ...services import manual_agents as manual_svc
from ...services import sse as sse_svc
from ...services.run_projection import RUN_STATUSES
from ..deps import org_resource, principal_id, require_org
from ..idempotency import IdempotencyGuard
from ..pagination import cursor_decode, cursor_encode, next_cursor

_LIMIT_DEFAULT = 50
_LIMIT_MAX = 200
_FIELD_MAX = 256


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


def _q(request: Request, name: str, max_len: int = _FIELD_MAX) -> str:
    return (request.query_params.get(name) or "").strip()[:max_len]


def _machine_connector(store: Any, org_id: str, machine_id: str) -> dict[str, Any] | None:
    """머신의 유효 connector — revoked가 아닌 최신 행 우선."""
    rows = store.list_connectors_for_machine(org_id, machine_id)
    for r in rows:
        if not r.get("revoked_at"):
            return r
    return rows[0] if rows else None


def _agent_view(
    store: Any,
    settings: Any,
    agent: dict[str, Any],
    conn_cache: dict[str, dict[str, Any] | None],
) -> dict[str, Any]:
    """agent 행 → API 표현. connection_state는 항상 재계산한다."""
    machine_id = str(agent.get("machine_id") or "")
    if machine_id not in conn_cache:
        conn_cache[machine_id] = _machine_connector(
            store, str(agent.get("organization_id") or ""), machine_id
        )
    state = conn_svc.agent_connection_state(
        agent,
        {machine_id: conn_cache[machine_id]},
        stale_after_seconds=float(settings.conn_stale_after_seconds),
        offline_after_seconds=float(settings.conn_offline_after_seconds),
    )
    return agents_svc.agent_response(agent, state)


def _event_view(row: dict[str, Any]) -> dict[str, Any]:
    """events 행 → API 표현 — payload는 JSON으로 파싱해 객체로 내린다.

    payload 원문 노출 결정(문서화): events.payload는 커넥터가 보고한
    정규화 관제 데이터로 조직 스코프 viewer 이상에게 원문을 내리는 것이
    디버깅 계약이다(test_audit_masking_canary — 마스킹 대상은 감사
    로그·에러 응답). sensitive_fields의 키-이름 정규식은 token_count
    같은 정상 필드까지 마스킹하므로 여기에는 적용하지 않는다 — payload
    내 민감값 방어가 필요하면 커넥터 계약 측에서 필드 화이트리스트로
    제한하는 방향이 맞다."""
    payload_raw = row.get("payload")
    try:
        payload = json.loads(payload_raw) if payload_raw else {}
    except (TypeError, ValueError):
        payload = {}
    return {
        "id": row.get("id"),
        "event_id": row.get("event_id"),
        "connector_id": row.get("connector_id"),
        "type": row.get("type"),
        "occurred_at": row.get("occurred_at"),
        "received_at": row.get("received_at"),
        "receive_cursor": row.get("receive_cursor"),
        "session_id": row.get("session_id"),
        "run_id": row.get("run_id"),
        "resolved_session_id": row.get("resolved_session_id"),
        "resolved_run_id": row.get("resolved_run_id"),
        "source_epoch": row.get("source_epoch"),
        "source_sequence": row.get("source_sequence"),
        "payload": payload,
        "created_at": row.get("created_at"),
    }


def _run_view(run: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": run.get("id"),
        "session_id": run.get("session_id"),
        "session_external_id": run.get("session_external_id"),
        "external_run_id": run.get("external_run_id"),
        "snapshot_id": run.get("snapshot_id"),
        "project_id": run.get("session_project_id"),
        "agent_id": run.get("agent_id"),
        "machine_id": run.get("agent_machine_id"),
        "client_name": run.get("agent_client_name"),
        "requested_model": run.get("requested_model"),
        "response_model": run.get("response_model"),
        "model_evidence": run.get("model_evidence"),
        "status": run.get("status"),
        "last_source_epoch": run.get("last_source_epoch"),
        "last_source_sequence": run.get("last_source_sequence"),
        "last_observed_at": run.get("last_observed_at"),
        "version": run.get("version"),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
    }


def _session_view(row: dict[str, Any]) -> dict[str, Any]:
    """agent_sessions 행(+agents 조인·run_count) → API 표현.

    status는 저장 컬럼이 아니라 ended_at 유무로 파생한다 —
    ended_at이 있으면 "ended", 없으면 "active"."""
    ended_at = row.get("ended_at")
    return {
        "id": row.get("id"),
        "agent_id": row.get("agent_id"),
        "external_session_id": row.get("external_session_id"),
        "project_id": row.get("project_id"),
        "client_name": row.get("agent_client_name"),
        "display_name": row.get("agent_display_name"),
        "machine_id": row.get("agent_machine_id"),
        "status": "ended" if ended_at else "active",
        "run_count": row.get("run_count"),
        "started_at": row.get("started_at"),
        "ended_at": ended_at,
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _str_field(
    payload: dict[str, Any], name: str, *, required: bool = False,
    max_len: int = _FIELD_MAX,
) -> tuple[str | None, str | None]:
    """요청 본문 문자열 필드 검증 — (값, 오류코드). 오류코드: required/type/length."""
    v = payload.get(name)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            return None, "required"
        return "", None
    if not isinstance(v, str):
        return None, "type"
    s = v.strip()
    if len(s) > max_len:
        return None, "length"
    return s, None


def _field_err(
    request: Request,
    ctx: Any,
    name: str,
    code: str | None,
    guard: IdempotencyGuard | None = None,
) -> JSONResponse | None:
    if code is None:
        return None
    msg = {
        "required": f"{name} is required",
        "type": f"{name} must be a string",
        "length": f"{name} too long",
    }[code]
    if guard is not None:
        # 멱등 claim 이후의 검증 오류 — pending 행을 해제해 재시도를 허용.
        return guard.error(request, ctx, 422, "validation_failed", msg)
    return ctx.err(422, "validation_failed", msg, request)


def register(app: FastAPI, ctx: Any) -> None:
    # ---------------- GET /agents ----------------

    @app.get("/api/v1/agents")
    def list_agents(request: Request) -> Any:
        store = request.app.state.store
        settings = request.app.state.settings
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, err = _parse_limit(request, ctx)
        if err is not None:
            return err

        machine_id = _q(request, "machine_id", 128)
        if machine_id:
            if org_resource(store, scope.org_id, "machine", machine_id) is None:
                return ctx.err(404, "not_found", "machine not found", request)
        client_name = _q(request, "client_name")
        provider_family = _q(request, "provider_family")
        registration_mode = _q(request, "registration_mode", 32)
        if registration_mode and registration_mode not in ("manual", "connector"):
            return ctx.err(
                422, "validation_failed",
                "registration_mode must be manual or connector", request,
            )
        conn_state_filter = _q(request, "connection_state", 32)
        if conn_state_filter and conn_state_filter not in conn_svc.CONNECTION_STATES:
            return ctx.err(
                422, "validation_failed",
                "connection_state must be online/stale/offline/unregistered",
                request,
            )

        raw_cursor = _q(request, "cursor", 4096)
        cursor: tuple[str, str] | None = None
        if raw_cursor:
            dec = cursor_decode(raw_cursor, parts=2)
            if dec is None:
                return ctx.err(422, "invalid_cursor", "cursor is malformed", request)
            cursor = (dec[0], dec[1])

        # connection_state 필터는 계산값이라 SQL로 못 거른다 — 필터가 있으면
        # 원본 페이지를 순회하며 매칭분만 채운다(최대 20페이지 비용 상한).
        # items가 limit에 도달하면 즉시 멈추고 커서는 "마지막으로 emit된 행"에
        # 둔다 — 페이지 끝까지 extend 후 truncate하면 잘려나간 매칭 행이
        # 다음 페이지 커서 뒤에 숨어 영구히 누락된다.
        conn_cache: dict[str, dict[str, Any] | None] = {}
        items: list[dict[str, Any]] = []
        next_cur: str | None = None
        page_cursor = cursor
        exhausted = False
        resume_row: dict[str, Any] | None = None
        for _ in range(20):
            # store는 limit을 그대로 자른다 — +1을 넘겨 has-more를 판정한다.
            rows = store.list_agents(
                scope.org_id,
                machine_id=machine_id,
                client_name=client_name,
                provider_family=provider_family,
                registration_mode=registration_mode,
                limit=limit + 1,
                cursor=page_cursor,
            )
            has_more = len(rows) > limit
            page = rows[:limit]
            if not page:
                exhausted = True
                break
            pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for r in page:
                v = _agent_view(store, settings, r, conn_cache)
                if not conn_state_filter or v["connection_state"] == conn_state_filter:
                    pairs.append((r, v))
            remaining = limit - len(items)
            take = pairs[:remaining]
            items.extend(v for _, v in take)
            if len(items) >= limit:
                # emit 상한 — 잘려나간 매칭 행이 있어도 커서는 마지막 emit 행.
                # 남은 매칭 또는 미검사 행이 있을 때만 next_cursor를 발급한다.
                resume_row = take[-1][0]
                if len(pairs) > len(take) or has_more:
                    next_cur = cursor_encode(
                        str(resume_row.get("created_at") or ""),
                        str(resume_row.get("id") or ""),
                    )
                break
            # 페이지를 끝까지 검사했다 — 재개점은 마지막 검사 행.
            resume_row = page[-1]
            if not has_more:
                exhausted = True
                break
            page_cursor = (
                str(page[-1].get("created_at") or ""),
                str(page[-1].get("id") or ""),
            )
        # 20페이지 상한까지 소진했는데 미소진 행이 남았으면 재개 커서 발급.
        if not exhausted and next_cur is None and resume_row is not None:
            next_cur = cursor_encode(
                str(resume_row.get("created_at") or ""),
                str(resume_row.get("id") or ""),
            )
        return {"items": items, "next_cursor": next_cur}

    # ---------------- GET /runs ----------------

    @app.get("/api/v1/runs")
    def list_runs(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, err = _parse_limit(request, ctx)
        if err is not None:
            return err

        session_id = _q(request, "session_id", 128)
        project_id = _q(request, "project_id", 128)
        machine_id = _q(request, "machine_id", 128)
        status = _q(request, "status", 32)
        if status and status not in RUN_STATUSES:
            return ctx.err(
                422, "validation_failed",
                f"status must be one of {list(RUN_STATUSES)}", request,
            )
        model = _q(request, "model")
        observed_from = _q(request, "from", 64)
        observed_to = _q(request, "to", 64)

        # session_id 필터: 내부 id 또는 외부 session id 모두 허용.
        internal_session_id = ""
        if session_id:
            sess = store.find_agent_session_by_external(scope.org_id, session_id)
            if sess is None:
                return {"items": [], "next_cursor": None}
            internal_session_id = str(sess.get("id") or "")

        raw_cursor = _q(request, "cursor", 4096)
        cursor: tuple[str, str] | None = None
        if raw_cursor:
            dec = cursor_decode(raw_cursor, parts=2)
            if dec is None:
                return ctx.err(422, "invalid_cursor", "cursor is malformed", request)
            cursor = (dec[0], dec[1])

        rows = store.list_runs(
            scope.org_id,
            session_id=internal_session_id,
            project_id=project_id,
            machine_id=machine_id,
            status=status,
            model=model,
            observed_from=observed_from,
            observed_to=observed_to,
            limit=limit + 1,
            cursor=cursor,
        )
        nc = next_cursor(
            rows, limit,
            key=lambda r: (
                str(r.get("last_observed_at") or ""), str(r.get("id") or "")
            ),
        )
        return {"items": [_run_view(r) for r in rows[:limit]], "next_cursor": nc}

    # ---------------- GET /sessions ----------------

    @app.get("/api/v1/sessions")
    def list_sessions(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, err = _parse_limit(request, ctx)
        if err is not None:
            return err

        agent_id = _q(request, "agent_id", 128)
        project_id = _q(request, "project_id", 128)
        client_name = _q(request, "client_name")
        status = _q(request, "status", 32)
        if status and status not in ("active", "ended"):
            return ctx.err(
                422, "validation_failed",
                "status must be active or ended", request,
            )

        raw_cursor = _q(request, "cursor", 4096)
        cursor: tuple[str, str] | None = None
        if raw_cursor:
            dec = cursor_decode(raw_cursor, parts=2)
            if dec is None:
                return ctx.err(422, "invalid_cursor", "cursor is malformed", request)
            cursor = (dec[0], dec[1])

        rows = store.list_agent_sessions(
            scope.org_id,
            agent_id=agent_id,
            project_id=project_id,
            client_name=client_name,
            status=status,
            limit=limit + 1,
            cursor=cursor,
        )
        nc = next_cursor(
            rows, limit,
            key=lambda r: (
                str(r.get("updated_at") or ""), str(r.get("id") or "")
            ),
        )
        return {"items": [_session_view(r) for r in rows[:limit]], "next_cursor": nc}

    # ---------------- GET /runs/{run_id} ----------------

    @app.get("/api/v1/runs/{run_id}")
    def get_run(request: Request, run_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        run = store.get_run(run_id)
        if run is None or str(run.get("organization_id") or "") != scope.org_id:
            return ctx.err(404, "not_found", "run not found", request)
        # list_runs의 조인 필드를 단건 조회에도 동일하게 붙인다.
        joined = store._conn.execute(
            "SELECT r.*, s.external_session_id AS session_external_id,"
            " s.project_id AS session_project_id,"
            " a.id AS agent_id, a.machine_id AS agent_machine_id,"
            " a.client_name AS agent_client_name"
            " FROM runs r"
            " JOIN agent_sessions s ON s.id = r.session_id"
            " JOIN agents a ON a.id = s.agent_id"
            " WHERE r.id=?",
            (run_id,),
        ).fetchone()
        run_view = _run_view(dict(joined) if joined else run)
        session = store.get_agent_session_by_id(str(run.get("session_id") or ""))
        agent = store.get_agent(str(session.get("agent_id") or "")) if session else None
        usage = store.list_usage_for_run(scope.org_id, run_id)
        history = store.list_run_events(scope.org_id, run_id, limit=_LIMIT_MAX)
        # T032 — snapshot_id로 실행 당시 인벤토리 구성(configuration_hash)을
        # 연결한다. snapshot이 없거나 다른 조직 것이면 비워 둔다(G3 해시 계약).
        configuration: dict[str, Any] = {}
        snapshot_id = str(run.get("snapshot_id") or "")
        if snapshot_id:
            snap = store.get_inventory_snapshot(snapshot_id)
            if snap is not None and str(snap.get("organization_id") or "") == scope.org_id:
                configuration = {
                    "snapshot_id": snapshot_id,
                    "configuration_hash": snap.get("configuration_hash"),
                    "machine_id": snap.get("machine_id"),
                    "observed_at": snap.get("observed_at"),
                }
        ctx._audit(
            request,
            "observability_run_viewed",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={"run_id": run_id},
        )
        return {
            "run": run_view,
            "session": session,
            "agent": agent,
            "configuration": configuration,
            "usage": usage,
            "history": [_event_view(e) for e in history],
        }

    # ---------------- GET /events ----------------

    @app.get("/api/v1/events")
    def list_events(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, err = _parse_limit(request, ctx)
        if err is not None:
            return err

        run_id = _q(request, "run_id", 128)
        machine_id = _q(request, "machine_id", 128)
        etype = _q(request, "type", 64)
        session_id = _q(request, "session_id", 128)

        # run_id — 내부 run id면 resolved_run_id로, 아니면 외부 run_id 원문으로.
        resolved_run_id = ""
        external_run_id = ""
        if run_id:
            run = store.get_run(run_id)
            if run is not None and str(run.get("organization_id") or "") == scope.org_id:
                resolved_run_id = run_id
            else:
                external_run_id = run_id

        if machine_id:
            if org_resource(store, scope.org_id, "machine", machine_id) is None:
                return ctx.err(404, "not_found", "machine not found", request)

        raw_cursor = _q(request, "cursor", 64)
        before_cursor: int | None = None
        if raw_cursor:
            try:
                before_cursor = int(raw_cursor)
                if before_cursor < 0:
                    raise ValueError
            except ValueError:
                return ctx.err(
                    422, "invalid_cursor",
                    "cursor must be a receive_cursor integer", request,
                )

        rows = store.list_events(
            scope.org_id,
            run_id=external_run_id,
            machine_id=machine_id,
            type=etype,
            session_id=session_id,
            resolved_run_id=resolved_run_id,
            before_cursor=before_cursor,
            limit=limit + 1,
        )
        # next_cursor는 페이지 마지막 행의 receive_cursor.
        page = rows[:limit]
        nc = None
        if len(rows) > limit and page:
            nc = str(page[-1].get("receive_cursor") or "")
        return {"items": [_event_view(r) for r in page], "next_cursor": nc}

    # ---------------- GET /events/stream (SSE) ----------------

    @app.get("/api/v1/events/stream")
    async def stream_events(request: Request) -> Any:
        store = request.app.state.store
        settings = request.app.state.settings
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None

        etype = _q(request, "type", 64)
        machine_id = _q(request, "machine_id", 128)
        run_id = _q(request, "run_id", 128)
        session_id = _q(request, "session_id", 128)

        # run_id 필터 — GET /events와 동일하게 내부/외부 id를 구분한다.
        sse_resolved_run_id = ""
        sse_external_run_id = ""
        if run_id:
            run = store.get_run(run_id)
            if run is not None and str(run.get("organization_id") or "") == scope.org_id:
                sse_resolved_run_id = run_id
            else:
                sse_external_run_id = run_id

        # 커서 해석 — Last-Event-ID 헤더 우선, ?cursor= 차선 (services/sse).
        after_cursor, cursor_err = sse_svc.resolve_after_cursor(
            store,
            scope.org_id,
            last_event_id=request.headers.get("last-event-id") or "",
            query_cursor=request.query_params.get("cursor") or "",
        )
        if cursor_err == "invalid_cursor":
            return ctx.err(
                422, "invalid_cursor",
                "cursor must be a receive_cursor integer", request,
            )
        if cursor_err == "cursor_expired":
            return ctx.err(
                410, "cursor_expired",
                "event cursor is older than the retention window", request,
            )
        assert after_cursor is not None

        poll = float(getattr(settings, "sse_poll_seconds", 1.0))
        keepalive = float(getattr(settings, "sse_keepalive_seconds", 15.0))

        async def event_stream():
            cursor = after_cursor or 0
            last_emit = asyncio.get_event_loop().time()
            try:
                while True:
                    rows = await asyncio.to_thread(
                        store.list_events,
                        scope.org_id,
                        run_id=sse_external_run_id,
                        machine_id=machine_id,
                        type=etype,
                        session_id=session_id,
                        resolved_run_id=sse_resolved_run_id,
                        after_cursor=cursor,
                        limit=_LIMIT_MAX,
                    )
                    for r in rows:
                        cursor = int(r.get("receive_cursor") or cursor)
                        view = _event_view(r)
                        data = json.dumps(view, ensure_ascii=False)
                        # SSE `event:` 라인 방어적 sanitize — ingest 검증을
                        # 거치지 않은 레거시/직접 삽입 행도 프레임 분할이
                        # 불가능하게 CR/LF를 제거하고 길이를 캡한다.
                        ev_type = "".join(
                            ch for ch in str(view.get("type") or "event")
                            if ch not in "\r\n"
                        )[:128] or "event"
                        yield f"id: {cursor}\nevent: {ev_type}\ndata: {data}\n\n"
                        last_emit = asyncio.get_event_loop().time()
                    now_t = asyncio.get_event_loop().time()
                    if now_t - last_emit >= keepalive:
                        yield ": keep-alive\n\n"
                        last_emit = now_t
                    await asyncio.sleep(poll)
            except asyncio.CancelledError:
                return

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # ---------------- GET /usage/summary ----------------

    @app.get("/api/v1/usage/summary")
    def usage_summary(request: Request) -> Any:
        """토큰 사용량 집계 — viewer+. days=1..90(기본 30).

        usage_records를 Python에서 집계한다 — estimated_cost가 TEXT
        십진 문자열이고 통화가 섞일 수 있어 SQL SUM이 아닌 코드 집계가
        정직하다(null≠0 원칙 유지: 미수집 토큰은 0이 아니라 집계 제외)."""
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        if "days" in request.query_params:
            try:
                days = int(_q(request, "days", 8))
            except ValueError:
                days = -1
        else:
            days = 30
        if not 1 <= days <= 90:
            return ctx.err(
                422, "validation_failed", "days must be an integer between 1 and 90", request
            )
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        rows = store.list_usage_since(scope.org_id, since)

        def _cost(value: Any) -> Decimal | None:
            if value in (None, ""):
                return None
            try:
                d = Decimal(str(value))
            except InvalidOperation:
                return None
            # NaN/Infinity는 합산 시 InvalidOperation을 유발한다.
            return d if d.is_finite() else None

        token_keys = ("input_tokens", "output_tokens", "cached_tokens")

        def _bucket() -> dict[str, Any]:
            # 토큰 필드는 미수집(NULL)이면 None 유지 — 0으로 변환 금지(null≠0).
            return {
                "records": 0,
                "input_tokens": None,
                "output_tokens": None,
                "cached_tokens": None,
                "cost_by_currency": {},
            }

        def _add_cost(costs: dict[str, Decimal], cur: str, cost: Decimal) -> None:
            try:
                # 기본 context 정밀도(28자리)는 유효한 고정밀 비용을 조용히
                # 반올림한다 — 정밀도를 최대치로 올려 정확히 합산. 지수
                # 한계(Emax)를 넘는 값은 Overflow — 해당 버킷만 건너뛴다.
                with localcontext() as lc:
                    lc.prec = MAX_PREC
                    costs[cur] = costs.get(cur, Decimal(0)) + cost
            except (InvalidOperation, Overflow):
                pass

        def _acc(bucket: dict[str, Any], r: dict[str, Any]) -> None:
            bucket["records"] += 1
            for key in token_keys:
                v = r.get(key)
                if v is not None:
                    bucket[key] = (bucket[key] or 0) + int(v)

        daily: dict[str, dict[str, Any]] = {}
        prov_groups: dict[str, dict[str, Any]] = {}
        model_groups: dict[str, dict[str, Any]] = {}
        day_prov: dict[tuple[str, str], int] = {}
        totals: dict[str, Any] = {"records": 0, **{k: None for k in token_keys}}
        cost_by_currency: dict[str, Decimal] = {}
        for r in rows:
            day = str(r.get("created_at") or "")[:10]
            # 미해석(LEFT JOIN 실패)은 빈 키 — 실제 "unknown" 이름의
            # provider/model과 충돌하지 않도록 구분한다.
            pkey = str(r.get("provider_key") or "")
            mkey = str(r.get("model_key") or "")

            d = daily.setdefault(day, {"date": day, **_bucket()})
            pg = prov_groups.setdefault(
                pkey,
                {
                    **_bucket(),
                    "key": pkey,
                    "label": (
                        str(r.get("provider_label") or "") or pkey or "미확인"
                    ),
                    "family": str(r.get("provider_family") or ""),
                },
            )
            mg = model_groups.setdefault(mkey, {**_bucket(), "key": mkey})
            for b in (d, pg, mg):
                _acc(b, r)
            totals["records"] += 1
            for key in token_keys:
                v = r.get(key)
                if v is not None:
                    totals[key] = (totals[key] or 0) + int(v)

            # 차트용 일별 프로바이더 토큰 — 측정된 값만 합산(미수집은 제외).
            measured = [int(r[k]) for k in token_keys if r.get(k) is not None]
            if measured:
                day_prov[(day, pkey)] = day_prov.get((day, pkey), 0) + sum(measured)

            cost = _cost(r.get("estimated_cost"))
            if cost is not None:
                cur = str(r.get("currency") or "")
                for costs in (
                    d["cost_by_currency"],
                    pg["cost_by_currency"],
                    mg["cost_by_currency"],
                    cost_by_currency,
                ):
                    _add_cost(costs, cur, cost)

        has_tokens = any(totals[k] is not None for k in token_keys)
        grand_tokens = (
            sum(totals[k] or 0 for k in token_keys) if has_tokens else None
        )

        def _group_out(g: dict[str, Any]) -> dict[str, Any]:
            parts = [g[k] for k in token_keys]
            total = (
                sum(v or 0 for v in parts) if any(v is not None for v in parts) else None
            )
            out = {
                "key": g["key"],
                "records": g["records"],
                **{k: g[k] for k in token_keys},
                "total_tokens": total,
                "share": (
                    round(total / grand_tokens, 4)
                    if total is not None and grand_tokens
                    else None
                ),
                # Decimal을 문자열로 반환 — float 변환은 정밀도 손실과
                # 1e10000급 값의 inf→JSON 직렬화 500을 유발한다.
                "cost_by_currency": {
                    k: str(v) for k, v in g["cost_by_currency"].items()
                },
            }
            if "label" in g:
                out["label"] = g["label"]
                out["family"] = g["family"]
            return out

        by_provider = sorted(
            (_group_out(g) for g in prov_groups.values()),
            key=lambda x: (x["total_tokens"] is None, -(x["total_tokens"] or 0)),
        )
        by_model = sorted(
            (_group_out(g) for g in model_groups.values()),
            key=lambda x: (x["total_tokens"] is None, -(x["total_tokens"] or 0)),
        )

        # 일별 × 프로바이더 토큰 — 상위 5개 + 기타로 묶어 스택 차트용.
        top_keys = [g["key"] for g in by_provider[:5]]
        providers_daily: dict[str, dict[str, Any]] = {}
        for (day, pkey), tok in day_prov.items():
            pd = providers_daily.setdefault(day, {"date": day, "tokens": {}, "other": 0})
            if pkey in top_keys:
                pd["tokens"][pkey] = pd["tokens"].get(pkey, 0) + tok
            else:
                pd["other"] += tok

        # 페이스 추정 — phosphor-hud의 burn rate에 대응: 최근 7개 관측일
        # 평균을 전주 같은 길이와 비교한다(쿼터 %가 아닌 토큰량 기준).
        dates = sorted(daily)
        recent, prev = dates[-7:], dates[-14:-7]

        def _day_tokens(dd: dict[str, Any]) -> int:
            vals = [dd[k] for k in token_keys if dd[k] is not None]
            return sum(vals) if vals else 0

        last7 = sum(_day_tokens(daily[x]) for x in recent)
        prev7 = sum(_day_tokens(daily[x]) for x in prev)
        # 서로 다른 길이의 창을 비교하지 않도록 일평균으로 정규화한다 —
        # 관측일이 7일 미만이면 있는 만큼만 평균을 낸다.
        last_avg = round(last7 / len(recent), 1) if recent else None
        prev_avg = round(prev7 / len(prev), 1) if prev else None
        trend = {
            "window": 7,
            "observed_days": len(dates),
            "last_days": len(recent),
            "prev_days": len(prev),
            "last_tokens": last7,
            "prev_tokens": prev7 if prev else None,
            "last_avg": last_avg,
            "prev_avg": prev_avg,
            "delta_pct": (
                round((last_avg - prev_avg) / prev_avg * 100, 1)
                if last_avg is not None and prev_avg
                else None
            ),
            "daily_avg": last_avg,
            "month_projection": (
                round(last_avg * 30) if last_avg is not None else None
            ),
        }

        def _day_out(d: dict[str, Any]) -> dict[str, Any]:
            return {
                "date": d["date"],
                "records": d["records"],
                "input_tokens": d["input_tokens"],
                "output_tokens": d["output_tokens"],
                "cached_tokens": d["cached_tokens"],
                "cost_by_currency": {
                    k: str(v) for k, v in d["cost_by_currency"].items()
                },
            }

        return {
            "days": days,
            "since": since[:10],
            "totals": {
                **totals,
                "total_tokens": grand_tokens,
                "cost_by_currency": {
                    k: str(v) for k, v in cost_by_currency.items()
                },
            },
            "daily": [_day_out(d) for d in daily.values()],
            "by_provider": by_provider,
            "by_model": by_model,
            "providers_daily": [
                providers_daily[x] for x in sorted(providers_daily)
            ],
            "trend": trend,
        }

    # ---------------- POST /manual-agents ----------------

    @app.post("/api/v1/manual-agents", status_code=201)
    async def create_manual_agent(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = IdempotencyGuard.begin(
            request,
            store,
            principal_id=principal_id(scope),
            route=f"{request.method} {request.url.path}",
            body=body,
        )
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            guard.release()
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)
        if not isinstance(payload, dict):
            guard.release()
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)

        # 클라이언트 provenance 필드는 받지 않는다 — 서버가 manual로 강제.
        forbidden = {"evidence", "registration_mode", "response_model",
                     "confirmed_by", "last_confirmed_at", "connection_state"}
        claimed = forbidden & set(payload)
        if claimed:
            return guard.error(
                request,
                ctx,
                422,
                "validation_failed",
                f"server-owned fields cannot be set: {sorted(claimed)}",
            )

        machine_id, bad = _str_field(payload, "machine_id", required=True, max_len=128)
        ferr = _field_err(request, ctx, "machine_id", bad, guard=guard)
        if ferr is not None:
            return ferr
        assert machine_id is not None
        machine = org_resource(store, scope.org_id, "machine", machine_id)
        if machine is None:
            return guard.error(request, ctx, 404, "not_found", "machine not found")
        client_name, bad = _str_field(payload, "client_name", required=True)
        ferr = _field_err(request, ctx, "client_name", bad, guard=guard)
        if ferr is not None:
            return ferr
        assert client_name is not None

        fields: dict[str, str] = {}
        for name in ("client_version", "provider_family", "surface",
                     "model_label", "reported_work_status"):
            v, bad = _str_field(payload, name)
            ferr = _field_err(request, ctx, name, bad, guard=guard)
            if ferr is not None:
                return ferr
            fields[name] = v or ""

        # expected_version — POST에서는 생성 전 버전이 없으므로 0/미지정만 허용.
        ev = payload.get("expected_version")
        if ev is not None and ev != 0:
            return guard.error(
                request,
                ctx,
                422,
                "validation_failed",
                "expected_version must be 0 or omitted on create",
            )

        agent = manual_svc.create_manual_agent(
            store,
            organization_id=scope.org_id,
            user_id=scope.user_id or principal_id(scope),
            machine_id=machine_id,
            client_name=client_name,
            client_version=str(fields.get("client_version") or ""),
            provider_family=str(fields.get("provider_family") or ""),
            surface=str(fields.get("surface") or ""),
            model_label=fields.get("model_label") or None,
            reported_work_status=fields.get("reported_work_status") or None,
        )
        view = _agent_view(store, request.app.state.settings, agent, {})
        ctx._audit(
            request,
            "manual_agent_registered",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={
                "agent_id": agent.get("id"),
                "machine_id": machine_id,
                "client_name": client_name,
            },
        )
        guard.store_response(status=201, payload=view, resource_id=str(agent.get("id")))
        return JSONResponse(status_code=201, content=view)

    # ---------------- PATCH /manual-agents/{agent_id} ----------------

    @app.patch("/api/v1/manual-agents/{agent_id}")
    async def update_manual_agent(request: Request, agent_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = IdempotencyGuard.begin(
            request,
            store,
            principal_id=principal_id(scope),
            route=f"{request.method} {request.url.path}",
            body=body,
        )
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            guard.release()
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)
        if not isinstance(payload, dict):
            guard.release()
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)

        ev = payload.get("expected_version")
        if not isinstance(ev, int) or isinstance(ev, bool) or ev < 1:
            return guard.error(
                request,
                ctx,
                422,
                "validation_failed",
                "expected_version (positive integer) is required",
            )

        # agents 스키마상 NOT NULL인 patchable 필드 — null을 허용하면
        # UPDATE가 IntegrityError(500)로 실패한다. 422로 사전 거부.
        not_null_fields = {"display_name", "client_name",
                           "provider_family", "surface"}
        fields: dict[str, Any] = {}
        for name in manual_svc.PATCHABLE_AGENT_FIELDS:
            if name not in payload:
                continue
            v = payload[name]
            if v is None and name in not_null_fields:
                return guard.error(
                    request, ctx, 422, "validation_failed", f"{name} cannot be null"
                )
            if v is not None and not isinstance(v, str):
                return guard.error(
                    request, ctx, 422, "validation_failed", f"{name} must be a string"
                )
            if isinstance(v, str) and len(v.strip()) > _FIELD_MAX:
                return guard.error(
                    request, ctx, 422, "validation_failed", f"{name} too long"
                )
            fields[name] = (v or "").strip() if isinstance(v, str) else v
        client_version_raw = payload.get("client_version")
        client_version: str | None = None
        if client_version_raw is not None:
            if not isinstance(client_version_raw, str):
                return guard.error(
                    request, ctx, 422, "validation_failed",
                    "client_version must be a string",
                )
            client_version = client_version_raw.strip()[:256]

        try:
            updated = manual_svc.update_manual_agent(
                store,
                organization_id=scope.org_id,
                agent_id=agent_id,
                user_id=scope.user_id or principal_id(scope),
                expected_version=ev,
                fields=fields,
                client_version=client_version,
            )
        except manual_svc.ManualAgentError as e:
            status = {
                "not_found": 404,
                "version_conflict": 409,
                "not_manual_agent": 409,
            }.get(e.code, 422)
            code = {
                "not_found": "not_found",
                "version_conflict": "version_conflict",
                "not_manual_agent": "not_manual_agent",
            }.get(e.code, "validation_failed")
            return guard.error(request, ctx, status, code, e.message)

        view = _agent_view(store, request.app.state.settings, updated, {})
        ctx._audit(
            request,
            "manual_agent_updated",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={"agent_id": agent_id, "fields": sorted(fields)},
        )
        guard.store_response(status=200, payload=view, resource_id=agent_id)
        return view
