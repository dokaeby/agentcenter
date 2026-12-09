"""spec 012 US5 — agent_definitions.graph JSON 실행 (LangGraph StateGraph).

agent_def["graph"]가 있으면 engine.run_agent_loop이 이 모듈로 위임한다
(additive 경로 — 선형 tool-calling loop 동작은 불변).

graph JSON 형식:
    {
      "entry": "plan",           # 선택 — 기본값은 첫 노드
      "max_iterations": 10,      # 선택 — 기본값은 agent step_budget
      "nodes": [
        {"id": "plan",  "type": "llm", "prompt": "..."},
        {"id": "write", "type": "tool", "tool": "echo", "arguments": {...}},
        {"id": "check", "type": "condition",
         "check": {"field": "answer", "op": "contains", "value": "FAIL"}},
        {"id": "gate",  "type": "approval", "tool": "echo", "arguments": {...}}
      ],
      "edges": [
        {"from": "plan", "to": "check"},
        {"from": "check", "to": "plan", "when": true},
        {"from": "check", "to": "write", "when": false}
      ]
    }

노드 타입:
- llm:       provider.complete_with_tools 1회 — content를 outputs[node]/answer에 기록
- tool:      ToolRegistry 실행 — 승인 필요 tool은 approval 생성 후 대기
- condition: check 평가 → condition_result(bool) — "when" 조건부 엣지가 라우팅
- approval:  승인 게이트 — approvals 행 생성 후 run 대기(waiting_approval)

pause/resume (FR-011 기존 상태 기계 재사용):
- pause: approvals 행(purpose='runtime_tool', operation_id=run_id) 생성,
  scope_snapshot에 재개 정보(node/iterations/tool/arguments/answer) 보관,
  run → waiting_approval. assistant 체크포인트 메시지로 worker resume 감지
  (_run_has_progress)를 보장한다.
- resume: POST /runtime/runs/{id}/resume → worker → engine → run_graph(resume=True):
  최신 approval 행의 decision을 읽고 — approved면 일시정지 노드부터
  그래프를 재빌드해 이어가고, rejected면 cancelled, expired/invalidated면
  failed, 아직 pending이면 waiting_approval을 유지한다.
- 노드 출력 메시지는 runtime_messages에 run_id로 적재된다 — 재개 시
  이 실행의 이력만으로 state가 복원된다(memory_policy와 무관하게 적재:
  재개 정확성이 그래프 실행 계약이다).

비신뢰 경계: tool 결과는 engine과 동일하게 wrap_untrusted/sanitize_untrusted로
감싸 모델 메시지에 넣는다 — 데이터이지 지시가 아니다.

usage/outputs 한계: resume 호출은 그 호출 범위의 usage만 반환하고,
condition이 참조하는 outputs는 재개 지점 이후 갱신분만 유지된다
(answer는 approval scope_snapshot으로 보존된다).
"""

from __future__ import annotations

import json
import logging
import operator
from typing import Annotated, Any, TypedDict

from ..radar.guards import sanitize_untrusted, wrap_untrusted
from . import storeio
from .tools import ToolOutcome, ToolRegistry, tool_needs_approval, validate_arguments

logger = logging.getLogger("agentcenter.runtime.graph")

_NODE_TYPES = ("llm", "tool", "condition", "approval")
_PAUSE_MARKER_PREFIX = "[approval]"
_TERMINAL_USAGE = {"tokens_in": 0, "tokens_out": 0}
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


class GraphSpecError(ValueError):
    """graph JSON 스펙 검증 실패 — run을 failed로 종단한다."""


# ---- state 스키마 ----


def _graph_state_schema() -> Any:
    """LangGraph 채널 스키마 — 노드가 읽고 쓰는 키를 모두 선언한다
    (스키마 밖 키는 채널에 잡히지 않는다 — workers/graph.py와 동일 규약)."""

    class GraphState(TypedDict, total=False):
        store: Any
        settings: Any
        provider: Any
        organization_id: Any
        run_id: Any
        session_id: Any
        agent_id: Any
        actor: Any
        registry: Any
        model_cfg: Any
        run_ctx: Any
        messages: Annotated[list, operator.add]
        outputs: Any
        usage: Any
        iterations: Any
        seq: Any
        answer: Any
        condition_result: Any
        pause_node: Any
        fail_reason: Any
        approval_decision: Any
        approved_tools: Any
        stop: Any

    return GraphState


