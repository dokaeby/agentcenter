"""대화 도우미 에이전트 조회·준비 — GET/POST /api/v1/runtime/conversation-agents (SV07-U1).

화면이 쓸 개인·관리자 에이전트의 id를 알려 주고, operator가 한 번 눌러 조직에 준비한다.
생성은 `ensure_conversation_agents`(기존 설정은 덮어쓰지 않는 멱등 함수)에 맡긴다.
viewer에게는 개인 도우미 id만 내린다 — 관리자 도우미 id는 operator에게만 보인다.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request

from ....runtime.conversation.setup import ensure_conversation_agents
from ...deps import require_org
from ._common import _audit

OWN_NAME = "Conversation Assistant"
ADMIN_NAME = "Conversation Administrator"
DEFAULT_MODEL = "claude-haiku-5-5"  # 22번 D23


def _enabled(row: dict[str, Any]) -> bool:
    return row.get("enabled") not in (0, False)


def _pick(rows: list[dict[str, Any]], name: str) -> dict[str, str] | None:
    row = next((r for r in rows if r.get("name") == name and _enabled(r)), None)
    return {"id": str(row["id"]), "name": name} if row else None


def register(app: FastAPI, ctx: Any) -> None:
    @app.get("/api/v1/runtime/conversation-agents")
    def get_conversation_agents(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        rows = [dict(r) for r in store.list_agent_definitions(scope.org_id)]
        operator = scope.role == "operator"
        return {
            "own": _pick(rows, OWN_NAME),
            "admin": _pick(rows, ADMIN_NAME) if operator else None,
            "can_prepare": operator,
            # 머신 API 키에는 개인 사용자 신원이 없어 개인 도우미를 쓸 수 없다(D11).
            "personal_available": scope.kind == "session",
        }

    @app.post("/api/v1/runtime/conversation-agents/ensure")
    def ensure_agents(request: Request) -> Any:
        store = request.app.state.store
        settings = request.app.state.settings
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        model = str(getattr(settings, "llm_model", "") or "").strip() or DEFAULT_MODEL
        try:
            ids = ensure_conversation_agents(store, scope.org_id, model)
        except ValueError:
            # 같은 이름의 기존 설정이 달라 덮어쓰지 않았다 — 자세한 내용은 노출하지 않는다.
            return ctx.err(
                409, "agent_conflict", "existing conversation agent settings differ", request
            )
        _audit(request, ctx, "conversation_agents_ensured", scope, {"model": model})
        return {
            "own": {"id": ids["agent_own"], "name": OWN_NAME},
            "admin": {"id": ids["agent_admin"], "name": ADMIN_NAME},
        }
