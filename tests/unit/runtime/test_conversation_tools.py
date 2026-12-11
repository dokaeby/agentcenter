"""SV04: 대화 조회는 실행 시점의 역할·소유자·조직으로 제한한다."""

import json
import sqlite3
from datetime import timedelta

import pytest

from agentcenter.runtime.conversation.queries import read_conversation
from agentcenter.runtime.conversation.setup import ensure_conversation_agents
from agentcenter.runtime.tools import ToolRegistry
from agentcenter.store.db import Store as DatabaseStore
from agentcenter.store.util import _iso, _now


class Store:
    def __init__(self):
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(
            "CREATE TABLE connectors(id TEXT,organization_id TEXT,machine_id TEXT);"
            "CREATE TABLE machines(id TEXT,organization_id TEXT,owner_user_id TEXT);"
            "CREATE TABLE conversation_turns(id TEXT,organization_id TEXT,agent_session_id TEXT,"
            "connector_id TEXT,turn_no INTEGER,user_text TEXT,commentary_text TEXT,"
            "final_answer_text TEXT,status TEXT,expires_at TEXT);"
        )
        self.users = {"a", "b"}
        self.roles = {"a": "viewer", "b": "operator"}
        self.audit_rows = []

    def get_membership(self, org, user):
        if org == "org" and user in self.roles:
            return {"role": self.roles[user], "status": "active"}
        return None

    def get_user_by_id(self, user):
        return {"id": user} if user in self.users else None

    def audit(self, org, actor_type, actor_id, action, details, **kwargs):
        self.audit_rows.append((org, actor_type, actor_id, action, details))
        return "audit-id"


def populated_store(owner="a"):
    store = Store()
    expiry = _iso(_now() + timedelta(days=1))
    store._conn.execute("INSERT INTO machines VALUES(?,?,?)", ("machine", "org", owner))
    store._conn.execute("INSERT INTO connectors VALUES(?,?,?)", ("connector", "org", "machine"))
    store._conn.execute(
        "INSERT INTO conversation_turns VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("turn", "org", "session", "connector", 1, "private", "", "answer", "complete", expiry),
    )
    return store


def test_owner_only_and_minimal_audit():
    store = populated_store()
    result = read_conversation(store, "org", "user:a", "session", admin=False)
    assert result["turns"][0]["user_text"] == "private"
    assert read_conversation(store, "org", "user:b", "session", admin=False)["turns"] == []
    assert len(store.audit_rows) == 2
    assert store.audit_rows[0][-1] == {"session_id": "session"}


def test_operator_can_read_but_viewer_cannot_use_admin_tool():
    store = populated_store()
    assert read_conversation(store, "org", "user:b", "session", admin=True)["turns"]
    with pytest.raises(PermissionError):
        read_conversation(store, "org", "user:a", "session", admin=True)


def test_search_answer_requires_source_read_and_literal_citation(monkeypatch):
    from agentcenter.runtime.conversation import search

    store = populated_store()
    store._conn.execute(
        "INSERT INTO conversation_turns SELECT 'unrelated',organization_id,agent_session_id,"
        "connector_id,2,'unrelated private content','',final_answer_text,status,expires_at "
        "FROM conversation_turns LIMIT 1"
    )
    store.list_runtime_tools = lambda **kwargs: []
    registry = ToolRegistry(store, organization_id="org", agent_def={"tools": []})
    monkeypatch.setattr(search, "search_conversations", lambda *args, **kwargs: {
        "results": [{"session_id": "session", "turn_id": "turn", "score": 0.5}],
        "has_more": False,
    })
    registry._dispatch("builtin:conversation_search_own", {"query": "q"}, {}, {"actor": "user:a"})
    answer = '답변입니다. 근거: 세션 session · 턴 1 · "answer"'
    assert registry.ground_conversation_answer(answer) != answer
    selected = registry._dispatch("builtin:conversation_read_own", {"session_id": "session"}, {},
                                 {"actor": "user:a"})
    assert [t["id"] for t in selected["turns"]] == ["turn"]
    assert registry.ground_conversation_answer(answer) == answer
    invented = '답변입니다. 근거: 세션 session · 턴 1 · "invented quote"'
    assert registry.ground_conversation_answer(invented) != invented
    wrong_turn = answer.replace("턴 1", "턴 11")
    assert registry.ground_conversation_answer(wrong_turn) != wrong_turn
    extra = answer + '\n근거: 세션 session · 턴 1 · "invented second quotation"'
    assert "원문 근거를 확인하지 못해" in registry.ground_conversation_answer(extra)


