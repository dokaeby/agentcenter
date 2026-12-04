"""Claude Code → agentcenter 이벤트 수집기.

workmateboard `bridge_claude.py` + `agent_bridge.py`(Bridge diff/push)의
의미론을 agentcenter 수집 계약(POST /api/v1/events/batch,
POST /api/v1/heartbeats)으로 포팅한 독립 실행형 커넥터다.

수집 원천: ``CLAUDE_PROJECTS_DIR``(기본 ~/.claude/projects) 아래
``<slug>/*.jsonl``(transcript) + ``~/.claude/sessions/*.json``(실행 중
세션의 sessionId+mtime — transcript가 멈춰도 recency를 끌어올린다).
emits:

- session_started / session_ended — agent_session 수명주기
- run_state_changed — status ∈ running|waiting_input|idle
  (미해결 interactive tool_use(AskUserQuestion/ExitPlanMode)가 있으면
  waiting_input — 일반 tool_use 미해결은 running/idle)
- usage_reported — 세션별 누적 토큰이 증가했을 때 델타만 전송

실행::

    uv run python connector/claude_code_collector.py
    # 또는
    python -m connector.claude_code_collector

필요 env: AGENTCENTER_BASE_URL, AGENTCENTER_CONNECTOR_TOKEN.
선택 env: CLAUDE_PROJECTS_DIR, CLAUDE_STATE_PATH, CLAUDE_POLL_SECONDS,
CLAUDE_MAX_SESSIONS, CLAUDE_HEARTBEAT_SECONDS,
AGENTCENTER_CLAUDE_CONNECTOR_ENV(env 파일 경로).

로그에는 토큰·프롬프트·페이로드 원문을 남기지 않는다.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    # `python connector/claude_code_collector.py` 직접 실행 대비 — 리포 루트를
    # sys.path에 추가해 `connector.adapters` 임포트를 가능하게 한다.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connector.adapters.claude_code import ClaudeCodeAdapter
from connector.collector_common import (
    CollectorEngine,
    SessionSnapshot,
    _alive,
    _base_status,
    _clip,
    _env_float,
    _env_int,
    _has_tool_result,
    _iso,
    _iter_jsonl,
    _mtime,
    _read_edges,
    _text_of_content,
    _tool_use_names,
    _usage_int,
    acquire_instance_lock,
    load_env_file,
)

logger = logging.getLogger("agentcenter.claude_code_collector")

_CLAUDE_HEAD_BYTES = 128 * 1024
_CLAUDE_TAIL_BYTES = 512 * 1024


# ---------------------------------------------------------------------------
# 스캔 — bridge_claude.py 포팅
# ---------------------------------------------------------------------------


def _claude_entries(head: bytes, tail: bytes) -> tuple[list[dict], list[dict]]:
    """(head_entries, tail_entries) — title 용 head, 상태 용 tail."""
    head_entries = list(_iter_jsonl(head))
    if tail:
        # tail 첫 라인은 잘린 라인일 수 있으므로 첫 줄을 버린다.
        tail = tail.split(b"\n", 1)[1] if b"\n" in tail else b""
        return head_entries, list(_iter_jsonl(tail))
    return head_entries, []


def _claude_title(entries: Iterable[dict]) -> str:
    for e in entries:
        if e.get("type") != "user" or e.get("isMeta"):
            continue
        text = _text_of_content((e.get("message") or {}).get("content"))
        text = text.strip()
        # <command-...>, <local-command-...> 같은 메타 프롬프트 제외
        if text and not text.startswith("<"):
            return _clip(text, 60)
    return ""


def _claude_slug_project(slug: str) -> str:
    """'-Users-sec-Documents-foo' → 'foo' (basename).

    한계: Claude Code는 프로젝트 디렉터리명을 만들어 slug로 쓸 때
    경로 구분자뿐 아니라 일부 특수문자도 '-'로 치환한다. 원래 이름에
    '-'나 치환 대상 문자가 있으면 구분이 모호해지므로 이 값은
    best-effort다 — 정확한 프로젝트명은 transcript의 cwd 메타데이터가
    우선 사용되어야 한다(scan_claude 참조)."""
    decoded = slug.lstrip("-").replace("-", "/")
    return decoded.rsplit("/", 1)[-1] if decoded else slug


def _claude_tokens(entries: Iterable[dict]) -> tuple[int | None, int | None]:
    """assistant 메시지의 usage 합산 (head+tail 스캔 범위 내 best-effort)."""
    tin = tout = 0
    seen = False
    for e in entries:
        if e.get("type") != "assistant":
            continue
        msg = e.get("message")
        usage = msg.get("usage") if isinstance(msg, dict) else None
        if not isinstance(usage, dict):
            continue
        i = _usage_int(usage.get("input_tokens"))
        o = _usage_int(usage.get("output_tokens"))
        if i is None and o is None:
            continue
        tin += i or 0
        tout += o or 0
        seen = True
    return (tin, tout) if seen else (None, None)


# usage 누적합은 파일 전체를 봐야 정확하다 — 크기 상한을 두면 상한을
# 넘는 순간 부분 합산값으로 폴백해 누적 토큰이 급감하고, 엔진의
# 델타 기준선(마지막 emit 누적값)보다 작아져 usage가 영구히 멈춘다.
# 스트리밍 + 라인 단위 `"usage"` 프리필터라 메모리는 O(1)이고 큰
# 파일도 순차 I/O 1회분 비용만 든다 — 정확성을 위해 상한을 두지 않는다.
def _claude_usage_scan(path: Path) -> tuple[int | None, int | None]:
    """transcript 전체를 스트리밍해 assistant usage를 합산한다.

    head/tail 부분 파싱만으로는 큰 파일의 중간 구간 usage가 누락돼
    누적 토큰이 과소집계된다 — usage가 영향받는 레코드는 절대 건너뛰지
    않도록 파일을 끝까지 순회한다. `"usage"` 부분문자열이 없는 라인은
    json 파싱 없이 건너뛰어 비용을 줄인다. I/O 오류 시 (None, None) —
    호출자가 윈도우 합산으로 폴백한다."""
    tin = tout = 0
    seen = False
    try:
        with path.open("rb") as f:
            for raw in f:
                if b'"usage"' not in raw:
                    continue
                try:
                    e = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if not isinstance(e, dict) or e.get("type") != "assistant":
                    continue
                msg = e.get("message")
                usage = msg.get("usage") if isinstance(msg, dict) else None
                if not isinstance(usage, dict):
                    continue
                i = _usage_int(usage.get("input_tokens"))
                o = _usage_int(usage.get("output_tokens"))
                if i is None and o is None:
                    continue
                tin += i or 0
                tout += o or 0
                seen = True
    except OSError:
        return None, None
    return (tin, tout) if seen else (None, None)


# 사람 입력이 필요한 interactive tool만 decision(waiting_input)으로 본다 —
# Bash/Read 같은 일반 tool_use가 미해결인 것만으로는 waiting_input이 아니다.
_CLAUDE_DECISION_TOOLS = frozenset({"askuserquestion", "exitplanmode"})


def _is_claude_decision_tool(name: str) -> bool:
    return name.rsplit(".", 1)[-1].lower() in _CLAUDE_DECISION_TOOLS


def scan_claude(root: Path, now: float, *, max_sessions: int = 50) -> list[SessionSnapshot]:
    """root = ~/.claude/projects 디렉터리."""
    states: list[SessionSnapshot] = []
    if not root.is_dir():
        return states
    for path in sorted(root.glob("*/*.jsonl")):
        if path.name == "memory.jsonl" or not path.is_file():
            continue
        mtime = _mtime(path)
        if not _alive(mtime, now):
            continue
        head, tail = _read_edges(path, _CLAUDE_HEAD_BYTES, _CLAUDE_TAIL_BYTES)
        head_entries, tail_entries = _claude_entries(head, tail)
        # head+tail을 모두 사용 — 중간 크기 파일에서 tail만 쓰면
        # head 구간의 초기 엔트리(session_meta, 첫 user 메시지 등)가 누락된다.
        # 큰 파일은 tail 첫 라인이 잘려 있을 수 있으나 _claude_entries가 처리.
        entries = head_entries + tail_entries

        title = _claude_title(head_entries) or _claude_title(entries)
        project = ""
        cwd = ""
        for e in reversed(entries):
            c = e.get("cwd")
            if isinstance(c, str) and c:
                cwd = c
                break
        if cwd:
            project = Path(cwd).name
        if not project:
            project = _claude_slug_project(path.parent.name)

        # 마지막 assistant 이후 미해결 tool_use → decision
        pending: list[str] = []
        doing = ""
        model = ""
        requests = 0
        tool_calls = 0
        for e in entries:
            if e.get("isSidechain"):
                continue
            etype = e.get("type")
            raw_msg = e.get("message")
            msg = raw_msg if isinstance(raw_msg, dict) else {}
            content = msg.get("content")
            if etype == "assistant":
                mv = msg.get("model")
                if isinstance(mv, str) and mv:
                    model = mv
                requests += 1
                names = _tool_use_names(content)
                tool_calls += len(names)
                if names:
                    pending.extend(names)
                text = _text_of_content(content)
                if _clip(text, 1):
                    doing = _clip(text, 80)
            elif etype == "user" and _has_tool_result(content):
                # tool_result 도착 → 대기 해소 (id 매칭 없이 순서 기반)
                pending.clear()
        # interactive tool(AskUserQuestion/ExitPlanMode)만 decision —
        # 일반 tool_use 미해결은 에이전트가 계속 작업 중인 것이므로
        # waiting_input으로 오분류하지 않는다.
        decision = any(_is_claude_decision_tool(n) for n in pending)

        tokens_in = tokens_out = None
        try:
            # 우선 전체 스트리밍 스캔 — head/tail 윈도우 밖 usage 누락 방지.
            # (None, None)이면 윈도우 합산으로 폴백(대용량 파일 부분 집계).
            tokens_in, tokens_out = _claude_usage_scan(path)
            if tokens_in is None:
                tokens_in, tokens_out = _claude_tokens(head_entries + tail_entries)
        except Exception as e:
            logger.debug("claude token scan failed %s: %s", path, e)

        status = "decision" if decision else _base_status(mtime, now)
        states.append(
            SessionSnapshot(
                session_key=path.stem,
                project=project,
                title=title,
                status=status,
                doing=doing or (pending[-1] if pending else ""),
                model=model,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                event_at=_iso(mtime),
                path=str(path),
                requests=requests or None,
                tool_calls=tool_calls or None,
            )
        )

    # ~/.claude/sessions/*.json — 실행 중 세션의 sessionId+mtime.
    # 긴 도구 실행으로 transcript jsonl이 멈춰도 세션 파일이 최신이면
    # working을 유지한다 (devin sessions.db / codex catalog와 동일 패턴).
    by_key = {s.session_key: s for s in states}
    sdir = root.parent / "sessions"
    mtimes = {s.session_key: _mtime(Path(s.path)) for s in states}
    if sdir.is_dir():
        for sf in sorted(sdir.glob("*.json")):
            sm = _mtime(sf)
            if not _alive(sm, now):
                continue
            try:
                meta = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict):
                continue
            sid = str(meta.get("sessionId") or meta.get("session_id") or "")
            existing = by_key.get(sid)
            if existing is None or sm <= mtimes.get(sid, 0.0):
                continue
            mtimes[sid] = sm
            if existing.status != "decision":
                existing.status = _base_status(sm, now)
            existing.event_at = _iso(sm)

    # 최근 활동순 상한 — jsonl 다수 결과를 자른다.
    if max_sessions > 0 and len(states) > max_sessions:

        def _recency(s: SessionSnapshot) -> float:
            try:
                return datetime.fromisoformat(s.event_at.replace("Z", "+00:00")).timestamp()
            except (ValueError, AttributeError):
                return 0.0

        states = sorted(states, key=_recency, reverse=True)[:max_sessions]
    return states


# ---------------------------------------------------------------------------
# Collector — collector_common.CollectorEngine 상속
# ---------------------------------------------------------------------------


class ClaudeCodeCollector(CollectorEngine):
    """scan_claude 결과를 diff해 events/batch로 emit한다."""

    tool = "claude"
    client_name = "claude-code"
    provider_family = "anthropic"
    surface = "claude-code"
    evidence = "claude-code"
    event_prefix = "claude-"
    session_cls = SessionSnapshot
    adapter_cls = ClaudeCodeAdapter

    def _scan_sessions(self, now: float) -> list[SessionSnapshot]:
        return scan_claude(self.data_dir, now, max_sessions=self.max_sessions)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    env_file = os.environ.get("AGENTCENTER_CLAUDE_CONNECTOR_ENV")
    if env_file:
        load_env_file(Path(env_file))
    base_url = os.environ.get("AGENTCENTER_BASE_URL", "").strip()
    token = os.environ.get("AGENTCENTER_CONNECTOR_TOKEN", "").strip()
    if not base_url or not token:
        logger.error("AGENTCENTER_BASE_URL and AGENTCENTER_CONNECTOR_TOKEN are required")
        return 2
    data_dir = Path(os.environ.get("CLAUDE_PROJECTS_DIR") or (Path.home() / ".claude" / "projects"))
    state_path = Path(
        os.environ.get("CLAUDE_STATE_PATH")
        or (Path.home() / ".agentcenter-claude-collector" / "state.json")
    )
    lock_fh = acquire_instance_lock(state_path.with_name(state_path.name + ".lock"), "claude")
    if lock_fh is None:
        return 3
    collector = ClaudeCodeCollector(
        base_url=base_url,
        token=token,
        data_dir=data_dir,
        state_path=state_path,
        poll_seconds=_env_float("CLAUDE_POLL_SECONDS", 30.0),
        heartbeat_seconds=_env_float("CLAUDE_HEARTBEAT_SECONDS", 60.0),
        max_sessions=_env_int("CLAUDE_MAX_SESSIONS", 50),
    )
    collector.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
