"""runtime 라우터 단위 테스트 — spec 012 US1 API surface.

agentcenter.runtime 패키지는 병렬 개발 중이므로 service 계층을 fake
모듈로 sys.modules에 주입해 라우터의 HTTP 계약(인증·멱등·검증·페이지
네이션·감사)을 검증한다. store 의존 경로(runs/events)는 실제 Store로
검증한다.
"""

from __future__ import annotations

import json
import secrets
import sys
import types
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentcenter.api.app import create_app
from agentcenter.config import Settings
from agentcenter.security import SESSION_COOKIE, hash_token
from agentcenter.store.db import Store

AGENTS_URL = "/api/v1/runtime/agents"
TOOLS_URL = "/api/v1/runtime/tools"
SESSIONS_URL = "/api/v1/runtime/sessions"
RUNS_URL = "/api/v1/runtime/runs"
CORPUS_URL = "/api/v1/runtime/corpus/documents"


class FakeRuntimeService:
    """routers/runtime.py가 가정하는 service 계약의 인메모리 구현."""

    def __init__(self) -> None:
        self.agents: dict[str, dict[str, Any]] = {}
        self.tools: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.docs: dict[str, dict[str, Any]] = {}
        self.runs: dict[str, dict[str, Any]] = {}

    # ---- agents ----
    def create_agent_definition(self, store, *, organization_id, actor, **fields):
        aid = uuid.uuid4().hex
        row = {
            "id": aid,
            "organization_id": organization_id,
            "version": 1,
            "enabled": True,
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
            **fields,
        }
        self.agents[aid] = row
        return dict(row)

    def list_agent_definitions(
        self, store, organization_id, *, enabled=None, limit=50, cursor=None
    ):
        rows = [
            r
            for r in self.agents.values()
            if r["organization_id"] == organization_id
            and (enabled is None or bool(r.get("enabled")) == enabled)
        ]
        rows.sort(key=lambda r: (r.get("created_at") or "", r.get("id") or ""))
        return [dict(r) for r in rows[:limit]]

    def get_agent_definition(self, store, organization_id, agent_id):
        r = self.agents.get(agent_id)
        if r is None or r["organization_id"] != organization_id:
            return None
        return dict(r)

    def update_agent_definition(self, store, organization_id, agent_id, *, actor, **fields):
        r = self.agents.get(agent_id)
        if r is None or r["organization_id"] != organization_id:
            return None
        r.update(fields)
        r["version"] = int(r.get("version") or 1) + 1
        return dict(r)

    def delete_agent_definition(self, store, organization_id, agent_id, *, actor):
        r = self.agents.get(agent_id)
        if r is None or r["organization_id"] != organization_id:
            return None
        r["enabled"] = False
        return dict(r)

    # ---- tools ----
    def create_tool(self, store, *, organization_id, actor, **fields):
        tid = uuid.uuid4().hex
        row = {
            "id": tid,
            "organization_id": organization_id,
            "enabled": True,
            "created_at": "2026-01-01T00:00:00+00:00",
            **fields,
        }
        self.tools[tid] = row
        return dict(row)

    def list_tools(self, store, organization_id, *, enabled=None, limit=50, cursor=None):
        rows = [
            r
            for r in self.tools.values()
            if r["organization_id"] == organization_id
            and (enabled is None or bool(r.get("enabled")) == enabled)
        ]
        rows.sort(key=lambda r: (r.get("created_at") or "", r.get("id") or ""))
        return [dict(r) for r in rows[:limit]]

    def get_tool(self, store, organization_id, tool_id):
        r = self.tools.get(tool_id)
        if r is None or r["organization_id"] != organization_id:
            return None
        return dict(r)

    def update_tool(self, store, organization_id, tool_id, *, actor, **fields):
        r = self.tools.get(tool_id)
        if r is None or r["organization_id"] != organization_id:
            return None
        r.update(fields)
        return dict(r)

    # ---- sessions ----
    def create_session(self, store, *, organization_id, agent_id, title, actor):
        sid = uuid.uuid4().hex
        row = {
            "id": sid,
            "organization_id": organization_id,
            "agent_id": agent_id,
            "title": title,
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        self.sessions[sid] = row
        self.messages[sid] = []
        return dict(row)

    def list_sessions(self, store, organization_id, *, agent_id=None, limit=50, cursor=None):
        rows = [
            r
            for r in self.sessions.values()
            if r["organization_id"] == organization_id
            and (agent_id is None or r.get("agent_id") == agent_id)
        ]
        rows.sort(key=lambda r: (r.get("created_at") or "", r.get("id") or ""))
        return [dict(r) for r in rows[:limit]]

    def get_session(self, store, organization_id, session_id):
        r = self.sessions.get(session_id)
        if r is None or r["organization_id"] != organization_id:
            return None
        return dict(r)

    def list_session_messages(self, store, organization_id, session_id, *, limit=50, cursor=None):
        msgs = self.messages.get(session_id, [])
        return [dict(m) for m in msgs[:limit]]

    # ---- runs ----
    def start_run(self, store, settings, *, org_id, agent_id, task, session_id=None, actor):
        rid = uuid.uuid4().hex
        row = {
            "run_id": rid,
            "id": rid,
            "organization_id": org_id,
            "agent_id": agent_id,
            "session_id": session_id or "",
            "task": task,
            "status": "queued",
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        self.runs[rid] = row
        return dict(row)

    def get_run(self, store, organization_id, run_id):
        r = self.runs.get(run_id)
        if r is None or r.get("organization_id") != organization_id:
            return None
        return dict(r)

    def cancel_run(self, store, organization_id, run_id, *, actor):
        r = self.runs.get(run_id)
        if r is None or r.get("organization_id") != organization_id:
            return None
        if r.get("status") in ("completed", "failed", "cancelled"):
            raise RuntimeConflict("run is not cancellable")
        r["status"] = "cancelled"
        return dict(r)

    def resume_run(self, store, organization_id, run_id, *, actor):
        r = self.runs.get(run_id)
        if r is None or r.get("organization_id") != organization_id:
            return None
        if r.get("status") != "waiting_approval":
            raise RuntimeConflict("run is not waiting for approval")
        r["status"] = "queued"
        return dict(r)

    # ---- corpus ----
    def create_corpus_document(self, store, *, organization_id, actor, title, source_ref, content):
        did = uuid.uuid4().hex
        row = {
            "id": did,
            "organization_id": organization_id,
            "title": title,
            "source_ref": source_ref,
            "content_hash": "hash-" + did[:8],
            "chunk_count": 3,
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        self.docs[did] = row
        return dict(row)

    def list_corpus_documents(self, store, organization_id, *, limit=50, cursor=None):
        rows = [r for r in self.docs.values() if r["organization_id"] == organization_id]
        rows.sort(key=lambda r: (r.get("created_at") or "", r.get("id") or ""))
        return [dict(r) for r in rows[:limit]]

    def delete_corpus_document(self, store, organization_id, document_id, *, actor):
        r = self.docs.get(document_id)
        if r is None or r["organization_id"] != organization_id:
            return False
        del self.docs[document_id]
        return True


class RuntimeConflict(Exception):
    status = 409
    code = "conflict"


def _make_service_module() -> types.ModuleType:
    """FakeRuntimeService 인스턴스를 agentcenter.runtime.service 모듈로 감싼다."""
    svc = FakeRuntimeService()
    mod = types.ModuleType("agentcenter.runtime.service")
    for name in dir(svc):
        if name.startswith("_"):
            continue
        attr = getattr(svc, name)
        if callable(attr):
            setattr(mod, name, attr)
    pkg = types.ModuleType("agentcenter.runtime")
    pkg.service = mod  # type: ignore[attr-defined]
    mod.__package__ = "agentcenter.runtime"
    return pkg, mod, svc


@pytest.fixture()
def api_env(tmp_path, monkeypatch):
    """Store + create_app + fake runtime service 주입."""
    monkeypatch.setenv("AGENTCENTER_API_KEY", "test-machine-key")
    store = Store(tmp_path / "api.db")
    pkg, svc_mod, svc = _make_service_module()
    monkeypatch.setitem(sys.modules, "agentcenter.runtime", pkg)
    monkeypatch.setitem(sys.modules, "agentcenter.runtime.service", svc_mod)
    app = create_app(settings=Settings(mode="debug", db_path=tmp_path / "api.db"), store=store)
    yield store, app, svc
    store.close()


def _seed(store: Store):
    """org + operator/viewer 세션."""
    org = store.create_organization("RuntimeOrg")
    oid = str(org["id"])
    op_user = store.upsert_oidc_user(
        "https://idp.test", "rt-op", display_name="op", email="rt-op@example.com"
    )
    store.ensure_membership(oid, str(op_user["id"]), role="operator")
    op_token = "sess_" + secrets.token_urlsafe(24)
    store.create_session(op_user["id"], hash_token(op_token), org_id=oid)

    viewer = store.upsert_oidc_user(
        "https://idp.test", "rt-viewer", display_name="vw", email="rt-vw@example.com"
    )
    store.ensure_membership(oid, str(viewer["id"]), role="viewer")
    vw_token = "sess_" + secrets.token_urlsafe(24)
    store.create_session(viewer["id"], hash_token(vw_token), org_id=oid)
    return oid, op_token, vw_token


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"{SESSION_COOKIE}={token}"}


_IDEM_SEQ = 0


def _idem(key: str | None = None) -> dict[str, str]:
    global _IDEM_SEQ
    _IDEM_SEQ += 1
    return {"Idempotency-Key": key or f"auto-{_IDEM_SEQ}"}


def _agent_body(**over) -> dict:
    body = {
        "name": "support-agent",
        "description": "고객 지원",
        "system_prompt": "당신은 지원 에이전트다",
        "model": "gpt-4o-mini",
        "tools": ["search_docs"],
        "step_budget": 10,
        "memory_policy": "session",
    }
    body.update(over)
    return body


def _create_agent(c: TestClient, op: str, **over) -> dict:
    r = c.post(AGENTS_URL, json=_agent_body(**over), headers={**_cookie(op), **_idem()})
    assert r.status_code == 201, r.text
    return r.json()


# ---------------- agents ----------------


def test_agent_crud_happy_path(api_env) -> None:
    store, app, svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        created = _create_agent(c, op)
        aid = created["id"]
        assert created["version"] == 1
        assert created["name"] == "support-agent"

        # viewer GET 가능.
        r = c.get(AGENTS_URL, headers=_cookie(vw))
        assert r.status_code == 200
        assert [i["id"] for i in r.json()["items"]] == [aid]

        r = c.get(f"{AGENTS_URL}/{aid}", headers=_cookie(vw))
        assert r.status_code == 200
        assert r.json()["id"] == aid

        # PATCH — operator, version 증가.
        r = c.patch(
            f"{AGENTS_URL}/{aid}",
            json={"step_budget": 20},
            headers={**_cookie(op), **_idem("k-2")},
        )
        assert r.status_code == 200, r.text
        assert r.json()["version"] == 2
        assert r.json()["step_budget"] == 20

        # DELETE — soft delete.
        r = c.delete(f"{AGENTS_URL}/{aid}", headers={**_cookie(op), **_idem("k-3")})
        assert r.status_code == 200
        assert svc.agents[aid]["enabled"] is False

        # enabled=false 필터로는 안 보인다.
        r = c.get(AGENTS_URL, params={"enabled": "false"}, headers=_cookie(vw))
        assert [i["id"] for i in r.json()["items"]] == [aid]
        r = c.get(AGENTS_URL, params={"enabled": "true"}, headers=_cookie(vw))
        assert r.json()["items"] == []


def test_agent_write_requires_operator(api_env) -> None:
    store, app, _svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        created = _create_agent(c, op)
        aid = created["id"]
        # viewer의 POST/PATCH/DELETE → 403.
        assert (
            c.post(AGENTS_URL, json=_agent_body(), headers={**_cookie(vw), **_idem()}).status_code
            == 403
        )
        assert (
            c.patch(
                f"{AGENTS_URL}/{aid}", json={"name": "x"}, headers={**_cookie(vw), **_idem()}
            ).status_code
            == 403
        )
        assert (
            c.delete(f"{AGENTS_URL}/{aid}", headers={**_cookie(vw), **_idem()}).status_code == 403
        )
        # viewer GET 단건은 허용.
        assert c.get(f"{AGENTS_URL}/{aid}", headers=_cookie(vw)).status_code == 200
        # 미인증 → 401.
        assert c.get(AGENTS_URL).status_code == 401


def test_agent_mutation_requires_idempotency_key(api_env) -> None:
    store, app, _svc = api_env
    _oid, op, _vw = _seed(store)
    with TestClient(app) as c:
        r = c.post(AGENTS_URL, json=_agent_body(), headers=_cookie(op))
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "idempotency_key_required"


def test_agent_validation_and_not_found(api_env) -> None:
    store, app, _svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        # 필수 필드 누락 → 422.
        r = c.post(
            AGENTS_URL,
            json={"name": "x"},
            headers={**_cookie(op), **_idem("k-v1")},
        )
        assert r.status_code == 422
        # 존재하지 않는 id → 404 (다른 조직도 동일).
        assert c.get(f"{AGENTS_URL}/nope", headers=_cookie(vw)).status_code == 404
        assert (
            c.patch(
                f"{AGENTS_URL}/nope",
                json={"name": "y"},
                headers={**_cookie(op), **_idem("k-v2")},
            ).status_code
            == 404
        )
        assert (
            c.delete(f"{AGENTS_URL}/nope", headers={**_cookie(op), **_idem("k-v3")}).status_code
            == 404
        )


# ---------------- tools ----------------


def _tool_body(**over) -> dict:
    body = {
        "name": "search_docs",
        "description": "코퍼스 검색",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}},
        "executor": "builtin:rag_search",
        "permission_scope": "corpus:read",
        "requires_approval": False,
        "side_effect": "read",
    }
    body.update(over)
    return body