# ---- spec 파싱/검증 ----


def parse_graph_spec(agent_def: dict[str, Any]) -> dict[str, Any] | None:
    """agent_def["graph"] → 정규화 dict. 비어 있으면 None, 잘못되면 GraphSpecError."""
    raw = agent_def.get("graph") if isinstance(agent_def, dict) else None
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except ValueError as e:
            raise GraphSpecError(f"invalid graph json: {e}") from e
    elif isinstance(raw, dict):
        data = raw
    else:
        raise GraphSpecError(
            f"graph must be object or json string, got {type(raw).__name__}"
        )
    if not isinstance(data, dict) or not data:
        return None

    nodes = data.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise GraphSpecError("graph.nodes must be a non-empty list")
    ids: set[str] = set()
    for n in nodes:
        if not isinstance(n, dict):
            raise GraphSpecError("graph.nodes entries must be objects")
        nid = str(n.get("id") or "")
        ntype = str(n.get("type") or "")
        if not nid:
            raise GraphSpecError("graph node missing id")
        if nid in ids:
            raise GraphSpecError(f"duplicate graph node id: {nid}")
        if ntype not in _NODE_TYPES:
            raise GraphSpecError(f"unknown node type '{ntype}' at node {nid}")
        ids.add(nid)

    edges = data.get("edges") or []
    if not isinstance(edges, list):
        raise GraphSpecError("graph.edges must be a list")
    for e in edges:
        if not isinstance(e, dict):
            raise GraphSpecError("graph.edges entries must be objects")
        src = str(e.get("from") or "")
        dst = str(e.get("to") or "")
        if src not in ids or dst not in ids:
            raise GraphSpecError(f"graph edge references unknown node: {src}->{dst}")
        if "when" in e and not isinstance(e.get("when"), (bool, str)):
            raise GraphSpecError("graph edge 'when' must be bool or string")

    entry = str(data.get("entry") or "") or str(nodes[0].get("id"))
    if entry not in ids:
        raise GraphSpecError(f"graph entry node not found: {entry}")

    raw_max = data.get("max_iterations")
    if raw_max is None:
        try:
            max_iterations = max(1, int(agent_def.get("step_budget") or 10))
        except (TypeError, ValueError):
            max_iterations = 10
    else:
        try:
            max_iterations = int(raw_max)
        except (TypeError, ValueError):
            raise GraphSpecError("graph.max_iterations must be int") from None
        if max_iterations < 1:
            raise GraphSpecError("graph.max_iterations must be >= 1")

    data["nodes"] = nodes
    data["edges"] = edges
    data["entry"] = entry
    data["max_iterations"] = max_iterations
    return data


# ---- node 실행 공통 ----


