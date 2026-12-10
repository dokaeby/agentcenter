"""SV06 대화 유사도 검색 (20번 계약안).

권한은 실행 시점에 다시 검사하고, 소유자·조직 조건은 SQL WHERE에 둔다
(검색 후 걸러내면 상위 k가 비어 존재 여부가 새어 나간다).
점수는 코사인 유사도(1 − pgvector `<=>` 거리, D18)다. D28·D30에 따라 하한(기본 0.4)만 두어
너무 낮은 결과를 뺀다 — 관련 여부의 최종 판단은 에이전트가 원문을 읽고 한다.
PostgreSQL(pgvector) 전용 — 그 외는 vector_search_unavailable.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ...llm.embed import embed_texts, embedding_settings
from ...store.util import _iso, _now
from .. import storeio
from .queries import authorize_user

MAX_QUERY_CHARS = 500
MAX_TOP_K = 10
DEFAULT_TOP_K = 5
SNIPPET_CHARS = 200


def _error(code: str) -> dict[str, Any]:
    return {"results": [], "has_more": False, "error": code}


def _audit(store: Any, org: str, actor: str, scope: str, results: list[dict[str, Any]]) -> None:
    # 질의문은 기록하지 않는다 — 민감한 내용이 있을 수 있다.
    storeio.record_audit(
        store,
        "conversation_search",
        organization_id=org,
        actor_id=actor,
        details={
            "scope": scope,
            "result_count": len(results),
            "session_ids": sorted({str(r["session_id"]) for r in results}),
        },
    )


def search_conversations(
    store: Any,
    settings: Any,
    organization_id: str,
    actor: str,
    args: dict[str, Any],
    *,
    admin: bool,
) -> dict[str, Any]:
    user_id = authorize_user(store, organization_id, actor, admin=admin)
    scope = "admin" if admin else "own"

    query = str(args.get("query") or "").strip()
    if not query or len(query) > MAX_QUERY_CHARS:
        return _error("invalid_argument")
    try:
        top_k = int(args.get("top_k") or DEFAULT_TOP_K)
    except (TypeError, ValueError):
        return _error("invalid_argument")
    top_k = max(1, min(top_k, MAX_TOP_K))
    since = str(args.get("since") or "").strip()
    if since:
        try:
            datetime.fromisoformat(since.replace("Z", "+00:00"))
        except ValueError:
            return _error("invalid_argument")
    agent = str(args.get("agent") or "").strip()
    owner = str(args.get("owner") or "").strip() if admin else ""

    if not getattr(store, "_pg", False):
        return _error("vector_search_unavailable")
    cfg = embedding_settings(settings)
    if cfg is None:
        return _error("embedding_unavailable")
    base_url, api_key, model = cfg
    vectors = embed_texts(base_url=base_url, api_key=api_key, model=model, texts=[query])
    if not vectors or len(vectors[0]) != 1536:
        return _error("embedding_unavailable")
    literal = "[" + ",".join(repr(float(x)) for x in vectors[0]) + "]"

    where = [
        "t.organization_id=?",
        "v.model=?",
        "v.content_hash=t.content_hash",  # 낡은 벡터 제외
        "t.status='complete'",
        "t.expires_at>?",
    ]
    params: list[Any] = [literal, organization_id, model, _iso(_now())]
    if not admin:
        where.append("m.owner_user_id=?")
        params.append(user_id)
    elif owner:
        where.append("m.owner_user_id=?")
        params.append(owner)
    if since:
        where.append("t.occurred_at>=?")
        params.append(since)
    if agent:
        where.append("a.client_name=?")
        params.append(agent)
    params += [literal, top_k + 1]

    # where는 고정 조각이고 값은 전부 바인딩한다.
    sql = (
        "SELECT t.id,t.agent_session_id,t.turn_no,t.occurred_at,a.client_name AS agent,"  # noqa: S608
        " 1-(v.embedding <=> ?::vector) AS score,t.user_text,t.final_answer_text,"
        " m.owner_user_id,u.display_name,u.email"
        " FROM conversation_turn_vectors v"
        " JOIN conversation_turns t ON t.id=v.turn_id"
        " JOIN connectors c ON c.id=t.connector_id AND c.organization_id=t.organization_id"
        " JOIN machines m ON m.id=c.machine_id AND m.organization_id=t.organization_id"
        " LEFT JOIN agents a ON a.id=t.agent_id"
        " LEFT JOIN users u ON u.id=m.owner_user_id"
        " WHERE " + " AND ".join(where) + " ORDER BY v.embedding <=> ?::vector LIMIT ?"
    )
    try:
        with store.tx() as c:
            # 소유자·조직 필터가 붙은 HNSW는 반복 스캔 없이는 결과가 모자랄 수 있다.
            c.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
            rows = c.execute(sql, params).fetchall()
    except Exception:
        return _error("vector_search_unavailable")

    try:
        min_score = float(getattr(settings, "conversation_search_min_score", 0.4))
    except (TypeError, ValueError):
        min_score = 0.4
    kept = [r for r in rows if float(r["score"]) >= min_score]
    below = len(rows) - len(kept)  # top_k+1개만 가져오므로 '최소' 개수다
    has_more = len(kept) > top_k
    results: list[dict[str, Any]] = []
    for r in kept[:top_k]:
        item = {
            "turn_id": r["id"],
            "session_id": r["agent_session_id"],
            "turn_no": r["turn_no"],
            "occurred_at": r["occurred_at"],
            "agent": r["agent"] or "",
            "score": round(float(r["score"]), 4),
            "snippet_user": str(r["user_text"] or "")[:SNIPPET_CHARS],
            "snippet_answer": str(r["final_answer_text"] or "")[:SNIPPET_CHARS],
        }
        if admin:
            # D21: 로그인 이름만 표시. 비면 이메일, 그것도 없으면 사용자 id.
            item["owner"] = (
                str(r["display_name"] or "").strip()
                or str(r["email"] or "").strip()
                or str(r["owner_user_id"] or "").strip()
                or "(소유자 미지정)"
            )
        results.append(item)
    _audit(store, organization_id, actor, scope, results)
    out: dict[str, Any] = {"results": results, "has_more": has_more}
    if below:
        out["below_min_score"] = below
        out["min_score"] = min_score
    return out
