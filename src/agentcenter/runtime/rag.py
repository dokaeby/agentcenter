"""RAG retrieval — corpus_chunks 임베딩 코사인 검색 (spec 012 US4).

벡터는 corpus_chunks.embedding TEXT 컬럼의 {"model","vector"} JSON —
pgvector 없이 Python 측 코사인으로 org 스코프 검색한다(data-model).
모든 실패는 빈 결과로 degrade — retrieval/임베딩 장애가 run을 죽이지
않는다(도구 레이어는 빈 results를 모델에 돌려준다).
"""

from __future__ import annotations

import json
import logging
import math
from typing import Any

logger = logging.getLogger("agentcenter.runtime.rag")

DEFAULT_TOP_K = 5
DEFAULT_THRESHOLD = 0.0
_SCAN_LIMIT = 10000  # 도메인 list_corpus_chunks_with_embeddings 상한과 동일
SNIPPET_LEN = 500  # 도구 결과에 노출하는 청크 텍스트 상한


def parse_embedding(raw: Any) -> list[float] | None:
    """corpus_chunks.embedding 값 → float 벡터. 실패 시 None.

    허용 형태: JSON 문자열 {"model":..., "vector":[...]}, 파싱된 dict,
    또는 벡터 리스트/튜플 그대로."""
    if raw is None:
        return None
    data = raw
    if isinstance(raw, str):
        if not raw.strip():
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if isinstance(data, dict):
        data = data.get("vector")
    if not isinstance(data, (list, tuple)) or not data:
        return None
    try:
        vec = [float(x) for x in data]
    except (TypeError, ValueError):
        return None
    return vec or None


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """코사인 유사도 — 차원 불일치·영벡터는 0.0."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = na = nb = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def embed_query(text: str) -> list[float] | None:
    """쿼리 1건 임베딩 — service._embed_texts와 동일 설정/실패 경로.

    임베딩 미설정·제공자 실패·빈 입력은 None — 호출부는 빈 결과로
    degrade한다(예외를 밖으로 던지지 않는다)."""
    try:
        from . import service

        vecs = service._embed_texts([str(text or "")])
    except Exception as e:
        logger.warning("rag query embed failed: %s", e)
        return None
    if not vecs:
        return None
    first = vecs[0]
    if isinstance(first, dict):
        return parse_embedding(first.get("vector"))
    return parse_embedding(first)


def _chunks_for_org(store: Any, organization_id: str) -> Any:
    """org의 임베딩 청크 스캔 — store 메서드 부재·실패 시 빈 반복자.

    iter_* 배치 제너레이터가 있으면 피크 메모리를 배치 크기로 제한하고,
    없으면(duck-typed store) list_* 폴백으로 동일 행을 순회한다."""
    it_fn = getattr(store, "iter_corpus_chunks_with_embeddings", None)
    if callable(it_fn):
        try:
            gen = it_fn(organization_id, limit=_SCAN_LIMIT)
        except TypeError:
            try:
                gen = it_fn(organization_id)
            except Exception as e:
                logger.warning("rag chunk scan failed org=%s: %s", organization_id, e)
                return iter(())
        except Exception as e:
            logger.warning("rag chunk scan failed org=%s: %s", organization_id, e)
            return iter(())

        def _safe() -> Any:
            # 제너레이터 본문은 순회 중에야 실행된다 — 스캔 도중의 store
            # 오류도 빈 결과로 degrade하기 위해 여기서 삼킨다.
            try:
                yield from gen
            except Exception as e:
                logger.warning("rag chunk scan failed org=%s: %s", organization_id, e)

        return _safe()
    fn = getattr(store, "list_corpus_chunks_with_embeddings", None)
    if not callable(fn):
        return iter(())
    try:
        rows = fn(organization_id, limit=_SCAN_LIMIT)
    except TypeError:
        try:
            rows = fn(organization_id)
        except Exception as e:
            logger.warning("rag chunk scan failed org=%s: %s", organization_id, e)
            return iter(())
    except Exception as e:
        logger.warning("rag chunk scan failed org=%s: %s", organization_id, e)
        return iter(())
    return iter([dict(r) for r in (rows or [])])


def _search_pgvector(
    store: Any, org: str, vec: list[float], k: int, thr: float
) -> list[dict[str, Any]] | None:
    """PostgreSQL(pgvector)면 DB 검색 — 불가·실패는 None(Python 검색으로 폴백)."""
    fn = getattr(store, "search_corpus_vectors", None)
    if not callable(fn) or not getattr(store, "_pg", False):
        return None
    try:
        from ..config import get_settings
        from ..llm.embed import embedding_settings

        cfg = embedding_settings(get_settings())
        if cfg is None:
            return None
        rows = fn(org, vec, cfg[2], top_k=k)
    except Exception as e:
        logger.warning("rag pgvector search failed org=%s: %s", org, e)
        return None
    if rows is None:
        return None
    out = [
        {
            "chunk_id": str(r.get("id") or ""),
            "document_id": str(r.get("document_id") or ""),
            "chunk_index": int(r.get("chunk_index") or 0),
            "score": round(float(r.get("score") or 0.0), 6),
            "content": str(r.get("content") or ""),
        }
        for r in rows
        if str(r.get("organization_id") or org) == org and float(r.get("score") or 0.0) >= thr
    ]
    out.sort(key=lambda r: (-float(r["score"]), str(r["chunk_id"])))
    return out[:k]


def search_corpus(
    store: Any,
    organization_id: str,
    query_vector: Any,
    *,
    top_k: int = DEFAULT_TOP_K,
    threshold: float = DEFAULT_THRESHOLD,
) -> list[dict[str, Any]]:
    """org 스코프 코사인 검색 — 점수 내림차순 top_k.

    반환 행: {chunk_id, document_id, chunk_index, score, content}.
    임베딩 없는/파싱 불가 청크는 스킵, score < threshold는 제외,
    org 불일치 행은 이중 방어로 제외한다."""
    vec = parse_embedding(query_vector)
    org = str(organization_id or "")
    try:
        k = max(0, int(top_k))
        thr = float(threshold)
    except (TypeError, ValueError):
        k, thr = DEFAULT_TOP_K, DEFAULT_THRESHOLD
    if vec is None or not org or k == 0:
        return []

    hits = _search_pgvector(store, org, vec, k, thr)
    if hits is not None:
        return hits

    scored: list[dict[str, Any]] = []
    for row in _chunks_for_org(store, org):
        # org 격리는 store 질의가 1차 — 행 단위 재검사로 방어 심화.
        if str(row.get("organization_id") or "") != org:
            continue
        emb = parse_embedding(row.get("embedding"))
        if emb is None:
            continue
        score = cosine_similarity(vec, emb)
        if score < thr:
            continue
        scored.append(
            {
                "chunk_id": str(row.get("id") or ""),
                "document_id": str(row.get("document_id") or ""),
                "chunk_index": int(row.get("chunk_index") or 0),
                "score": round(score, 6),
                "content": str(row.get("content") or ""),
            }
        )
    scored.sort(key=lambda r: (-float(r["score"]), str(r["chunk_id"])))
    return scored[:k]