def _emit(
    store: Any,
    *,
    org: str,
    run_id: str,
    session_id: str,
    seq: int,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    storeio.emit_run_event(
        store,
        organization_id=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type=event_type,
        payload=payload,
    )


def _persist_msg(
    store: Any,
    *,
    org: str,
    session_id: str,
    run_id: str,
    role: str,
    content: str,
) -> None:
    """그래프 상태 체크포인트 — 실패해도 run을 죽이지 않는다(engine._persist와 동일shape)."""
    try:
        storeio.append_runtime_message(
            store,
            organization_id=org,
            session_id=session_id,
            run_id=run_id,
            role=role,
            content=content,
        )
    except Exception as e:  # pragma: no cover - store 오류는 best-effort
        logger.warning("graph message persist failed run=%s: %s", run_id, e)


def _history_messages(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """재개용 이력 → provider 메시지. 체크포인트 마커는 제외한다."""
    out: list[dict[str, Any]] = []
    for m in rows:
        role = str(m.get("role") or "")
        content = str(m.get("content") or "")
        if not content or role not in ("system", "user", "assistant"):
            continue
        if role == "assistant" and content.startswith(_PAUSE_MARKER_PREFIX):
            continue
        out.append({"role": role, "content": content})
    return out


def _usage_add(usage: dict[str, Any], step_usage: Any) -> dict[str, Any]:
    def _int(u: Any, *keys: str) -> int:
        if not isinstance(u, dict):
            return 0
        for k in keys:
            if u.get(k) is not None:
                try:
                    return int(u[k])
                except (TypeError, ValueError):
                    return 0
        return 0

    return {
        "tokens_in": int(usage.get("tokens_in") or 0)
        + _int(step_usage, "tokens_in", "input_tokens"),
        "tokens_out": int(usage.get("tokens_out") or 0)
        + _int(step_usage, "tokens_out", "output_tokens"),
    }


# ---- approval 행 (storeio 규약 + graph 재개 정보) ----


def _create_graph_approval(
    store: Any,
    *,
    org: str,
    run_id: str,
    tool: str,
    arguments: dict[str, Any],
    node_id: str,
    iterations: int,
    answer: str,
    actor: str = "",
) -> dict[str, Any]:
    """승인 행 생성 — purpose='runtime_tool', operation_id=run_id 규약 유지
    (storeio.create_approval_request와 동일), scope_snapshot에 재개 정보 추가."""
    scope = {
        "run_id": run_id,
        "tool": tool,
        "arguments": arguments,
        "node": node_id,
        "iterations": int(iterations),
        "answer": str(answer or "")[:2000],
    }
    fn = getattr(store, "create_runtime_approval", None) or getattr(
        store, "create_approval", None
    )
    if fn is None:
        return storeio.create_approval_request(
            store,
            organization_id=org,
            run_id=run_id,
            tool_name=tool,
            arguments=arguments,
            actor=actor,
        )
    try:
        row = fn(
            organization_id=org,
            operation_id=run_id,
            purpose="runtime_tool",
            scope_snapshot=scope,
            requested_by=actor,
        )
    except TypeError:
        # 시그니처가 좁은 구현 — storeio 레거시 경로(node/iterations 손실)
        row = storeio.create_approval_request(
            store,
            organization_id=org,
            run_id=run_id,
            tool_name=tool,
            arguments=arguments,
            actor=actor,
        )
    return dict(row or {})


def _find_pending_approval(
    store: Any, *, org: str, run_id: str, tool: str, node_id: str
) -> dict[str, Any] | None:
    """같은 run+tool+node의 pending 승인 재사용 — 재호출 시 중복 행 방지."""
    for row in storeio.list_run_approvals(store, organization_id=org, run_id=run_id):
        if str(row.get("decision") or "") != "pending":
            continue
        scope = storeio.loads_json(row.get("scope_snapshot"), {}) or {}
        if not isinstance(scope, dict):
            continue
        if tool and str(scope.get("tool") or "") != tool:
            continue
        if str(scope.get("node") or "") == node_id:
            return row
    return None


def _execute_approved(
    registry: ToolRegistry, tool_name: str, arguments: dict[str, Any], run_ctx: dict
) -> ToolOutcome:
    """승인 완료된 tool 실행 — registry.execute의 approval 게이트를 우회해야
    하므로 동일 패키지 내부(_scope_allowed/_dispatch)를 사용한다.
    검증/실행 semantics는 execute()와 동일(게이트 제외)."""
    row = registry.get(tool_name)
    if row is None:
        return ToolOutcome(
            ok=False, tool=tool_name, error=f"unknown or not allowed tool: {tool_name}"
        )
    if not registry._scope_allowed(row):
        return ToolOutcome(
            ok=False,
            tool=tool_name,
            error=f"permission denied for scope: {row.get('permission_scope')}",
        )
    schema = storeio.loads_json(row.get("input_schema"), {})
    errors = validate_arguments(schema if isinstance(schema, dict) else {}, arguments)
    if errors:
        return ToolOutcome(ok=False, tool=tool_name, error="; ".join(errors))
    executor = str(row.get("executor") or "")
    try:
        content = registry._dispatch(executor, arguments, row, run_ctx)
    except NotImplementedError:
        return ToolOutcome(ok=False, tool=tool_name, error=f"not_implemented: {executor}")
    except Exception as e:
        logger.warning("graph approved tool %s failed: %s", tool_name, e)
        return ToolOutcome(
            ok=False, tool=tool_name, error=f"{type(e).__name__}: {e}"
        )
    text = (
        content
        if isinstance(content, str)
        else json.dumps(content, ensure_ascii=False, default=str)
    )
    return ToolOutcome(ok=True, tool=tool_name, content=text)


# ---- condition 평가 ----


def _resolve_field(state: dict[str, Any], field: str) -> Any:
    """check.field 해석 — 'answer'/'iterations' 등 채널, 'outputs.<node>' 중첩 경로."""
    parts = [p for p in str(field).split(".") if p]
    if not parts:
        return None
    cur: Any = state
    if parts[0] == "outputs":
        cur = state.get("outputs") or {}
        parts = parts[1:]
    for p in parts:
        if isinstance(cur, dict):
            cur = cur.get(p)
        elif cur is None:
            return None
        else:
            cur = getattr(cur, p, None)
    return cur


def _eval_check(check: dict[str, Any], state: dict[str, Any]) -> bool:
    op = str(check.get("op") or "exists").strip().lower()
    want = check.get("value")
    actual = _resolve_field(state, str(check.get("field") or ""))
    if op == "exists":
        return actual is not None
    if op == "equals":
        return actual == want
    if op == "not_equals":
        return actual != want
    if op in ("contains", "not_contains"):
        if actual is None:
            hay = ""
        elif isinstance(actual, str):
            hay = actual
        else:
            hay = json.dumps(actual, ensure_ascii=False, default=str)
        hit = str(want) in hay
        return hit if op == "contains" else not hit
    if op in ("gt", "lt"):
        try:
            a = float(actual)  # type: ignore[arg-type]
            b = float(want)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        return a > b if op == "gt" else a < b
    return False


def _when_matches(when: Any, result: Any) -> bool:
    if isinstance(when, str):
        want = when.strip().lower() in ("true", "1", "yes", "pass")
    else:
        want = bool(when)
    return want == bool(result)


def _node_start(state: dict[str, Any], max_iterations: int) -> tuple[int, dict[str, Any] | None]:
    """노드 공통 시작 — 카운터 증가 + 상한/cancel 검사.

    반환: (iterations, 조기종료 dict|None) — engine의 매 step cancel
    경합 검사(run 상태 재확인)와 동일 의도."""
    it = int(state.get("iterations") or 0) + 1
    if it > max_iterations:
        return it, {"iterations": it, "fail_reason": "max_iterations_exceeded"}
    if state.get("stop"):
        return it, {"iterations": it}
    status = storeio.get_run_status(state["store"], str(state["run_id"]))
    if status == "cancelled":
        return it, {"iterations": it, "stop": "cancelled"}
    if status in _TERMINAL_STATUSES:
        return it, {"iterations": it, "stop": status}
    return it, None


# ---- 노드 팩토리 ----


def _make_node(cfg: dict[str, Any], max_iterations: int) -> Any:
    ntype = str(cfg.get("type") or "")
    if ntype == "llm":
        fn = _node_llm
    elif ntype == "tool":
        fn = _node_tool
    elif ntype == "condition":
        fn = _node_condition
    else:
        fn = _node_approval
    node_id = str(cfg["id"])

    def node(state: dict[str, Any]) -> dict[str, Any]:
        return fn(state, cfg, node_id, max_iterations)

    return node


def _node_llm(
    state: dict[str, Any], cfg: dict[str, Any], node_id: str, max_iterations: int
) -> dict[str, Any]:
    store = state["store"]
    org = str(state["organization_id"])
    run_id = str(state["run_id"])
    session_id = str(state["session_id"])
    it, early = _node_start(state, max_iterations)
    if early is not None:
        return early

    messages = list(state.get("messages") or [])
    call_messages = list(messages)
    prompt = str(cfg.get("prompt") or "")
    if prompt:
        call_messages.append({"role": "user", "content": prompt})

    seq = int(state.get("seq") or 0)
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.llm_call",
        payload={
            "node": node_id,
            "model": getattr(state.get("model_cfg"), "model", ""),
            "messages": len(call_messages),
        },
    )
    try:
        result, step_usage = state["provider"].complete_with_tools(
            model=state.get("model_cfg"),
            messages=call_messages,
            tools=None,
            tool_choice="auto",
        )
    except Exception as e:
        seq += 1
        _emit(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            seq=seq,
            event_type="runtime.error",
            payload={"node": node_id, "message": f"{type(e).__name__}: {e}"},
        )
        return {
            "iterations": it,
            "seq": seq,
            "fail_reason": f"llm_error:{type(e).__name__}",
        }

    content = str(getattr(result, "content", "") or "")
    usage = _usage_add(dict(state.get("usage") or _TERMINAL_USAGE), step_usage)
    storeio.record_run_usage(
        store,
        organization_id=org,
        run_id=run_id,
        event_seq=seq,
        tokens_in=int(step_usage.get("tokens_in") or 0)
        if isinstance(step_usage, dict)
        else 0,
        tokens_out=int(step_usage.get("tokens_out") or 0)
        if isinstance(step_usage, dict)
        else 0,
    )

    outputs = dict(state.get("outputs") or {})
    outputs[node_id] = content
    msg = {"role": "assistant", "content": content}
    _persist_msg(
        store, org=org, session_id=session_id, run_id=run_id, role="assistant", content=content
    )
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.graph_node",
        payload={"node": node_id, "type": "llm", "status": "completed"},
    )
    return {
        "iterations": it,
        "seq": seq,
        "messages": [msg],
        "outputs": outputs,
        "usage": usage,
        "answer": content,
        "condition_result": None,
    }


