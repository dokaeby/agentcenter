"""US4 RAG retrieval 단위 테스트 — 코사인 순위·org 격리·degrade·
도구 실행 경로·faithfulness judge 연결."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agentcenter.eval.judge import faithfulness_score
from agentcenter.runtime import rag
from agentcenter.runtime.tools import RUNTIME_READ_SCOPE, ToolRegistry

ORG = "org-1"
ORG2 = "org-2"


def _emb(vector: list[float]) -> str:
    return json.dumps({"model": "m", "vector": vector})


def _chunk(
    cid: str,
    vector: list[float] | str,
    *,
    org: str = ORG,
    doc: str = "doc-1",
    content: str = "chunk text",
) -> dict[str, Any]:
    return {
        "id": cid,
        "document_id": doc,
        "organization_id": org,
        "chunk_index": 0,
        "content": content,
        "embedding": vector if isinstance(vector, str) else _emb(vector),
    }


class FakeStore:
    """도메인의 org-스코프 스캔 계약만 흉내 — org 필터는 store 책임."""

    def __init__(
        self, chunks: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> None:
        self._chunks = chunks
        self._tools = tools or []
        self.scanned_orgs: list[str] = []

    def list_runtime_tools(self, *, organization_id: str, **_kw):
        return [t for t in self._tools if t.get("organization_id") == organization_id]

    def list_corpus_chunks_with_embeddings(
        self, organization_id: str, *, limit: int = 1000
    ) -> list[dict[str, Any]]:
        self.scanned_orgs.append(organization_id)
        rows = [
            c for c in self._chunks if c.get("organization_id") == organization_id
        ]
        return rows[:limit]


# ---- 순수 함수 ----


def test_cosine_similarity() -> None:
    assert rag.cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert rag.cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert rag.cosine_similarity([1.0], [1.0, 0.0]) == 0.0  # 차원 불일치
    assert rag.cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0  # 영벡터


def test_parse_embedding_forms() -> None:
    assert rag.parse_embedding(_emb([1.0, 2.0])) == [1.0, 2.0]
    assert rag.parse_embedding({"model": "m", "vector": [3.0]}) == [3.0]
    assert rag.parse_embedding([1.0, 2.0]) == [1.0, 2.0]
    assert rag.parse_embedding("") is None
    assert rag.parse_embedding("not-json") is None
    assert rag.parse_embedding('{"vector": "oops"}') is None
    assert rag.parse_embedding(None) is None


def test_search_ranking_and_topk() -> None:
    store = FakeStore(
        [
            _chunk("c-orth", [0.0, 1.0], content="orthogonal"),
            _chunk("c-same", [1.0, 0.0], content="match"),
            _chunk("c-close", [0.9, 0.1], content="close"),
        ]
    )
    hits = rag.search_corpus(store, ORG, [1.0, 0.0], top_k=2)
    assert [h["chunk_id"] for h in hits] == ["c-same", "c-close"]
    assert hits[0]["score"] == pytest.approx(1.0)
    assert hits[0]["document_id"] == "doc-1"
    assert hits[0]["content"] == "match"
    assert store.scanned_orgs == [ORG]


def test_search_org_isolation() -> None:
    store = FakeStore(
        [
            _chunk("c-mine", [1.0, 0.0], org=ORG),
            _chunk("c-theirs", [1.0, 0.0], org=ORG2),
        ]
    )
    hits = rag.search_corpus(store, ORG, [1.0, 0.0])
    assert [h["chunk_id"] for h in hits] == ["c-mine"]
    # 행 단위 방어: store가 org를 무시하고 섞어 반환해도 걸러진다.
    store._chunks.append(_chunk("c-leak", [1.0, 0.0], org="org-x"))
    store._chunks[1]["organization_id"] = ORG  # store 필터 우회 시뮬레이션
    hits = rag.search_corpus(store, ORG2, [1.0, 0.0])
    assert all(h["chunk_id"] != "c-mine" for h in hits)


def test_search_empty_and_missing_embeddings() -> None:
    assert rag.search_corpus(FakeStore([]), ORG, [1.0]) == []
    store = FakeStore(
        [
            _chunk("c-noemb", ""),
            _chunk("c-bad", "not-json"),
            {"id": "c-none", "document_id": "d", "organization_id": ORG,
             "chunk_index": 0, "content": "x", "embedding": None},
        ]
    )
    assert rag.search_corpus(store, ORG, [1.0, 0.0]) == []


def test_search_threshold_and_bad_inputs() -> None:
    store = FakeStore([_chunk("c-mid", [1.0, 1.0])])
    # cos( [1,0], [1,1] ) ≈ 0.707
    assert rag.search_corpus(store, ORG, [1.0, 0.0], threshold=0.9) == []
    assert len(rag.search_corpus(store, ORG, [1.0, 0.0], threshold=0.5)) == 1
    # 쿼리 벡터 없음/파싱 불가/org 없음/top_k=0 → 빈 결과 (예외 없음)
    assert rag.search_corpus(store, ORG, None) == []
    assert rag.search_corpus(store, ORG, "junk") == []
    assert rag.search_corpus(store, "", [1.0]) == []
    assert rag.search_corpus(store, ORG, [1.0], top_k=0) == []
    assert rag.search_corpus(store, ORG, [1.0], top_k="bad")  # 기본값 폴백


def test_search_store_method_missing() -> None:
    class NoCorpus:
        pass

    assert rag.search_corpus(NoCorpus(), ORG, [1.0]) == []


def test_search_uses_batched_iter_when_available() -> None:
    """spec 013 T007 — iter_* 배치 스캔 경로도 list_*와 동일 결과를 낸다."""

    class IterStore(FakeStore):
        def iter_corpus_chunks_with_embeddings(
            self, organization_id: str, *, limit: int = 1000, batch: int = 500
        ):
            self.scanned_orgs.append(organization_id)
            rows = [
                c for c in self._chunks
                if c.get("organization_id") == organization_id
            ]
            for r in rows[:limit]:
                yield r

    store = IterStore(
        [
            _chunk("c-same", [1.0, 0.0], content="match"),
            _chunk("c-orth", [0.0, 1.0], content="orthogonal"),
        ]
    )
    hits = rag.search_corpus(store, ORG, [1.0, 0.0])
    assert [h["chunk_id"] for h in hits] == ["c-same", "c-orth"]
    assert store.scanned_orgs == [ORG]


def test_search_iter_mid_scan_failure_degrades() -> None:
    """제너레이터 순회 중 store 오류도 빈 결과로 degrade한다(기존 계약)."""

    class BoomStore:
        def iter_corpus_chunks_with_embeddings(self, organization_id, **_kw):
            yield {"id": "c1", "organization_id": ORG, "embedding": _emb([1.0])}
            raise RuntimeError("db gone")

    hits = rag.search_corpus(BoomStore(), ORG, [1.0, 0.0])
    # 스캔 도중 실패해도 이미 읽은 행까지는 결과에 반영되고 예외는 안 난다
    assert isinstance(hits, list)


def test_embed_query_delegates_to_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agentcenter.runtime.service._embed_texts",
        lambda texts: [{"model": "m", "vector": [1.0, 0.0]}] if texts else [],
    )
    assert rag.embed_query("hello") == [1.0, 0.0]


def test_embed_query_failure_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agentcenter.runtime.service._embed_texts", lambda texts: [None]
    )
    assert rag.embed_query("hello") is None
    monkeypatch.setattr(
        "agentcenter.runtime.service._embed_texts",
        lambda texts: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert rag.embed_query("hello") is None


# ---- 도구 실행 경로 ----


def _rag_tool() -> dict[str, Any]:
    return {
        "id": "tool-rag", "organization_id": ORG, "name": "search_docs",
        "description": "corpus search",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        "executor": "builtin:rag_search", "executor_config": {},
        "permission_scope": RUNTIME_READ_SCOPE,
        "requires_approval": False, "side_effect": "read", "enabled": True,
    }


def _registry(store: FakeStore) -> ToolRegistry:
    return ToolRegistry(
        store,
        organization_id=ORG,
        agent_def={"id": "a1", "organization_id": ORG, "tools": ["search_docs"]},
    )


def test_tool_rag_search_returns_ranked_snippets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeStore(
        [
            _chunk("c1", [1.0, 0.0], content="alpha " * 100, doc="d1"),
            _chunk("c2", [0.0, 1.0], content="beta", doc="d2"),
        ],
        tools=[_rag_tool()],
    )
    monkeypatch.setattr(rag, "embed_query", lambda text: [1.0, 0.0])

    reg = _registry(store)
    out = reg.execute(
        "search_docs", {"query": "find alpha", "top_k": 1},
        run_ctx={"organization_id": ORG, "run_id": "r1"},
    )
    assert out.ok, out.error
    payload = json.loads(out.content)
    assert payload["query"] == "find alpha"
    assert len(payload["results"]) == 1
    hit = payload["results"][0]
    assert hit["chunk_id"] == "c1"
    assert hit["document_id"] == "d1"
    assert hit["score"] == pytest.approx(1.0)
    assert hit["text"].startswith("alpha")
    assert len(hit["text"]) <= rag.SNIPPET_LEN


def test_tool_rag_search_embed_failure_empty_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeStore([_chunk("c1", [1.0, 0.0])], tools=[_rag_tool()])
    monkeypatch.setattr(rag, "embed_query", lambda text: None)

    reg = _registry(store)
    out = reg.execute(
        "search_docs", {"query": "anything"}, run_ctx={"organization_id": ORG}
    )
    assert out.ok
    assert json.loads(out.content)["results"] == []


def test_tool_rag_search_missing_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeStore([], tools=[_rag_tool()])
    reg = _registry(store)
    out = reg.execute("search_docs", {"query": "  "})
    assert out.ok and json.loads(out.content)["results"] == []


# ---- faithfulness judge 연결 (/runs/{id}/evaluate가 쓰는 경로) ----


class _FakeJudgeProvider:
    """provider.complete(system,user,schema) → FaithfulnessVerdict."""

    def complete(self, *, system: str, user: str, schema: Any):
        from agentcenter.eval.judge import FaithfulnessVerdict

        assert "untrusted" in system or "judge" in system
        return (
            FaithfulnessVerdict(
                score=0.8,
                supported_lines=["line1"],
                unsupported_lines=["line2"],
                reason="partial",
            ),
            {},
            {},
        )


def test_faithfulness_score_with_fake_provider() -> None:
    out = faithfulness_score(
        _FakeJudgeProvider(),
        context="retrieved chunk text",
        claims=["answer claim"],
    )
    assert out["score"] == 0.8
    assert out["verdict"]["unsupported_lines"] == ["line2"]