def test_tool_create_write_forces_approval(api_env) -> None:
    store, app, svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        r = c.post(
            TOOLS_URL,
            json=_tool_body(side_effect="write"),
            headers={**_cookie(op), **_idem()},
        )
        assert r.status_code == 201, r.text
        assert r.json()["requires_approval"] is True
        # PATCH로도 write 유지 시 approval 강제.
        tid = r.json()["id"]
        r2 = c.patch(
            f"{TOOLS_URL}/{tid}",
            json={"side_effect": "write", "requires_approval": False},
            headers={**_cookie(op), **_idem("k-t2")},
        )
        assert r2.status_code == 200
        assert r2.json()["requires_approval"] is True
        # 목록 viewer 조회.
        r3 = c.get(TOOLS_URL, headers=_cookie(vw))
        assert [i["id"] for i in r3.json()["items"]] == [tid]


# ---------------- sessions & runs ----------------


def test_session_create_and_messages(api_env) -> None:
    store, app, svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        agent = _create_agent(c, op)
        r = c.post(
            SESSIONS_URL,
            json={"agent_id": agent["id"], "title": "t1"},
            headers={**_cookie(op), **_idem()},
        )
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        # 존재하지 않는 agent → 404.
        r_bad = c.post(
            SESSIONS_URL,
            json={"agent_id": "nope"},
            headers={**_cookie(op), **_idem("k-s2")},
        )
        assert r_bad.status_code == 404
        # messages — 비어 있음.
        r = c.get(f"{SESSIONS_URL}/{sid}/messages", headers=_cookie(vw))
        assert r.status_code == 200
        assert r.json()["items"] == []
        # 존재하지 않는 session → 404.
        assert c.get(f"{SESSIONS_URL}/nope/messages", headers=_cookie(vw)).status_code == 404
        # 세션 목록.
        r = c.get(SESSIONS_URL, headers=_cookie(vw))
        assert [i["id"] for i in r.json()["items"]] == [sid]


