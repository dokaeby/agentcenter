"""skill_actions 라우터 — SkillRadar GitHub repo의 머신 측 스킬 액션.

commands(operations 프로토콜)는 operation_target UNIQUE·fencing·
write_grant가 필요한 무거운 채널이라 스킬 install/delete/scan 같은
단순 머신 명령에 맞지 않는다 — 이 라우터는 전용 경량 큐(skill_actions
테이블)를 쓴다. 커넥터는 자기 Bearer credential으로 pending을 폴링하고
claim→result로 보고한다(실행·파일시스템 접근은 전부 머신 측 책임).

사용자 경로(require_org):
- GET  /api/v1/radar/skill-targets — 액션을 받을 수 있는 머신 목록
  (유효 커넥터가 바인딩된 머신). viewer+.
- POST /api/v1/radar/repos/{full_name}/skill-actions — 액션 큐잉.
  operator+ + Idempotency-Key. body: {action: install|delete|scan,
  machine_id, skills_dir?}. 같은 (connector,repo,action) 활성 행이
  있으면 409 — 이중 큐잉 방지.
- GET  /api/v1/radar/skill-actions — 조직 액션 목록(repo/machine/status
  필터). viewer+.
- GET  /api/v1/radar/skill-actions/{action_id} — 단건 상세(result_json
  포함 — scan findings가 여기 실린다). viewer+.
- POST /api/v1/radar/skill-actions/{action_id}/cancel — queued만 취소.
  operator+ + Idempotency-Key.

커넥터 경로(connector Bearer credential 전용 — 조직 멤버는 403):
- GET  /api/v1/connectors/self/skill-actions — queued 액션 폴링.
- POST /api/v1/connectors/self/skill-actions/{action_id}/claim —
  queued→running CAS. fencing 없이 상태 CAS만으로 직렬화한다(동시
  실행은 UNIQUE가 아니라 claim UPDATE의 status 조건이 막는다).
- POST /api/v1/connectors/self/skill-actions/{action_id}/result —
  {status: succeeded|failed, result, error} 보고. running→종료 CAS라
  재보고는 현재 상태를 그대로 반환한다(멱등). Idempotency-Key는 쓰지
  않는다 — 재전송이 같은 종결 상태로 수렴하기 때문(commands results와
  달리 비밀 응답을 캐시할 필요가 없다).
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..deps import principal_id, require_org
from ..idempotency import IdempotencyGuard
from ..pagination import parse_limit as _parse_limit

_ACTIONS = frozenset({"install", "delete", "scan"})
_STATUSES = frozenset({"queued", "running", "succeeded", "failed", "cancelled"})
# GitHub owner/repo 경로 — 세그먼트는 [A-Za-z0-9._-], '.' 단독·'..'·빈
# 세그먼트·선행 슬래시는 거부한다(머신 측에서도 동일 규칙으로 재검증).
_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_REPO_MAX_LEN = 200
_SKILLS_DIR_MAX = 500


def _valid_repo_name(name: str) -> bool:
    if not name or len(name) > _REPO_MAX_LEN or name.startswith("/") or name.endswith("/"):
        return False
    if "//" in name:
        return False
    segments = name.split("/")
    if len(segments) > 3:  # owner/repo(+선택적 깊이 여유는 두지 않는다)
        return False
    for seg in segments:
        if seg in (".", "..") or not _REPO_SEGMENT_RE.match(seg):
            return False
    return True


def _valid_skills_dir(value: Any) -> tuple[str | None, str | None]:
    """skills_dir 검증 — 선택 필드. ''는 머신 기본값 사용. '..' 세그먼트와
    제어문자를 거부하고 길이를 제한한다(실제 경로 안전은 머신 측 가드가
    담당 — 서버는 신뢰 경계 밖 경로를 받아도 파일시스템을 만지지 않는다).
    반환: (정규화 값, 오류 코드). 값이 None/빈 문자열이면 ('', None)."""
    if value is None:
        return "", None
    if not isinstance(value, str):
        return None, "not-a-string"
    v = value.strip()
    if not v:
        return "", None
    if len(v) > _SKILLS_DIR_MAX or "\x00" in v or ".." in v.split("/"):
        return None, "invalid"
    return v, None


def _action_json(row: dict[str, Any], *, detail: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row.get("id"),
        "repo_full_name": row.get("repo_full_name"),
        "action": row.get("action"),
        "machine_id": row.get("machine_id"),
        "connector_id": row.get("connector_id"),
        "skills_dir": row.get("skills_dir") or "",
        "status": row.get("status"),
        "error": row.get("error") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "claimed_at": row.get("claimed_at"),
        "finished_at": row.get("finished_at"),
    }
    if detail:
        try:
            out["result"] = json.loads(row.get("result_json") or "{}")
        except json.JSONDecodeError:
            out["result"] = {}
    return out


def _connector_caller(
    request: Request, ctx: Any, store: Any
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """커넥터 credential 전용 해석 — 조직 멤버 세션은 인정하지 않는다.
    커넥터 전용 큐이므로 viewer/operator도 pending을 읽을 수 없다."""
    conn = ctx._connector_credential(request)
    if conn is None:
        return None, ctx.err(401, "unauthorized", "connector credential required", request)
    if conn.get("revoked_at"):
        return None, ctx.err(401, "unauthorized", "connector credential revoked", request)
    if not str(conn.get("organization_id") or "") or not str(conn.get("id") or ""):
        return None, ctx.err(403, "forbidden", "no organization context", request)
    return conn, None


def register(app: FastAPI, ctx: Any) -> None:
    # ---- 사용자 경로 ----------------------------------------------------

    @app.get("/api/v1/radar/skill-targets")
    def skill_targets(request: Request) -> Any:
        """스킬 액션 수신 가능 머신 — 유효 커넥터가 바인딩된 머신 목록."""
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        items: list[dict[str, Any]] = []
        for conn in store.list_active_connectors(scope.org_id):
            machine = store.get_machine(str(conn.get("machine_id") or ""))
            if machine is None or str(machine.get("organization_id") or "") != scope.org_id:
                continue
            items.append(
                {
                    "machine_id": str(conn.get("machine_id") or ""),
                    "connector_id": str(conn.get("id") or ""),
                    "name": str(machine.get("name") or ""),
                    "os": str(machine.get("os") or ""),
                    "last_seen_at": conn.get("last_seen_at"),
                }
            )
        return {"items": items}

    @app.post("/api/v1/radar/repos/{full_name:path}/skill-actions", status_code=201)
    async def create_skill_action(request: Request, full_name: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        if not _valid_repo_name(full_name):
            return ctx.err(422, "validation_failed", "invalid repo name", request)
        # radar에 수집된 저장소만 액션 대상 — UI가 radar 카드에서만 호출한다.
        if store.radar_repo_latest(full_name) is None:
            return ctx.err(404, "not_found", "repo not found in radar", request)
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
        action = str(payload.get("action") or "").strip()
        if action not in _ACTIONS:
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                f"action must be one of {sorted(_ACTIONS)}",
                request,
                details={"field": "action"},
            )
        machine_id = str(payload.get("machine_id") or "").strip()
        if not machine_id or len(machine_id) > 128:
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "machine_id is required",
                request,
                details={"field": "machine_id"},
            )
        machine = store.get_machine(machine_id)
        if machine is None or str(machine.get("organization_id") or "") != scope.org_id:
            guard.release()
            return ctx.err(404, "not_found", "machine not found", request)
        # 머신의 유효 커넥터 — 재등록 이력이 있으면 최신 비철회 행.
        connector_id = ""
        for conn in store.list_connectors_for_machine(scope.org_id, machine_id):
            if not conn.get("revoked_at"):
                connector_id = str(conn.get("id") or "")
                break
        if not connector_id:
            guard.release()
            return ctx.err(
                409,
                "no_connector",
                "machine has no active connector to run skill actions",
                request,
            )
        skills_dir, dir_err = _valid_skills_dir(payload.get("skills_dir"))
        if dir_err == "not-a-string":
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "skills_dir must be a string",
                request,
                details={"field": "skills_dir"},
            )
        if dir_err == "invalid":
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "skills_dir is invalid",
                request,
                details={"field": "skills_dir"},
            )
        assert skills_dir is not None
        dup = store.find_active_skill_action(connector_id, full_name, action)
        if dup is not None:
            guard.release()
            return ctx.err(
                409,
                "conflict",
                "an identical skill action is already queued or running",
                request,
                details={"action_id": dup.get("id"), "status": dup.get("status")},
            )
        row = store.create_skill_action(
            scope.org_id,
            connector_id=connector_id,
            machine_id=machine_id,
            repo_full_name=full_name,
            action=action,
            skills_dir=skills_dir,
            created_by=principal_id(scope),
        )
        ctx._audit(
            request,
            "skill_action_created",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={
                "action_id": row.get("id"),
                "repo_full_name": full_name,
                "action": action,
                "machine_id": machine_id,
                "connector_id": connector_id,
            },
        )
        resp = _action_json(row)
        guard.store_response(status=201, payload=resp, resource_id=str(row["id"]))
        return JSONResponse(status_code=201, content=resp)

    @app.get("/api/v1/radar/skill-actions")
    def list_skill_actions(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, err = _parse_limit(request, ctx)
        if err is not None:
            return err
        repo = (request.query_params.get("repo_full_name") or "").strip()[:_REPO_MAX_LEN]
        machine_id = (request.query_params.get("machine_id") or "").strip()[:128]
        status = (request.query_params.get("status") or "").strip()
        if status and status not in _STATUSES:
            return ctx.err(
                422,
                "validation_failed",
                f"status must be one of {sorted(_STATUSES)}",
                request,
                details={"field": "status"},
            )
        rows = store.list_skill_actions(
            scope.org_id,
            repo_full_name=repo,
            machine_id=machine_id,
            status=status,
            limit=limit,
        )
        return {"items": [_action_json(r) for r in rows]}

    @app.get("/api/v1/radar/skill-actions/{action_id}")
    def get_skill_action(request: Request, action_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        row = store.get_skill_action(action_id)
        if row is None or str(row.get("organization_id") or "") != scope.org_id:
            return ctx.err(404, "not_found", "skill action not found", request)
        return _action_json(row, detail=True)

    @app.post("/api/v1/radar/skill-actions/{action_id}/cancel")
    async def cancel_skill_action(request: Request, action_id: str) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        row = store.get_skill_action(action_id)
        if row is None or str(row.get("organization_id") or "") != scope.org_id:
            return ctx.err(404, "not_found", "skill action not found", request)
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
        fresh = store.cancel_skill_action(action_id, organization_id=scope.org_id)
        if fresh is None:
            guard.release()
            cur = store.get_skill_action(action_id) or {}
            return ctx.err(
                409,
                "conflict",
                "skill action is not queued",
                request,
                details={"status": cur.get("status")},
            )
        ctx._audit(
            request,
            "skill_action_cancelled",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={"action_id": action_id, "repo_full_name": row.get("repo_full_name")},
        )
        resp = _action_json(fresh)
        guard.store_response(status=200, payload=resp, resource_id=action_id)
        return resp

    # ---- 커넥터 경로 ------------------------------------------------------

    @app.get("/api/v1/connectors/self/skill-actions")
    def connector_pending_skill_actions(request: Request) -> Any:
        store = request.app.state.store
        conn, denied = _connector_caller(request, ctx, store)
        if denied is not None:
            return denied
        assert conn is not None
        # 실행 머신이 죽어 running에 갇힌 액션 회수 — 폴링 시점에
        # claimed_at 임계(30분) 초과 행을 queued로 되돌린다.
        store.requeue_stale_skill_actions(str(conn["id"]), older_than_seconds=1800)
        rows = store.list_pending_skill_actions(str(conn["id"]))
        return {"items": [_action_json(r) for r in rows]}

    @app.post("/api/v1/connectors/self/skill-actions/{action_id}/claim")
    def connector_claim_skill_action(request: Request, action_id: str) -> Any:
        store = request.app.state.store
        conn, denied = _connector_caller(request, ctx, store)
        if denied is not None:
            return denied
        assert conn is not None
        org_id = str(conn["organization_id"])
        connector_id = str(conn["id"])
        claimed = store.claim_skill_action(
            action_id, organization_id=org_id, connector_id=connector_id
        )
        if claimed is None:
            row = store.get_skill_action(action_id)
            if row is None or str(row.get("organization_id") or "") != org_id:
                return ctx.err(404, "not_found", "skill action not found", request)
            if str(row.get("connector_id") or "") != connector_id:
                return ctx.err(404, "not_found", "skill action not found", request)
            return ctx.err(
                409,
                "conflict",
                "skill action is not queued",
                request,
                details={"status": row.get("status")},
            )
        ctx._audit(
            request,
            "skill_action_claimed",
            organization_id=org_id,
            actor_type="connector",
            actor_id=connector_id,
            details={
                "action_id": action_id,
                "repo_full_name": claimed.get("repo_full_name"),
                "action": claimed.get("action"),
            },
        )
        return _action_json(claimed)

    @app.post("/api/v1/connectors/self/skill-actions/{action_id}/result")
    async def connector_skill_action_result(request: Request, action_id: str) -> Any:
        store = request.app.state.store
        conn, denied = _connector_caller(request, ctx, store)
        if denied is not None:
            return denied
        assert conn is not None
        org_id = str(conn["organization_id"])
        connector_id = str(conn["id"])
        try:
            payload = json.loads((await request.body()).decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)
        if not isinstance(payload, dict):
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)
        status = str(payload.get("status") or "").strip()
        if status not in ("succeeded", "failed"):
            return ctx.err(
                422,
                "validation_failed",
                "status must be succeeded or failed",
                request,
                details={"field": "status"},
            )
        result = payload.get("result")
        if result is not None and not isinstance(result, dict):
            return ctx.err(
                422,
                "validation_failed",
                "result must be an object",
                request,
                details={"field": "result"},
            )
        error = str(payload.get("error") or "")[:2000]
        row = store.get_skill_action(action_id)
        if row is None or str(row.get("organization_id") or "") != org_id:
            return ctx.err(404, "not_found", "skill action not found", request)
        if str(row.get("connector_id") or "") != connector_id:
            return ctx.err(404, "not_found", "skill action not found", request)
        fresh = store.finish_skill_action(
            action_id,
            organization_id=org_id,
            connector_id=connector_id,
            status=status,
            result=result if isinstance(result, dict) else {},
            error=error,
        )
        if fresh is None:
            # 이미 종료됐거나 claim되지 않은 상태 — 현재 상태를 그대로
            # 반환해 재전송을 멱등으로 수렴시킨다.
            cur = store.get_skill_action(action_id) or {}
            if cur.get("status") in ("succeeded", "failed", "cancelled"):
                return _action_json(cur, detail=True)
            return ctx.err(
                409,
                "conflict",
                "skill action has not been claimed",
                request,
                details={"status": cur.get("status")},
            )
        ctx._audit(
            request,
            "skill_action_finished",
            organization_id=org_id,
            actor_type="connector",
            actor_id=connector_id,
            details={
                "action_id": action_id,
                "repo_full_name": fresh.get("repo_full_name"),
                "action": fresh.get("action"),
                "status": status,
            },
        )
        return _action_json(fresh, detail=True)