def _pause_for_approval(
    state: dict[str, Any],
    *,
    node_id: str,
    ntype: str,
    tool: str,
    arguments: dict[str, Any],
    it: int,
    seq: int,
) -> dict[str, Any]:
    """승인 대기 — approvals 행 + 체크포인트 메시지 + pause_node 세팅."""
    store = state["store"]
    org = str(state["organization_id"])
    run_id = str(state["run_id"])
    session_id = str(state["session_id"])
    existing = _find_pending_approval(store, org=org, run_id=run_id, tool=tool, node_id=node_id)
    if existing is None:
        existing = _create_graph_approval(
            store,
            org=org,
            run_id=run_id,
            tool=tool,
            arguments=arguments,
            node_id=node_id,
            iterations=it,
            answer=str(state.get("answer") or ""),
            actor=str(state.get("actor") or ""),
        )
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.approval_request",
        payload={
            "approval_id": str(existing.get("id") or ""),
            "tool": tool,
            "arguments": arguments,
            "node": node_id,
        },
    )
    # 체크포인트 마커 — worker resume 감지(_run_has_progress) 보장
    marker = f"{_PAUSE_MARKER_PREFIX} node '{node_id}' awaiting approval for {tool or 'gate'}"
    _persist_msg(
        store, org=org, session_id=session_id, run_id=run_id, role="assistant", content=marker
    )
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.graph_node",
        payload={"node": node_id, "type": ntype, "status": "paused"},
    )
    return {
        "iterations": it,
        "seq": seq,
        "messages": [{"role": "assistant", "content": marker}],
        "pause_node": node_id,
        "condition_result": None,
    }


