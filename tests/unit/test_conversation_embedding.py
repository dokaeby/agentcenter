"""SV05-E1~E3: 대화 임베딩 스캔·설정 분리·마이그레이션 19."""

from types import SimpleNamespace

import pytest

from agentcenter.config import Settings
from agentcenter.llm.embed import embedding_settings
from agentcenter.services import conversation_embedding as ce
from agentcenter.store.db import Store
from agentcenter.workers import daemon

VEC = [0.1] * ce.EXPECTED_DIMENSIONS


def _settings(**kw):
    base = dict(
        llm_embedding_model="emb-model",
        embedding_base_url="https://emb.test/v1",
        embedding_api_key="emb-key",
        llm_base_url="https://chat.test/v1",
        llm_api_key="chat-key",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_embedding_settings_are_separate_from_chat():
    assert embedding_settings(_settings()) == ("https://emb.test/v1", "emb-key", "emb-model")
    # 채팅 설정만 있고 임베딩 주소가 없으면 대체하지 않고 꺼진다(D24, 폴백 없음).
    assert embedding_settings(_settings(embedding_base_url="")) is None
    assert embedding_settings(_settings(llm_embedding_model="")) is None


def test_settings_fields_exist_and_default_empty(monkeypatch):
    monkeypatch.delenv("AGENTCENTER_EMBEDDING_BASE_URL", raising=False)
    monkeypatch.delenv("AGENTCENTER_EMBEDDING_API_KEY", raising=False)
    s = Settings(_env_file=None, mode="debug")
    assert s.embedding_base_url == "" and s.embedding_api_key == ""


def test_build_embed_text_excludes_commentary_and_truncates():
    turn = {"user_text": "질문", "commentary_text": "안내", "final_answer_text": "답변"}
    assert ce.build_embed_text(turn) == "질문\n\n답변"
    long = {"user_text": "가" * 10000, "final_answer_text": ""}
    assert len(ce.build_embed_text(long)) == ce.MAX_EMBED_CHARS


class FakeStore:
    def __init__(self, turns):
        self.turns, self.written = turns, []

    def list_turns_pending_embedding(self, model, limit):
        return self.turns

    def upsert_conversation_vector(self, turn_id, model, vec, content_hash):
        self.written.append((turn_id, model, len(vec), content_hash))


def _turns():
    return [
        {"id": "t1", "content_hash": "h1", "user_text": "q1", "final_answer_text": "a1"},
        {"id": "t2", "content_hash": "h2", "user_text": "q2", "final_answer_text": ""},
    ]


def test_embed_pending_success_uses_embedding_config(monkeypatch):
    seen = {}

    def fake_embed(**kw):
        seen.update(kw)
        return [VEC, VEC]

    monkeypatch.setattr(ce, "embed_texts", fake_embed)
    store = FakeStore(_turns())
    stats = ce.embed_pending_turns(store, _settings())
    assert stats.embedded == 2 and stats.failed == 0
    assert seen["base_url"] == "https://emb.test/v1" and seen["api_key"] == "emb-key"
    assert store.written[0] == ("t1", "emb-model", 1536, "h1")


def test_embed_pending_failure_writes_nothing(monkeypatch):
    monkeypatch.setattr(ce, "embed_texts", lambda **kw: None)
    store = FakeStore(_turns())
    stats = ce.embed_pending_turns(store, _settings())
    assert stats.failed == 2 and store.written == []


def test_embed_pending_wrong_dimension_is_skipped(monkeypatch):
    monkeypatch.setattr(ce, "embed_texts", lambda **kw: [[0.1] * 10, VEC])
    store = FakeStore(_turns())
    stats = ce.embed_pending_turns(store, _settings())
    assert stats.skipped_dim == 1 and stats.embedded == 1
    assert [w[0] for w in store.written] == ["t2"]


def test_embed_pending_disabled_without_config():
    store = FakeStore(_turns())
    assert ce.embed_pending_turns(store, _settings(embedding_base_url="")).selected == 0
    assert store.written == []


def test_sqlite_store_skips_vectors_and_applies_migration_19(tmp_path):
    db = Store(tmp_path / "e.db")
    try:
        assert db.list_turns_pending_embedding("m") == []
        versions = {r["version"] for r in db._conn.execute("SELECT version FROM schema_migrations")}
        assert 19 in versions
    finally:
        db.close()


def test_daemon_backoff_doubles_and_resets(monkeypatch):
    results = [ce.EmbedStats(failed=1), ce.EmbedStats(failed=1), ce.EmbedStats(embedded=1)]
    monkeypatch.setattr(ce, "embed_pending_turns", lambda *a, **k: results.pop(0))
    clock = {"t": 1000.0}
    monkeypatch.setattr(daemon.time, "monotonic", lambda: clock["t"])
    state: dict = {}
    daemon._maybe_embed_conversations(None, None, state)
    assert state["conv_embed_next"] == pytest.approx(1000.0 + 10.0)  # 5s * 2^1
    # 대기 중에는 호출하지 않는다.
    daemon._maybe_embed_conversations(None, None, state)
    assert len(results) == 2
    clock["t"] = 1011.0
    daemon._maybe_embed_conversations(None, None, state)
    assert state["conv_embed_next"] == pytest.approx(1011.0 + 20.0)  # 5s * 2^2
    clock["t"] = 1040.0
    daemon._maybe_embed_conversations(None, None, state)
    assert state["conv_embed_fails"] == 0
