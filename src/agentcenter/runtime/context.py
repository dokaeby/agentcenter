"""engine·graph가 공유하는 런타임 헬퍼 — 순환 import 방지용 중립 모듈.

engine(선형 tool-calling loop)과 graph(LangGraph 실행 경로)는 같은 모델 설정
규칙을 써야 한다. 한쪽이 다른 쪽을 import하면 순환이 되므로, 양쪽이 이 모듈만
참조한다.
"""

from __future__ import annotations

from typing import Any

from ..llm.client import ModelConfig


def model_config(settings: Any, agent_def: dict[str, Any]) -> ModelConfig:
    """agent_def/설정 → provider ModelConfig."""
    return ModelConfig(
        model=str(agent_def.get("model") or getattr(settings, "llm_model", "") or ""),
        base_url=str(getattr(settings, "llm_base_url", "") or "https://api.openai.com/v1"),
        api_key=str(getattr(settings, "llm_api_key", "") or ""),
    )