def _node_tool(
    state: dict[str, Any], cfg: dict[str, Any], node_id: str, max_iterations: int
) -> dict[str, Any]:
    store = state["store"]
    org = str(state["organization_id"])
    run_id = str(state["run_id"])
    session_id = str(state["session_id"])
    it, early = _node_start(state, max_iterations)
    if early is not None:
        return early

    name = str(cfg.get("tool") or "")
    arguments = cfg.get("arguments") if isinstance(cfg.get("arguments"), dict) else {}
    registry: ToolRegistry = state["registry"]
    row = registry.get(name) if name else None
    if row is None:
        return {"iterations": it, "fail_reason": f"unknown_tool:{name}"}

    seq = int(state.get("seq") or 0)
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.tool_call",
        payload={"node": node_id, "tool": name, "arguments": arguments},
    )

    needs = tool_needs_approval(row)
    approved = name in [str(t) for t in (state.get("approved_tools") or [])]
    if needs and not approved:
        return _pause_for_approval(
            state, node_id=node_id, ntype="tool", tool=name, arguments=arguments, it=it, seq=seq
        )

    run_ctx = state.get("run_ctx") or {}
    approved_exec = approved and needs
    if approved_exec:
        outcome = _execute_approved(registry, name, arguments, run_ctx)
    else:
        outcome = registry.execute(name, arguments, run_ctx=run_ctx)

    content = outcome.message_content
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.tool_result",
        payload={"node": node_id, "tool": name, "ok": outcome.ok, "content": content[:2000]},
    )
    wrapped = wrap_untrusted(f"tool:{name}", sanitize_untrusted(content)[:8000])
    _persist_msg(
        store, org=org, session_id=session_id, run_id=run_id, role="user", content=wrapped
    )
    outputs = dict(state.get("outputs") or {})
    outputs[node_id] = content
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.graph_node",
        payload={
            "node": node_id,
            "type": "tool",
            "status": "completed" if outcome.ok else "failed",
        },
    )
    result = {
        "iterations": it,
        "seq": seq,
        "messages": [{"role": "user", "content": wrapped}],
        "outputs": outputs,
        "condition_result": None,
    }
    if approved_exec:
        # 승인 소비 — 동일 툴 재호출은 새 승인을 요구한다 (A-F6)
        result["approved_tools"] = []
    return result