def test_run_create_202_and_idempotency(api_env) -> None:
    store, app, svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        agent = _create_agent(c, op)
        body = {"agent_id": agent["id"], "task": "문서 검색해줘"}
        # Idempotency-Key 누락 → 422.
        r = c.post(RUNS_URL, json=body, headers=_cookie(op))
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "idempotency_key_required"
        # 정상 → 202.
        r = c.post(RUNS_URL, json=body, headers={**_cookie(op), **_idem("run-1")})
        assert r.status_code == 202, r.text
        data = r.json()
        assert data["status"] == "queued"
        assert data["run_id"]
        # 동일 키+본문 재시도 → 저장된 응답 재생(새 run 없음).
        r2 = c.post(RUNS_URL, json=body, headers={**_cookie(op), **_idem("run-1")})
        assert r2.status_code == 202
        assert r2.json()["run_id"] == data["run_id"]
        assert len(svc.runs) == 1
        # 동일 키+다른 본문 → 409.
        r3 = c.post(
            RUNS_URL,
            json={"agent_id": agent["id"], "task": "다른 작업"},
            headers={**_cookie(op), **_idem("run-1")},
        )
        assert r3.status_code == 409
        # viewer는 run 생성 불가.
        assert (
            c.post(RUNS_URL, json=body, headers={**_cookie(vw), **_idem("run-2")}).status_code
            == 403
        )
        # GET run — viewer 조회 가능.
        r = c.get(f"{RUNS_URL}/{data['run_id']}", headers=_cookie(vw))
        assert r.status_code == 200
        assert r.json()["status"] == "queued"
        # 미존재 run → 404.
        assert c.get(f"{RUNS_URL}/nope", headers=_cookie(vw)).status_code == 404


