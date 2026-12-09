"""runtime 도메인 Pydantic 계약 — data-model.md의 agent_definitions /
runtime_tools / runtime_sessions / runtime_messages 컬럼 제약을
API 입력·출력 모델로 옮긴다."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

MemoryPolicy = Literal["none", "session"]
SideEffect = Literal["read", "write"]

_DEFAULT_OBJECT_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


class AgentDefinitionIn(BaseModel):
    """POST/PATCH /runtime/agents 요청 — version·enabled는 서버 관리."""

    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    system_prompt: str = Field(min_length=1)
    model: str = ""
    tools: list[str] = Field(default_factory=list)
    step_budget: int = Field(default=10, ge=1, le=100)
    memory_policy: MemoryPolicy = "session"
    graph: dict[str, Any] | str | None = None

    @field_validator("tools")
    @classmethod
    def _dedupe_tools(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(t for t in v if str(t).strip()))


class AgentDefinitionOut(AgentDefinitionIn):
    id: str
    organization_id: str
    enabled: bool = True
    version: int = 1
    created_at: str = ""
    updated_at: str = ""


class ToolIn(BaseModel):
    """POST /runtime/tools 요청 — side_effect=write는 approval 강제."""

    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=lambda: dict(_DEFAULT_OBJECT_SCHEMA))
    executor: str = Field(min_length=1)
    executor_config: dict[str, Any] = Field(default_factory=dict)
    permission_scope: str = Field(min_length=1)
    requires_approval: bool = False
    side_effect: SideEffect = "read"
    enabled: bool = True

    @model_validator(mode="after")
    def _write_requires_approval(self) -> ToolIn:
        if self.side_effect == "write":
            self.requires_approval = True
        return self


class ToolOut(ToolIn):
    id: str
    organization_id: str
    created_at: str = ""
    updated_at: str = ""


class SessionIn(BaseModel):
    agent_id: str = Field(min_length=1)
    title: str = ""


class SessionOut(BaseModel):
    id: str
    organization_id: str
    agent_id: str
    title: str = ""
    created_at: str = ""
    updated_at: str = ""


class RunCreateIn(BaseModel):
    """POST /runtime/runs — session_id 없으면 새 runtime session 생성."""

    agent_id: str = Field(min_length=1)
    session_id: str = ""
    task: str = Field(min_length=1)


class RunOut(BaseModel):
    id: str
    status: str = ""
    session_id: str = ""
    agent_id: str = ""
    agent_definition_version: int | None = None
    model: str = ""
    step_count: int = 0
    token_usage: dict[str, int] = Field(default_factory=dict)
    error: str = ""
    created_at: str = ""
    updated_at: str = ""


class MessageIn(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tool_call_id: str = ""


class MessageOut(MessageIn):
    id: str = ""
    session_id: str = ""
    run_id: str = ""
    seq: int = 0
    compacted: bool = False
    created_at: str = ""


class CorpusDocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    source_ref: str = ""
    content: str = Field(min_length=1)


class CorpusDocumentOut(BaseModel):
    id: str
    organization_id: str
    title: str
    source_ref: str = ""
    content_hash: str = ""
    chunk_count: int = 0
    created_at: str = ""
    updated_at: str = ""


class CorpusChunkOut(BaseModel):
    id: str
    document_id: str
    chunk_index: int
    content: str
    created_at: str = ""