def _node_condition(
    state: dict[str, Any], cfg: dict[str, Any], node_id: str, max_iterations: int
) -> dict[str, Any]:
    store = state["store"]
    org = str(state["organization_id"])
    run_id = str(state["run_id"])
    session_id = str(state["session_id"])
    it, early = _node_start(state, max_iterations)
    if early is not None:
        return early

    check = cfg.get("check") if isinstance(cfg.get("check"), dict) else {}
    result = _eval_check(check, state)
    seq = int(state.get("seq") or 0)
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.graph_node",
        payload={"node": node_id, "type": "condition", "status": "completed", "result": result},
    )
    outputs = dict(state.get("outputs") or {})
    outputs[node_id] = result
    return {
        "iterations": it,
        "seq": seq,
        "outputs": outputs,
        "condition_result": result,
    }


def _node_approval(
    state: dict[str, Any], cfg: dict[str, Any], node_id: str, max_iterations: int
) -> dict[str, Any]:
    it, early = _node_start(state, max_iterations)
    if early is not None:
        return early
    seq = int(state.get("seq") or 0)

    decision = str(state.get("approval_decision") or "")
    if decision == "approved":
        # resume — 게이트 통과, 결정은 소비, tool 바인딩이 있으면 승인 목록에 유지
        seq += 1
        _emit(
            state["store"],
            org=str(state["organization_id"]),
            run_id=str(state["run_id"]),
            session_id=str(state["session_id"]),
            seq=seq,
            event_type="runtime.graph_node",
            payload={"node": node_id, "type": "approval", "status": "approved"},
        )
        return {"iterations": it, "seq": seq, "condition_result": None, "approval_decision": ""}
    if decision:
        # run_graph이 invoke 전에 rejected/expired를 처리한다 — 방어적 종단
        return {"iterations": it, "fail_reason": f"approval_{decision}"}

    tool = str(cfg.get("tool") or "")
    arguments = cfg.get("arguments") if isinstance(cfg.get("arguments"), dict) else {}
    return _pause_for_approval(
        state, node_id=node_id, ntype="approval", tool=tool, arguments=arguments, it=it, seq=seq
    )


# ---- 그래프 컴파일 ----


def _compile(spec: dict[str, Any], start_node: str) -> Any:
    from langgraph.graph import END, START, StateGraph

    nodes = spec["nodes"]
    edges_by_from: dict[str, list[dict[str, Any]]] = {}
    for e in spec["edges"]:
        edges_by_from.setdefault(str(e.get("from")), []).append(e)
    max_iterations = int(spec["max_iterations"])

    graph = StateGraph(_graph_state_schema())
    for node_cfg in nodes:
        graph.add_node(str(node_cfg["id"]), _make_node(node_cfg, max_iterations))

    path_map = {str(n["id"]): str(n["id"]) for n in nodes}
    path_map[END] = END
    for node_cfg in nodes:
        nid = str(node_cfg["id"])
        outs = edges_by_from.get(nid, [])

        def _router(state: dict[str, Any], _outs: list = outs) -> str:
            if state.get("fail_reason") or state.get("pause_node") or state.get("stop"):
                return END
            for e in _outs:
                when = e.get("when")
                if when is None:
                    return str(e.get("to"))
                if _when_matches(when, state.get("condition_result")):
                    return str(e.get("to"))
            return END

        graph.add_conditional_edges(nid, _router, path_map)
    graph.add_edge(START, start_node)
    return graph.compile()


# ---- 종단 헬퍼 ----


def _fail_run(
    store: Any,
    *,
    org: str,
    run_id: str,
    session_id: str,
    reason: str,
    steps: int = 0,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    seq = storeio.next_event_seq(store, org, run_id)
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.error",
        payload={"message": reason},
    )
    seq += 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.state_transition",
        payload={"from": "running", "to": "failed", "reason": reason},
    )
    storeio.update_run_status(store, run_id, "failed")
    return {
        "status": "failed",
        "steps": steps,
        "usage": usage or dict(_TERMINAL_USAGE),
        "error": reason,
    }


def _cancel_run(
    store: Any,
    *,
    org: str,
    run_id: str,
    session_id: str,
    reason: str,
    steps: int = 0,
) -> dict[str, Any]:
    seq = storeio.next_event_seq(store, org, run_id)
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.state_transition",
        payload={"from": "waiting_approval", "to": "cancelled", "reason": reason},
    )
    storeio.update_run_status(store, run_id, "cancelled")
    return {"status": "cancelled", "steps": steps, "usage": dict(_TERMINAL_USAGE), "error": reason}