def test_run_cancel_and_resume(api_env) -> None:
    store, app, svc = api_env
    _oid, op, _vw = _seed(store)
    with TestClient(app) as c:
        agent = _create_agent(c, op)
        r = c.post(
            RUNS_URL,
            json={"agent_id": agent["id"], "task": "t"},
            headers={**_cookie(op), **_idem("run-c")},
        )
        rid = r.json()["run_id"]
        # resume — queued 상태라 409.
        r = c.post(f"{RUNS_URL}/{rid}/resume", json={}, headers={**_cookie(op), **_idem("rs-1")})
        assert r.status_code == 409
        # cancel → cancelled.
        r = c.post(f"{RUNS_URL}/{rid}/cancel", json={}, headers={**_cookie(op), **_idem("cx-1")})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "cancelled"
        # 취소된 run 재취소 → 409.
        r = c.post(f"{RUNS_URL}/{rid}/cancel", json={}, headers={**_cookie(op), **_idem("cx-2")})
        assert r.status_code == 409
        # 미존재 → 404.
        r_nope = c.post(
            f"{RUNS_URL}/nope/cancel",
            json={},
            headers={**_cookie(op), **_idem("cx-3")},
        )
        assert r_nope.status_code == 404


def test_run_events_pagination(api_env) -> None:
    """GET /runtime/runs/{id}/events — 실제 events 테이블 경로."""
    store, app, _svc = api_env
    oid, op, vw = _seed(store)
    # runs 행은 observability 경로로 직접 시드 — service.start_run이
    # 실제 구현되면 같은 행을 만든다.
    agent_row = store.create_agent(oid, client_name="rt", registration_mode="manual")
    sess = store.create_agent_session(
        oid, agent_id=str(agent_row["id"]), external_session_id="ext-1"
    )
    run = store.create_run(
        oid, session_id=str(sess["id"]), external_run_id="r1", status="running"
    )
    rid = str(run["id"])
    now = "2026-01-01T00:00:00+00:00"
    for i in range(3):
        store.insert_event(
            organization_id=oid,
            connector_id="",
            event_id=f"{rid}:{i}",
            resolved_run_id=rid,
            type="runtime.llm_call",
            occurred_at=now,
            received_at=now,
            payload=json.dumps({"step": i}),
        )
    with TestClient(app) as c:
        r = c.get(f"{RUNS_URL}/{rid}/events", headers=_cookie(vw))
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["items"]) == 3
        assert body["items"][0]["type"] == "runtime.llm_call"
        # limit=2 → next_cursor로 다음 페이지.
        r2 = c.get(f"{RUNS_URL}/{rid}/events", params={"limit": 2}, headers=_cookie(vw))
        assert len(r2.json()["items"]) == 2
        nc = r2.json()["next_cursor"]
        assert nc
        r3 = c.get(
            f"{RUNS_URL}/{rid}/events",
            params={"limit": 2, "cursor": nc},
            headers=_cookie(vw),
        )
        assert len(r3.json()["items"]) == 1
        # 다른 조직 run → 404.
        other = store.create_organization("Other")
        ooid = str(other["id"])
        oagent = store.create_agent(ooid, client_name="x", registration_mode="manual")
        osess = store.create_agent_session(
            ooid, agent_id=str(oagent["id"]), external_session_id="e"
        )
        orun = store.create_run(ooid, session_id=str(osess["id"]), external_run_id="or")
        assert c.get(f"{RUNS_URL}/{orun['id']}/events", headers=_cookie(vw)).status_code == 404