def test_citation_restores_only_original_markdown_backticks():
    store = populated_store()
    store.list_runtime_tools = lambda **kwargs: []
    registry = ToolRegistry(store, organization_id="org", agent_def={"tools": []})
    registry._conversation_sources = [{"session_id": "session", "turn_no": 1,
                                       "final_answer_text": "`src/db.py`에서 번호가 충돌했습니다."}]
    answer = '근거: 세션 session · 턴 1 · "src/db.py에서 번호가 충돌했습니다."'
    fixed = registry.ground_conversation_answer(answer)
    assert '"`src/db.py`에서 번호가 충돌했습니다."' in fixed
    invented = answer.replace("충돌했습니다", "해결했습니다")
    assert "원문 근거를 확인하지 못해" in registry.ground_conversation_answer(invented)


def test_source_citations_ignore_layout_but_not_identity_or_words():
    store = populated_store()
    store.list_runtime_tools = lambda **kwargs: []
    registry = ToolRegistry(store, organization_id="org", agent_def={"tools": []})
    registry._conversation_sources = [{"session_id": "session", "turn_no": 1,
                                       "final_answer_text": "정확한 원문 문장입니다."}]
    for answer in [
        '근거: **세션** `session` · **턴** `1` · "정확한 원문 문장입니다."',
        '근거: 세션 session · 턴 1\n"정확한 원문 문장입니다."',
    ]:
        assert registry.ground_conversation_answer(answer) == answer
        assert registry.grounding_diagnostics()["reason"] == "ok"
    structured = {"answer": "확인했습니다.", "citations": [
        {"session_id": "session", "turn_no": 1, "quote": "정확한 원문 문장입니다."}
    ]}
    rendered = registry.ground_conversation_answer(json.dumps(structured))
    assert '근거: 세션 session · 턴 1' in rendered
    structured["citations"][0]["quote"] = "만들어낸 원문 문장입니다."
    registry.ground_conversation_answer(json.dumps(structured))
    diagnostic = registry.grounding_diagnostics()
    assert diagnostic["reason"] == "quote_mismatch"
    assert "만들어낸" not in str(diagnostic)


def test_prior_search_candidates_remain_readable_with_owner_check(monkeypatch):
    from agentcenter.runtime.conversation import search

    store = populated_store()
    store.list_runtime_tools = lambda **kwargs: []
    registry = ToolRegistry(store, organization_id="org", agent_def={"tools": []})
    replies = iter([
        {"results": [], "candidate_pool": [
            {"session_id": "session", "turn_id": "turn", "score": 0.45}]},
        {"results": [{"session_id": "other-session", "turn_id": "other", "score": 0.5}]},
    ])
    monkeypatch.setattr(search, "search_conversations", lambda *a, **kw: next(replies))
    for _ in range(2):
        registry._dispatch("builtin:conversation_search_own", {"query": "q"}, {},
                           {"actor": "user:a"})
    assert len(registry.unread_conversation_candidates()) == 2
    args = {"session_id": "session", "turn_ids": ["turn"]}
    out = registry._dispatch("builtin:conversation_read_own", args, {}, {"actor": "user:a"})
    assert [t["id"] for t in out["turns"]] == ["turn"]
    hidden = registry._dispatch("builtin:conversation_read_own", args, {}, {"actor": "user:b"})
    assert hidden["turns"] == []


def test_model_pool_keeps_twenty_identities_in_valid_bounded_json():
    store = populated_store()
    store.list_runtime_tools = lambda **kwargs: []
    registry = ToolRegistry(store, organization_id="org", agent_def={"tools": []})
    rows = [{"turn_id": f"t{i}", "session_id": "s" * 32, "turn_no": i, "score": .5,
             "snippet_user": "질문" * 200, "snippet_answer": "원문" * 200} for i in range(20)]
    text = registry.model_message_content(json.dumps({"results": rows[:3],
                                                     "candidate_pool": rows}))
    assert len(text) < 8000
    assert len(json.loads(text)["candidates"]) == 20


def test_selected_turns_do_not_bypass_session_owner_boundary():
    store = populated_store()
    assert read_conversation(store, "org", "user:a", "session", admin=False,
                             turn_ids=["turn"])["turns"]
    assert read_conversation(store, "org", "user:b", "session", admin=False,
                             turn_ids=["turn"])["turns"] == []
    assert read_conversation(store, "org", "user:a", "another-session", admin=False,
                             turn_ids=["turn"])["turns"] == []
    with pytest.raises(ValueError):
        read_conversation(store, "org", "user:a", "session", admin=False, turn_ids=[])


@pytest.mark.parametrize("owner", ["", "deleted"])
def test_missing_owner_is_hidden_from_viewer(owner):
    store = populated_store(owner)
    assert read_conversation(store, "org", "user:a", "session", admin=False)["turns"] == []


def test_cross_org_is_hidden():
    store = populated_store()
    with pytest.raises(PermissionError):
        read_conversation(store, "other", "user:a", "session", admin=False)