# ---- 실행 엔트리 ----


def run_graph(
    *,
    store: Any,
    settings: Any,
    provider: Any,
    run_id: str,
    session_id: str,
    agent_def: dict[str, Any],
    task: str = "",
    resume: bool = False,
    actor: str = "",
    granted_scopes: set[str] | None = None,
) -> dict[str, Any]:
    """graph 실행 — engine.run_agent_loop와 동일 시그니처/반환 계약.

    반환: {status, answer?, steps, usage, error?/pending?} — status는
    completed/failed/cancelled/waiting_approval."""
    # 순환 import 회피 — 호출 시점에 engine 로드 완료 상태 사용
    from .engine import _model_config

    org = str(agent_def.get("organization_id") or "")
    try:
        spec = parse_graph_spec(agent_def)
    except GraphSpecError as e:
        return _fail_run(
            store, org=org, run_id=run_id, session_id=session_id, reason=f"invalid_graph: {e}"
        )
    if spec is None:
        return _fail_run(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            reason="invalid_graph: empty graph spec",
        )

    registry = ToolRegistry(
        store,
        organization_id=org,
        agent_def=agent_def,
        granted_scopes=granted_scopes,
    )
    model_cfg = _model_config(settings, agent_def)
    run_ctx = {
        "run_id": run_id,
        "session_id": session_id,
        "organization_id": org,
        "agent_id": str(agent_def.get("id") or ""),
        "actor": actor,
    }
    seq0 = storeio.next_event_seq(store, org, run_id)
    max_iterations = int(spec["max_iterations"])

    base: dict[str, Any] = {
        "store": store,
        "settings": settings,
        "provider": provider,
        "organization_id": org,
        "run_id": run_id,
        "session_id": session_id,
        "agent_id": str(agent_def.get("id") or ""),
        "actor": actor,
        "registry": registry,
        "model_cfg": model_cfg,
        "run_ctx": run_ctx,
    }

    if resume:
        prepared = _prepare_resume(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            agent_def=agent_def,
            task=task,
            spec=spec,
            base=base,
            seq0=seq0,
        )
        if prepared is not None and "status" in prepared:
            return prepared  # pending/rejected/expired — 상태 전이 완료
        state0 = prepared
        start_node = str(state0.pop("_start_node"))
    else:
        system = str(agent_def.get("system_prompt") or "")
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        if task:
            messages.append({"role": "user", "content": task})
            # 그래프 재개 계약 — memory_policy와 무관하게 이력을 적재한다
            _persist_msg(
                store,
                org=org,
                session_id=session_id,
                run_id=run_id,
                role="user",
                content=task,
            )
        state0 = {
            **base,
            "messages": messages,
            "outputs": {},
            "usage": dict(_TERMINAL_USAGE),
            "iterations": 0,
            # seq0는 첫 이벤트 슬롯 — 노드는 state.seq+1부터 emit하므로 0에서 시작해야
            # 이벤트가 seq0부터 조밀해져 next_event_seq(len+1)와 충돌하지 않는다
            "seq": seq0 - 1,
            "answer": "",
            "condition_result": None,
            "approval_decision": "",
            "approved_tools": [],
        }
        start_node = str(spec["entry"])

    # engine 규약 — invoke 전 run을 running으로; 재개 시 waiting_approval→running 전이
    storeio.update_run_status(store, run_id, "running")
    if resume:
        _emit(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            seq=seq0,
            event_type="runtime.state_transition",
            payload={"from": "waiting_approval", "to": "running", "reason": "resumed"},
        )

    try:
        from langgraph.errors import GraphRecursionError

        graph = _compile(spec, start_node)
        final = graph.invoke(
            state0, config={"recursion_limit": max_iterations + 5}
        )
    except GraphRecursionError:
        return _fail_run(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            reason="max_iterations_exceeded",
            steps=max_iterations,
        )
    except Exception as e:
        logger.warning("graph invoke failed run=%s: %s", run_id, e)
        return _fail_run(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            reason=f"graph_error:{type(e).__name__}: {e}",
        )

    final = final if isinstance(final, dict) else {}
    steps = int(final.get("iterations") or 0)
    usage = final.get("usage") if isinstance(final.get("usage"), dict) else dict(_TERMINAL_USAGE)

    if final.get("stop"):
        stop = str(final["stop"])
        if stop == "cancelled":
            return _cancel_run(
                store,
                org=org,
                run_id=run_id,
                session_id=session_id,
                reason="cancelled_during_run",
                steps=steps,
            )
        return {
            "status": stop if stop in _TERMINAL_STATUSES else "failed",
            "steps": steps,
            "usage": usage,
        }

    if final.get("pause_node"):
        node = str(final["pause_node"])
        storeio.update_run_status(store, run_id, "waiting_approval")
        seq = int(final.get("seq") or seq0) + 1
        _emit(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            seq=seq,
            event_type="runtime.state_transition",
            payload={"from": "running", "to": "waiting_approval", "node": node},
        )
        return {
            "status": "waiting_approval",
            "steps": steps,
            "usage": usage,
            "pending": f"approval:{node}",
        }

    if final.get("fail_reason"):
        return _fail_run(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            reason=str(final["fail_reason"]),
            steps=steps,
            usage=usage,
        )

    answer = str(final.get("answer") or "")
    storeio.update_run_status(store, run_id, "completed")
    seq = int(final.get("seq") or seq0) + 1
    _emit(
        store,
        org=org,
        run_id=run_id,
        session_id=session_id,
        seq=seq,
        event_type="runtime.state_transition",
        payload={"from": "running", "to": "completed", "answer": answer[:500]},
    )
    return {"status": "completed", "answer": answer, "steps": steps, "usage": usage}


