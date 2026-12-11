"""SV06-S1 진행 안내 — 실행 이벤트를 사용자에게 보여 줄 한 줄 문구로 바꾼다.

문구는 서버가 정한 고정 한국어이고 모델이 만들지 않는다(22번 SV06-S1 설계). 이벤트
payload 원문(도구 인자·결과)은 담지 않는다 — 도구 이름으로 문구만 고른다.
DB의 `commentary_text`(수집한 외부 대화의 안내문)와는 별개 개념이다.
"""

from __future__ import annotations

from typing import Any

# 도구 이름 접두 → 문구. 위에서부터 먼저 맞는 항목을 쓴다.
_TOOL_LABELS: tuple[tuple[str, str], ...] = (
    ("conversation_search", "대화를 검색하는 중"),
    ("conversation_read", "대화 원문을 확인하는 중"),
    ("monitor_sessions", "세션 기록을 조회하는 중"),
    ("monitor_runs", "실행 기록을 조회하는 중"),
    ("monitor_usage", "사용량을 조회하는 중"),
    ("org_members", "조직 구성원을 조회하는 중"),
)
_DEFAULT_TOOL_LABEL = "도구를 실행하는 중"

LABEL_QUEUED = "요청을 접수했습니다"
LABEL_RUNNING = "요청을 처리하는 중"
LABEL_WRITING = "답변을 작성하는 중"
LABEL_APPROVAL = "승인을 기다리는 중"


def tool_label(tool: str) -> str:
    name = str(tool or "")
    for prefix, label in _TOOL_LABELS:
        if name.startswith(prefix):
            return label
    return _DEFAULT_TOOL_LABEL


def progress_for_event(event_type: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """이벤트 1건 → `{code, label, step}` 또는 None(보여 줄 것이 없음)."""
    step = payload.get("step") if isinstance(payload.get("step"), int) else None
    if event_type == "runtime.tool_call":
        return {
            "code": "tool_call",
            "label": tool_label(str(payload.get("tool") or "")),
            "step": step,
        }
    if event_type == "runtime.tool_result":
        # 도구가 끝나면 모델이 다음 단계를 쓴다.
        return {"code": "writing", "label": LABEL_WRITING, "step": step}
    if event_type == "runtime.state_transition":
        target = str(payload.get("to") or "")
        if target == "running":
            return {"code": "running", "label": LABEL_RUNNING, "step": None}
        if target == "waiting_approval":
            return {"code": "waiting_approval", "label": LABEL_APPROVAL, "step": None}
    return None