def test_list_pagination_params(api_env) -> None:
    store, app, svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        for i in range(3):
            _create_agent(c, op, name=f"agent-{i}")
        r = c.get(AGENTS_URL, params={"limit": 2}, headers=_cookie(vw))
        assert r.status_code == 200
        body = r.json()
        assert len(body["items"]) == 2
        assert body["next_cursor"]
        # 잘못된 limit → 422.
        assert c.get(AGENTS_URL, params={"limit": "abc"}, headers=_cookie(vw)).status_code == 422
        assert c.get(AGENTS_URL, params={"limit": "0"}, headers=_cookie(vw)).status_code == 422
        # 잘못된 cursor → 422.
        assert (
            c.get(AGENTS_URL, params={"cursor": "!!!"}, headers=_cookie(vw)).status_code == 422
        )


# ---------------- corpus ----------------


def test_corpus_document_crud(api_env) -> None:
    store, app, svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        r = c.post(
            CORPUS_URL,
            json={"title": "doc1", "source_ref": "s3://a", "content": "본문 " * 100},
            headers={**_cookie(op), **_idem("corpus-1")},
        )
        assert r.status_code == 201, r.text
        did = r.json()["id"]
        assert r.json()["chunk_count"] == 3
        r = c.get(CORPUS_URL, headers=_cookie(vw))
        assert [i["id"] for i in r.json()["items"]] == [did]
        # viewer DELETE → 403.
        r_deny = c.delete(
            f"{CORPUS_URL}/{did}",
            headers={**_cookie(vw), **_idem("corpus-d")},
        )
        assert r_deny.status_code == 403
        r = c.delete(f"{CORPUS_URL}/{did}", headers={**_cookie(op), **_idem("corpus-d")})
        assert r.status_code == 200
        assert c.get(CORPUS_URL, headers=_cookie(vw)).json()["items"] == []
        # 재삭제 → 404.
        r_again = c.delete(
            f"{CORPUS_URL}/{did}",
            headers={**_cookie(op), **_idem("corpus-d2")},
        )
        assert r_again.status_code == 404