def _prepare_resume(
    store: Any,
    *,
    org: str,
    run_id: str,
    session_id: str,
    agent_def: dict[str, Any],
    task: str,
    spec: dict[str, Any],
    base: dict[str, Any],
    seq0: int,
) -> dict[str, Any] | None:
    """재개 상태 복원 — approval 결정에 따라 이어가기/종단.

    반환: 재개 state(_start_node 포함) 또는 종단 결과 dict(status 보유)."""
    approvals = storeio.list_run_approvals(store, organization_id=org, run_id=run_id)
    latest = approvals[0] if approvals else None
    scope = storeio.loads_json((latest or {}).get("scope_snapshot"), {})
    if not isinstance(scope, dict):
        scope = {}
    decision = str((latest or {}).get("decision") or "")
    node_id = str(scope.get("node") or "")
    tool = str(scope.get("tool") or "")
    iterations = int(scope.get("iterations") or 0)

    # scope에 node가 없는 레거시 행 — tool 이름으로 정지 노드 매칭
    if not node_id and tool:
        for n in spec["nodes"]:
            if str(n.get("tool") or "") == tool and str(n.get("type")) in ("tool", "approval"):
                node_id = str(n["id"])
                break

    if decision in ("", "pending"):
        storeio.update_run_status(store, run_id, "waiting_approval")
        return {
            "status": "waiting_approval",
            "steps": iterations,
            "usage": dict(_TERMINAL_USAGE),
            "pending": f"approval:{node_id or tool}",
        }
    if decision == "rejected":
        return _cancel_run(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            reason="approval_rejected",
            steps=iterations,
        )
    if decision in ("expired", "invalidated"):
        return _fail_run(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            reason=f"approval_{decision}",
            steps=iterations,
        )
    if decision != "approved":
        return _fail_run(
            store,
            org=org,
            run_id=run_id,
            session_id=session_id,
            reason=f"approval_{decision}",
            steps=iterations,
        )

    # approved — 일시정지 노드부터 재개
    rows = storeio.load_runtime_messages(
        store, session_id, organization_id=org, limit=1000
    )
    history = [
        m
        for m in rows
        if str(m.get("run_id") or "") == run_id and not m.get("compacted")
    ]
    messages = _history_messages(history)
    if not messages:
        system = str(agent_def.get("system_prompt") or "")
        if system:
            messages.append({"role": "system", "content": system})
        if task:
            messages.append({"role": "user", "content": task})

    state = {
        **base,
        "messages": messages,
        "outputs": {},
        "usage": dict(_TERMINAL_USAGE),
        # 재개 시 정지 노드가 재실행된다 — 카운터는 재실행분만 남도록 보정
        "iterations": max(0, iterations - 1),
        "seq": seq0,
        "answer": str(scope.get("answer") or ""),
        "condition_result": None,
        "approval_decision": "approved",
        "approved_tools": [tool] if tool else [],
        "_start_node": node_id or str(spec["entry"]),
    }
    return state
