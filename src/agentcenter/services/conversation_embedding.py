"""대화 턴 임베딩 스캔 (1209-SV05-E2, 20번 계약안).

완결(complete) 턴 중 벡터가 없거나 낡은 것을 찾아 임베딩해 저장한다.
임베딩 텍스트는 서버·수집기가 이미 마스킹한 요청 + 최종 답변이다
(안내문 제외). PostgreSQL(pgvector) 전용 — SQLite·미설정이면 건너뛴다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from ..llm.embed import embed_texts, embedding_settings

logger = logging.getLogger("agentcenter.services.conversation_embedding")

EXPECTED_DIMENSIONS = 1536  # conversation_turn_vectors.embedding vector(1536)
MAX_EMBED_CHARS = 6000  # 길이 상한 — 긴 턴은 앞부분만(D14)


@dataclass
class EmbedStats:
    selected: int = 0
    embedded: int = 0
    skipped_dim: int = 0
    failed: int = 0


def build_embed_text(turn: dict[str, Any]) -> str:
    user = str(turn.get("user_text") or "").strip()
    answer = str(turn.get("final_answer_text") or "").strip()
    return "\n\n".join(p for p in (user, answer) if p)[:MAX_EMBED_CHARS]


def embed_pending_turns(store: Any, settings: Any, *, limit: int = 256) -> EmbedStats:
    stats = EmbedStats()
    cfg = embedding_settings(settings)
    if cfg is None:
        return stats
    base_url, api_key, model = cfg
    turns = store.list_turns_pending_embedding(model, limit)
    stats.selected = len(turns)
    if not turns:
        return stats
    texts = [build_embed_text(t) for t in turns]
    vectors = embed_texts(base_url=base_url, api_key=api_key, model=model, texts=texts)
    if vectors is None or len(vectors) != len(turns):
        stats.failed = len(turns)
        return stats
    for turn, vec in zip(turns, vectors, strict=True):
        if len(vec) != EXPECTED_DIMENSIONS:
            stats.skipped_dim += 1
            logger.error(
                "conversation embedding dimension mismatch turn=%s dims=%d",
                turn["id"],
                len(vec),
            )
            continue
        try:
            store.upsert_conversation_vector(str(turn["id"]), model, vec, str(turn["content_hash"]))
            stats.embedded += 1
        except Exception:
            stats.failed += 1
            logger.warning("conversation vector upsert failed turn=%s", turn["id"], exc_info=True)
    return stats