def _seed_eval_run(store: Store, oid: str) -> str:
    """evaluate가 읽을 agent/session/run + final_answer 이벤트를 시드한다."""
    agent_row = store.create_agent(oid, client_name="rt", registration_mode="manual")
    sess = store.create_agent_session(
        oid, agent_id=str(agent_row["id"]), external_session_id="ext-eval"
    )
    run = store.create_run(
        oid, session_id=str(sess["id"]), external_run_id="r-eval", status="running"
    )
    rid = str(run["id"])
    now = "2026-01-01T00:00:00+00:00"
    store.insert_event(
        organization_id=oid,
        connector_id="",
        event_id=f"{rid}:answer",
        resolved_run_id=rid,
        type="runtime.final_answer",
        occurred_at=now,
        received_at=now,
        payload=json.dumps({"answer": "서울의 인구는 약 940만 명이다"}),
    )
    return rid


def test_evaluate_run_returns_judge_score(api_env, monkeypatch) -> None:
    """POST /runtime/runs/{id}/evaluate — judge 점수·배너를 정상 반환한다."""
    store, app, _svc = api_env
    oid, op, _vw = _seed(store)
    rid = _seed_eval_run(store, oid)

    def fast_judge(provider, *, context: str, claims: list[str]) -> dict:
        return {
            "score": 0.87,
            "verdict": {
                "supported_lines": ["서울의 인구는 약 940만 명이다"],
                "unsupported_lines": [],
                "reason": "컨텍스트에서 직접 확인됨",
            },
        }

    monkeypatch.setattr("agentcenter.api.routers.runtime.faithfulness_score", fast_judge)
    with TestClient(app) as c:
        # lifespan이 주입한 settings에 judge 모델만 지정한다(미지정 시 503).
        c.app.state.settings.llm_judge_model = "test-judge"
        r = c.post(
            f"{RUNS_URL}/{rid}/evaluate",
            headers={**_cookie(op), **_idem()},
            json={},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["run_id"] == rid
    assert body["score"] == 0.87
    assert body["supported_lines"] == ["서울의 인구는 약 940만 명이다"]
    assert body["unsupported_lines"] == []
    assert body["reason"] == "컨텍스트에서 직접 확인됨"


async def test_evaluate_run_judge_does_not_block_event_loop(
    api_env, tmp_path, monkeypatch
) -> None:
    """B1-F1 재현 — 동기 judge가 이벤트 루프를 막아 전체 테넌트를 멈추는지.

    judge를 0.5s sleep 스텁으로 교체하고 evaluate 요청 도중 하트비트 tick을 센다.
    루프가 막히면 tick이 거의 0에 가깝고(수정 전), to_thread가 워커 스레드로
    judge를 넘기면 tick이 크게 증가한다(수정 후).
    """
    import asyncio
    import time

    import httpx

    store, app, _svc = api_env
    oid, op, _vw = _seed(store)
    rid = _seed_eval_run(store, oid)

    # AsyncClient 경로는 lifespan을 타지 않으므로 app.state를 직접 구성한다.
    app.state.store = store
    app.state.settings = Settings(
        mode="debug",
        db_path=tmp_path / "eval-liveness.db",
        llm_judge_model="test-judge",
    )

    def slow_judge(provider, *, context: str, claims: list[str]) -> dict:
        time.sleep(0.5)
        return {
            "score": 0.5,
            "verdict": {"supported_lines": [], "unsupported_lines": [], "reason": ""},
        }

    monkeypatch.setattr("agentcenter.api.routers.runtime.faithfulness_score", slow_judge)

    ticks = 0
    stop = asyncio.Event()

    async def heartbeat() -> None:
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as ac:
        hb = asyncio.create_task(heartbeat())
        await asyncio.sleep(0.05)  # 하트비트 워밍업
        t0 = ticks
        r = await ac.post(
            f"{RUNS_URL}/{rid}/evaluate",
            headers={**_cookie(op), **_idem()},
            json={},
        )
        delta = ticks - t0
        stop.set()
        await hb

    assert r.status_code == 200, r.text
    assert delta >= 12, f"judge 동안 이벤트 루프 차단: tick {delta}회"
