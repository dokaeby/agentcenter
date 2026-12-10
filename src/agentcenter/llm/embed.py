"""임베딩 클라이언트 — OpenAI 호환 /embeddings 엔드포인트.

계약:
- 실패는 None 반환 — 호출부(conflict-check 의미 유사도)는 임베딩
  없이도 규칙 점수로 동작해야 하므로 예외를 전파하지 않는다.
- api_key는 Authorization 헤더에만 쓰고 로그·예외 메시지에 넣지 않는다.
"""

from __future__ import annotations

import logging

import httpx

logger = logging.getLogger("agentcenter.llm.embed")

_EMBED_TIMEOUT = 30.0
_MAX_BATCH = 256  # 제공자별 입력 수 상한 대비 보수적 값


def embedding_settings(settings: object) -> tuple[str, str, str] | None:
    """(base_url, api_key, model) — 임베딩 전용 설정(D24). 채팅 LLM_* 설정은 쓰지 않는다.

    모델이 없으면 기능 꺼짐(None). 모델은 있는데 주소가 없으면 설정 오류이므로
    조용히 채팅 설정으로 대체하지 않고 경고만 남기고 None."""
    model = str(getattr(settings, "llm_embedding_model", "") or "")
    if not model:
        return None
    base_url = str(getattr(settings, "embedding_base_url", "") or "")
    if not base_url:
        logger.warning(
            "embedding model set but AGENTCENTER_EMBEDDING_BASE_URL is empty — embedding disabled"
        )
        return None
    return base_url, str(getattr(settings, "embedding_api_key", "") or ""), model


def embed_texts(
    *,
    base_url: str,
    api_key: str,
    model: str,
    texts: list[str],
) -> list[list[float]] | None:
    """texts를 임베딩 벡터 목록으로 변환 — 실패 시 None.

    반환 벡터는 입력 순서와 동일하다(제공자가 data[].index를 주면
    그 순서로 재정렬한다)."""
    if not texts or not model or not base_url:
        return None
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    url = f"{base_url.rstrip('/')}/embeddings"
    vectors: list[list[float]] = []
    for i in range(0, len(texts), _MAX_BATCH):
        batch = texts[i : i + _MAX_BATCH]
        try:
            with httpx.Client(timeout=_EMBED_TIMEOUT) as client:
                resp = client.post(
                    url,
                    headers=headers,
                    json={"model": model, "input": batch},
                )
            if resp.status_code >= 400:
                logger.warning("embed http %s (batch %d)", resp.status_code, i)
                return None
            data = resp.json().get("data") or []
        except Exception:
            logger.warning("embed request failed", exc_info=True)
            return None
        # index가 있으면 순서 보정, 없으면 응답 순서 그대로.
        # 제공자가 200으로 잘못된 index/비숫자 벡터를 보내도 예외를
        # 밖으로 새지 않게 파싱 전체를 가드한다 — 호출부는 None 폴백.
        try:
            indexed = sorted(
                (int(d.get("index", j)), d.get("embedding"))
                for j, d in enumerate(data)
                if isinstance(d, dict)
            )
            for _idx, emb in indexed:
                if not isinstance(emb, list) or not emb:
                    return None
                vectors.append([float(x) for x in emb])
        except (TypeError, ValueError):
            logger.warning("embed malformed response data", exc_info=True)
            return None
        if len(vectors) != i + len(batch):
            logger.warning("embed count mismatch: got %d want %d", len(vectors), len(texts))
            return None
    return vectors