def test_orphan_connector_is_admin_only():
    store = populated_store()
    store._conn.execute("DELETE FROM connectors")
    assert read_conversation(store, "org", "user:a", "session", admin=False)["turns"] == []
    assert read_conversation(store, "org", "user:b", "session", admin=True)["turns"]


def test_mixed_owner_session_is_hidden_entirely():
    store = populated_store()
    store._conn.execute("INSERT INTO machines VALUES(?,?,?)", ("other-machine", "org", "b"))
    store._conn.execute(
        "INSERT INTO connectors VALUES(?,?,?)", ("other-connector", "org", "other-machine")
    )
    expiry = _iso(_now() + timedelta(days=1))
    store._conn.execute(
        "INSERT INTO conversation_turns VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            "other-turn",
            "org",
            "session",
            "other-connector",
            2,
            "other secret",
            "",
            "",
            "complete",
            expiry,
        ),
    )
    assert read_conversation(store, "org", "user:a", "session", admin=False)["turns"] == []


def test_agent_definitions_have_separate_read_only_tools(tmp_path):
    db = DatabaseStore(tmp_path / "agents.db")
    try:
        org = db.create_organization("ConversationOrg")
        oid = str(org["id"])
        created = ensure_conversation_agents(db, oid, "test-model")
        assert ensure_conversation_agents(db, oid, "test-model") == created
        personal = db.get_agent_definition(created["agent_own"])
        admin = db.get_agent_definition(created["agent_admin"])
        assert personal is not None
        assert personal["tools"] == '["conversation_read_own", "conversation_search_own"]'
        assert admin is not None
        assert admin["tools"] == (
            '["conversation_read_admin", "conversation_search_admin", "rag_search"]'
        )
        assert "rag_search" not in personal["tools"]  # SV08-2 — 개인 에이전트에는 문서 검색 없음
        assert all(tool["side_effect"] == "read" for tool in db.list_runtime_tools(oid))
        personal_registry = ToolRegistry(db, organization_id=oid, agent_def=personal)
        assert personal_registry.names() == ["conversation_read_own", "conversation_search_own"]
        assert personal_registry.get("conversation_read_admin") is None
        assert personal_registry.get("conversation_search_admin") is None
        denied = personal_registry.execute(
            "conversation_read_admin",
            {"session_id": "other"},
            run_ctx={"actor": "user:viewer"},
        )
        assert not denied.ok and "not allowed" in denied.error
        assert all("write" not in name for name in personal_registry.names())
    finally:
        db.close()


def test_real_store_owner_mapping_and_deleted_owner(tmp_path):
    db = DatabaseStore(tmp_path / "conversation.db")
    try:
        org = db.create_organization("ConversationOwners")
        oid = str(org["id"])
        viewer = db.upsert_oidc_user("https://idp.test", "viewer-a", email="old@example.com")
        admin = db.upsert_oidc_user("https://idp.test", "admin-b")
        db.ensure_membership(oid, str(viewer["id"]), role="viewer")
        db.ensure_membership(oid, str(admin["id"]), role="operator")
        machine = db.create_machine(oid, "pc", owner_user_id=str(viewer["id"]))
        connector = db.create_connector(oid, str(machine["id"]), "credential-hash")
        db.upsert_conversation_turn(
            organization_id=oid,
            agent_id="agent",
            agent_session_id="private-session",
            connector_id=str(connector["id"]),
            turn_key="turn-1",
            retention_days=30,
            fields={
                "turn_no": 1,
                "user_text": "private question",
                "commentary_text": "",
                "final_answer_text": "private answer",
                "status": "complete",
                "content_hash": "hash-1",
                "extractor_version": "test",
                "occurred_at": "",
                "parent_external_session_id": "",
                "branch_turn_no": None,
            },
        )
        assert read_conversation(db, oid, f"user:{viewer['id']}", "private-session", admin=False)[
            "turns"
        ]
        assert read_conversation(db, oid, f"user:{admin['id']}", "private-session", admin=True)[
            "turns"
        ]
        db.upsert_oidc_user("https://idp.test", "viewer-a", email="new@example.com")
        assert read_conversation(db, oid, f"user:{viewer['id']}", "private-session", admin=False)[
            "turns"
        ]
        with db.tx() as conn:
            conn.execute(
                "UPDATE machines SET owner_user_id='deleted-user' WHERE id=?", (machine["id"],)
            )
        assert (
            read_conversation(db, oid, f"user:{viewer['id']}", "private-session", admin=False)[
                "turns"
            ]
            == []
        )
        assert read_conversation(db, oid, f"user:{admin['id']}", "private-session", admin=True)[
            "turns"
        ]
        audits = db._conn.execute(
            "SELECT redacted_details FROM audit_logs WHERE action='conversation_session_read'"
        ).fetchall()
        assert audits and all("private question" not in row[0] for row in audits)
    finally:
        db.close()
