"""LLM 경계 — OpenAI 호환 chat/completions 최소 클라이언트.

jobMate llm/client.py에서 skillRadar 파이프라인이 실제로 쓰는 부분만
이식했다: ModelConfig, extract_json, OpenAICompatClient.complete.
function-calling(tools/tool_choice)·tracing/langsmith·FakeLLM는 포팅하지
않는다 — radar는 schema/JSON 추출 경로만 사용한다.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

logger = logging.getLogger("agentcenter.llm")

T = TypeVar("T", bound=BaseModel)


class ModelConfig(BaseModel):
    """호출 단위 모델 설정 — api_key는 코드에 두지 않고 settings/env에서 주입."""

    model: str
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout_seconds: float = 60.0


class LLMError(Exception):
    pass


class LLMClient(Protocol):
    """LLM 호출 경계 — fake 구현이 동일 계약을 따른다.

    반환 계약: (파싱된 출력, usage{tokens_in,tokens_out}). schema가 주어지면
    검증된 모델/dict, 아니면 JSON 또는 원문 str."""

    def complete(
        self,
        *,
        model: ModelConfig,
        system: str,
        user: str,
        schema: type[T] | None = None,
    ) -> tuple[T | dict[str, Any] | str, dict[str, int]]:
        """반환: (파싱된 출력, usage{tokens_in,tokens_out})."""
        ...


def extract_json(text: str) -> Any:
    """모델 출력에서 JSON 객체/배열을 추출한다. 실패 시 ValueError."""
    # 코드펜스 우선
    m = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, re.S)
    candidates = [m.group(1)] if m else []
    # 첫 { 또는 [ ~ 마지막 } 또는 ]
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start >= 0:
        end_candidates = [i for i in (text.rfind("}"), text.rfind("]")) if i >= 0]
        end = max(end_candidates) if end_candidates else -1
        if end > start:
            candidates.append(text[start : end + 1])
    for cand in candidates:
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            continue
    raise ValueError("no JSON found in model output")


class OpenAICompatClient:
    """OpenAI 호환 chat/completions 클라이언트. httpx + 재시도."""

    def __init__(self, max_retries: int = 2, backoff: float = 1.0) -> None:
        self._max_retries = max_retries
        self._backoff = backoff

    def complete(
        self,
        *,
        model: ModelConfig,
        system: str,
        user: str,
        schema: type[T] | None = None,
    ) -> tuple[Any, dict[str, int]]:
        headers = {"Content-Type": "application/json"}
        if model.api_key:
            headers["Authorization"] = f"Bearer {model.api_key}"
        payload: dict[str, Any] = {
            "model": model.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": model.temperature,
            "max_tokens": model.max_tokens,
        }
        if schema is not None:
            payload["response_format"] = {"type": "json_object"}
        url = f"{model.base_url.rstrip('/')}/chat/completions"
        last_err: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                with httpx.Client(timeout=model.timeout_seconds) as client:
                    resp = client.post(url, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < self._max_retries:
                    logger.warning(
                        "llm %s attempt %d/%d http %s — retrying",
                        model.model,
                        attempt + 1,
                        self._max_retries + 1,
                        resp.status_code,
                    )
                    time.sleep(self._backoff * (2**attempt))
                    continue
                if resp.status_code >= 400:
                    # 업스트림 에러 본문에 secret이 섞일 수 있으므로 길이만 남긴다
                    raise LLMError(f"llm http {resp.status_code}: {resp.text[:200]!r}")
                resp.raise_for_status()
                data = resp.json()
                message = data["choices"][0]["message"]
                text = message.get("content") or ""
                usage = {
                    "tokens_in": data.get("usage", {}).get("prompt_tokens", 0),
                    "tokens_out": data.get("usage", {}).get("completion_tokens", 0),
                }
                if schema is not None:
                    parsed = schema.model_validate(extract_json(text))
                    return parsed, usage
                try:
                    return extract_json(text), usage
                except ValueError:
                    return text, usage
            except (httpx.HTTPError, KeyError, IndexError, ValueError, ValidationError) as e:
                last_err = e
                if attempt < self._max_retries:
                    logger.warning(
                        "llm %s attempt %d/%d failed: %s — retrying",
                        model.model,
                        attempt + 1,
                        self._max_retries + 1,
                        str(e)[:200],
                    )
                    time.sleep(self._backoff * (2**attempt))
                    continue
                logger.error(
                    "llm %s failed after %d attempts: %s",
                    model.model,
                    attempt + 1,
                    str(e)[:200],
                )
                raise LLMError(f"llm call failed after {attempt + 1} attempts: {e}") from e
        raise LLMError(f"llm call failed: {last_err}")
