"""GET /api/v1/runs, GET /api/v1/runs/{run_id} — 실행 이력 (viewer+).

목록은 session/project/machine/status/model/시간 필터,
(last_observed_at,id) DESC 커서 페이지. 단건은 run + session + agent +
usage + 이벤트 이력. 다른 조직 리소스는 404(존재 비공개).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request

from ....services.run_projection import RUN_STATUSES
from ...deps import principal_id, require_org
from ...pagination import (
    LIMIT_MAX as _LIMIT_MAX,
)
from ...pagination import (
    cursor_decode,
    next_cursor,
)
from ...pagination import (
    parse_limit as _parse_limit,
)
from ...pagination import (
    query_param as _q,
)
from ._common import _event_view, _run_view

# 정체 작업 큐(?stale=1) 판정 — "단순 경과 시간"이 아니라 마지막 활동 시각
# (runs.last_observed_at, 상태 무관 모든 투영 이벤트마다 갱신) 기준 무활동
# 시간만 본다. runs/agent_sessions에는 예상 소요 시간 필드가 없고, ops
# approvals는 run이 아닌 operation 도메인이라 run↔승인 조인이 불가하다 —
# 대신 waiting_input/waiting_approval 상태 자체가 "명시적 대기"라 정상
# 대기로 보고 정체 대상에서 제외한다(승인 대기 run은 status가 곧 승인
# 링크다). terminal(completed/failed/cancelled)도 당연히 제외.
STALE_RUN_INACTIVE_MINUTES = 30
STALE_RUN_STATUSES = ("unknown", "idle", "queued", "running")


def register(app: FastAPI, ctx: Any) -> None:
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
                422,
                "validation_failed",
                f"status must be one of {list(RUN_STATUSES)}",
                request,
            )
        model = _q(request, "model")
        observed_from = _q(request, "from", 64)
        observed_to = _q(request, "to", 64)
        stale = _q(request, "stale", 8)
        stale_statuses: tuple[str, ...] = ()
        stale_before = ""
        exclude_session_ended = False
        if stale in ("1", "true"):
            stale_statuses = STALE_RUN_STATUSES
            stale_before = (
                datetime.now(UTC) - timedelta(minutes=STALE_RUN_INACTIVE_MINUTES)
            ).isoformat()
            # session_ended는 run.status를 바꾸지 않으므로 별도 제외 필요.
            exclude_session_ended = True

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
            statuses=stale_statuses,
            observed_before=stale_before,
            exclude_session_ended=exclude_session_ended,
            limit=limit + 1,
            cursor=cursor,
        )
        nc = next_cursor(
            rows,
            limit,
            key=lambda r: (str(r.get("last_observed_at") or ""), str(r.get("id") or "")),
        )
        # 수집 메타 — 커서·limit과 무관한 필터 전체 규모. 클라이언트가
        # "표시 N건 / 전체 M건"과 마지막 관측 시각을 함께 보여 신뢰도를
        # 표현할 수 있게 한다(실행 분석·세션 상세 공용).
        stats = store.run_stats(
            scope.org_id,
            session_id=internal_session_id,
            project_id=project_id,
            machine_id=machine_id,
            status=status,
            model=model,
            observed_from=observed_from,
            observed_to=observed_to,
            statuses=stale_statuses,
            observed_before=stale_before,
            exclude_session_ended=exclude_session_ended,
        )
        return {
            "items": [_run_view(r) for r in rows[:limit]],
            "next_cursor": nc,
            "meta": {
                "total": stats["total"],
                "shown": min(len(rows), limit),
                "limit": limit,
                "last_observed_at": stats["last_observed_at"],
            },
        }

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
            " s.ended_at AS session_ended_at,"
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
