"""Devin CLI → agentcenter 이벤트 수집기.

workmateboard `bridge_devin.py` + `agent_bridge.py`(Bridge diff/push)의
의미론을 agentcenter 수집 계약(POST /api/v1/events/batch,
POST /api/v1/heartbeats)으로 포팅한 독립 실행형 커넥터다.

수집 원천: ``DEVIN_DATA_DIR``(기본 ~/.local/share/devin/cli) 아래
``transcripts/*.json``(ATIF) + ``session_locks/<stem>.lock`` +
``sessions.db``(읽기 전용). emits:

- session_started / session_ended — agent_session 수명주기
- run_state_changed — status ∈ running|waiting_input|idle
  (Devin 세션은 재개 가능하므로 completed/failed/cancelled 종결 상태를
  절대 emit하지 않는다)
- usage_reported — 세션별 누적 토큰이 증가했을 때 델타만 전송

실행::

    uv run python connector/devin_collector.py
    # 또는
    python -m connector.devin_collector

필요 env: AGENTCENTER_BASE_URL, AGENTCENTER_CONNECTOR_TOKEN.
선택 env: DEVIN_DATA_DIR, DEVIN_POLL_SECONDS, DEVIN_STATE_PATH,
DEVIN_MAX_SESSIONS, DEVIN_HEARTBEAT_SECONDS.

로그에는 토큰·프롬프트·페이로드 원문을 남기지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import signal
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    # `python connector/devin_collector.py` 직접 실행 대비 — 리포 루트를
    # sys.path에 추가해 `connector.adapters` 임포트를 가능하게 한다.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connector.adapters.devin import DevinAdapter

logger = logging.getLogger("agentcenter.devin_collector")

# ---------------------------------------------------------------------------
# 상수 — bridge_common.py / bridge_devin.py에서 포팅
# ---------------------------------------------------------------------------

IDLE_SECONDS = 45.0
ENDED_SECONDS = 600.0
SUBAGENT_BUSY_SECONDS = 180.0
HTTP_TIMEOUT = 10.0

# ATIF transcript는 단일 JSON — head/tail 부분 파싱이 불가하므로
# 비정상적으로 큰 파일은 로드 자체를 포기한다(스캔 지연·메모리 보호).
_DEVIN_MAX_TRANSCRIPT_BYTES = 32 * 1024 * 1024

_DECISION_TOOLS = frozenset({"ask_user_question", "request_user_input"})

# 스캔 상태(working|decision|rest) → 서버 run status.
# 종결 상태는 의도적으로 매핑하지 않는다 — Devin 세션은 재개된다.
_RUN_STATUS = {
    "working": "running",
    "decision": "waiting_input",
    "rest": "idle",
}

_lock_warned = False


# ---------------------------------------------------------------------------
# 공통 헬퍼 (bridge_common.py 포팅)
# ---------------------------------------------------------------------------


def _clip(text: str | None, limit: int) -> str:
    if not text:
        return ""
    return " ".join(text.split())[:limit].strip()


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + f".{int((ts % 1) * 1000):03d}Z"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _alive(mtime: float, now: float) -> bool:
    """ENDED_SECONDS 이내 파일만 세션으로 취급."""
    return 0.0 < mtime and (now - mtime) <= ENDED_SECONDS


def _base_status(mtime: float, now: float) -> str:
    return "working" if (now - mtime) < IDLE_SECONDS else "rest"


def _is_decision_tool(name: str) -> bool:
    return name.rsplit(".", 1)[-1].lower() in _DECISION_TOOLS


def _usage_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def run_status_for(scan_status: str) -> str:
    """스캔 상태 → 서버 run status. 미지는 'unknown'(비종결)."""
    return _RUN_STATUS.get(scan_status, "unknown")


# ---------------------------------------------------------------------------
# 스캔 — bridge_devin.py 포팅 (SessionState → DevinSessionState)
# ---------------------------------------------------------------------------


@dataclass
class DevinSessionState:
    """스캔 1회 결과 — 세션 1개의 관측 스냅샷."""

    session_key: str
    title: str = ""
    status: str = "rest"  # working | decision | rest
    doing: str = ""
    model: str = ""  # transcript model_name → response_model
    requested_model: str = ""  # sessions.db model slug
    tokens_in: int | None = None  # 누적 입력 토큰 (metrics 없으면 None)
    tokens_out: int | None = None
    requests: int | None = None
    tool_calls: int | None = None
    event_at: str = ""  # ISO timestamp (파일 mtime/last_activity_at 기준)
    project: str = ""
    path: str = ""


def _devin_step_scan(steps: list[Any]) -> dict[str, Any]:
    """ATIF steps → title/doing/decision/model/토큰·요청·도구 집계.

    metrics는 step별 비누적 값이라 합산한다. saw_metrics가 없으면
    tokens/requests는 None(미수집)으로 둔다 — 0과 구분하기 위함."""
    title = ""
    doing = ""
    pending_tool = ""
    model = ""
    tokens_in = tokens_out = 0
    requests = 0
    tool_calls = 0
    saw_metrics = False
    for s in steps:
        if not isinstance(s, dict):
            continue
        src = s.get("source")
        msg = s.get("message") if isinstance(s.get("message"), str) else ""
        if src == "user" and not title:
            title = _clip(msg, 60)
        if src == "agent":
            mn = s.get("model_name")
            if isinstance(mn, str) and mn:
                model = mn
            mt = s.get("metrics")
            if isinstance(mt, dict):
                saw_metrics = True
                requests += 1
                tokens_in += _usage_int(mt.get("prompt_tokens")) or 0
                tokens_out += _usage_int(mt.get("completion_tokens")) or 0
            calls = s.get("tool_calls")
            observation = s.get("observation")
            # 빈 dict/list는 결과 없음과 동일하게 취급
            has_result = observation is not None and observation not in ("", {}, [])
            if isinstance(calls, list):
                tool_calls += len(calls)
            if isinstance(calls, list) and calls and not has_result:
                # step에 tool call이 여러 개면 decision 도구가 먼저 와도 잡는다
                fns = [str(c.get("function_name") or "tool") for c in calls if isinstance(c, dict)]
                pending_tool = next(
                    (f for f in fns if _is_decision_tool(f)),
                    fns[0] if fns else "tool",
                )
            else:
                pending_tool = ""
            doing = _clip(msg, 80) or doing
    return {
        "title": title,
        "doing": doing,
        "pending_tool": pending_tool,
        "decision": _is_decision_tool(pending_tool),
        "model": model,
        "tokens_in": tokens_in if saw_metrics else None,
        "tokens_out": tokens_out if saw_metrics else None,
        "requests": requests if saw_metrics else None,
        "tool_calls": tool_calls or None,
    }


def _devin_transcript_enrich(path: Path, state: DevinSessionState) -> None:
    """sessions.db 활성 세션의 transcript에서 model/토큰/요청/도구를 채운다.

    Devin CLI는 transcript를 버퍼링해 mtime이 오래돼도 sessions.db상
    active일 수 있다 — 그런 세션은 transcript 스캔에서 빠지므로 여기서
    보강한다. 이미 값이 있는 필드는 덮지 않는다."""
    try:
        if not path.is_file() or path.stat().st_size > _DEVIN_MAX_TRANSCRIPT_BYTES:
            return
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return
    steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, list):
        return
    scan = _devin_step_scan(steps)
    if state.tokens_in is None and scan["tokens_in"] is not None:
        state.tokens_in = scan["tokens_in"]
        state.tokens_out = scan["tokens_out"]
        state.requests = scan["requests"]
    if not state.model and scan["model"]:
        state.model = scan["model"]
    if state.tool_calls is None and scan["tool_calls"] is not None:
        state.tool_calls = scan["tool_calls"]
    if not state.title and scan["title"]:
        state.title = scan["title"]
    if not state.doing and scan["doing"]:
        state.doing = scan["doing"]


def _devin_subagent_titles(
    con: sqlite3.Connection, session_ids: list[str]
) -> dict[str, dict[str, str]]:
    """sessions.db에서 session_id -> {agent_id: title} 맵을 만든다.

    subagent_heads에는 제목이 없으므로, message_nodes의 spawn 결과
    ("subagent started with agent_id=…", tool_call_id 포함)를 tool_call_state의
    rawInput.title과 조인해 복원한다. 테이블/컬럼이 없는 구버전 DB는 빈 맵."""
    out: dict[str, dict[str, str]] = {}
    if not session_ids:
        return out
    # 세션별 개별 쿼리(N+1) 대신 IN 절 단일 쿼리 + LIMIT.
    sids = list(dict.fromkeys(session_ids))[:500]
    try:
        ph = ",".join("?" * len(sids))
        rows = con.execute(
            "SELECT session_id, chat_message FROM message_nodes"  # noqa: S608 - placeholder만 생성, 값은 바인딩
            f" WHERE session_id IN ({ph})"
            " AND chat_message LIKE '%subagent started with agent_id=%'"
            " LIMIT 2000",
            tuple(sids),
        ).fetchall()
    except sqlite3.Error:
        return out
    pending: list[tuple[str, str, str]] = []  # (session_id, agent_id, tool_call_id)
    for sid, msg in rows:
        if not isinstance(msg, str):
            continue
        m = re.search(r"subagent started with agent_id=([0-9a-f]{8})", msg)
        t = re.search(r'"tool_call_id"\s*:\s*"(call_[^"]+)"', msg)
        if m and t:
            pending.append((sid, m.group(1), t.group(1)))
    if not pending:
        return out
    pair_sids = sorted({str(s) for s, _, _ in pending})
    call_ids = sorted({c for _, _, c in pending})
    lookup: dict[tuple[str, str], Any] = {}
    try:
        ph_s = ",".join("?" * len(pair_sids))
        ph_c = ",".join("?" * len(call_ids))
        tc_rows = con.execute(
            "SELECT session_id, tool_call_id, tool_call_json FROM tool_call_state"  # noqa: S608 - placeholder만 생성, 값은 바인딩
            f" WHERE session_id IN ({ph_s}) AND tool_call_id IN ({ph_c})"
            " LIMIT 2000",
            tuple(pair_sids) + tuple(call_ids),
        ).fetchall()
        for s, c, j in tc_rows:
            lookup[(str(s), str(c))] = j
    except sqlite3.Error:
        pass
    for sid, agent_id, call_id in pending:
        title = ""
        raw = lookup.get((str(sid), call_id))
        if raw:
            try:
                tj = json.loads(raw)
                title = str((tj.get("rawInput") or {}).get("title") or "")
            except (json.JSONDecodeError, AttributeError, TypeError):
                title = ""
        out.setdefault(str(sid), {})[agent_id] = _clip(title, 60)
    return out


def scan_devin(root: Path, now: float, *, max_sessions: int = 50) -> list[DevinSessionState]:
    """root = ~/.local/share/devin/cli 디렉터리.

    transcripts/*.json (ATIF) + session_locks/<stem>.lock 존재 여부로
    활성 세션을 판별한다. lock이 없는 transcript는 ended이므로 반환하지
    않는다(수집기가 이전 스캔 대비 사라진 세션을 session_ended로 보낸다).

    session_locks/ 디렉터리 자체가 없으면 lock 기능을 지원하지 않는
    버전으로 간주한다 — 이 경우 transcript를 전부 활성으로 처리하면
    종료된 세션이 계속 살아있는 것처럼 보이므로, transcript는 수집하지
    않는다(ended로 수렴). sessions.db 기반 세션은 영향 없음."""
    global _lock_warned
    states: list[DevinSessionState] = []
    tdir = root / "transcripts"
    ldir = root / "session_locks"
    mtimes: dict[str, float] = {}  # session_key → 가장 최신 활동 시각
    if not tdir.is_dir():
        return states
    lock_supported = ldir.is_dir()
    if not lock_supported and not _lock_warned:
        _lock_warned = True
        logger.info(
            "devin session_locks dir missing at %s — transcripts treated as ended",
            ldir,
        )
    for path in sorted(tdir.glob("*.json")):
        if not path.is_file():
            continue
        mtime = _mtime(path)
        if not _alive(mtime, now):
            continue
        if not lock_supported or not (ldir / f"{path.stem}.lock").exists():
            continue
        try:
            if path.stat().st_size > _DEVIN_MAX_TRANSCRIPT_BYTES:
                logger.warning(
                    "devin transcript too large (%d bytes > %d), skipping %s",
                    path.stat().st_size,
                    _DEVIN_MAX_TRANSCRIPT_BYTES,
                    path,
                )
                continue
        except OSError:
            continue
        mtimes[path.stem] = mtime
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError) as e:
            logger.debug("devin transcript parse failed %s: %s", path, e)
            continue
        steps = data.get("steps") if isinstance(data, dict) else None
        if not isinstance(steps, list):
            continue

        scan = _devin_step_scan(steps)
        states.append(
            DevinSessionState(
                session_key=path.stem,
                project="",
                title=scan["title"],
                status="decision" if scan["decision"] else _base_status(mtime, now),
                doing=scan["doing"] or scan["pending_tool"],
                model=scan["model"],
                tokens_in=scan["tokens_in"],
                tokens_out=scan["tokens_out"],
                requests=scan["requests"],
                tool_calls=scan["tool_calls"],
                event_at=_iso(mtime),
                path=str(path),
            )
        )

    # sessions.db — Devin 데스크톱/클라우드 세션 목록. transcript가 없어도
    # 최근 활동이 있는 세션을 잡고, transcript가 있으면 project/title을 채운다.
    by_key = {s.session_key: s for s in states}
    db_path = root / "sessions.db"
    sub_heads: list[tuple[Any, ...]] = []
    sub_titles: dict[str, dict[str, str]] = {}
    rows: list[tuple[Any, ...]] = []
    if db_path.is_file():
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
            try:
                tables = {
                    r[0]
                    for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "sessions" in tables:
                    cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)").fetchall()}
                    if "model" in cols:
                        rows = con.execute(
                            "SELECT id, title, working_directory,"
                            " last_activity_at, model"
                            " FROM sessions WHERE hidden = 0"
                            " ORDER BY last_activity_at DESC LIMIT ?",
                            (max_sessions,),
                        ).fetchall()
                    else:
                        rows = con.execute(
                            "SELECT id, title, working_directory,"
                            " last_activity_at, ''"
                            " FROM sessions WHERE hidden = 0"
                            " ORDER BY last_activity_at DESC LIMIT ?",
                            (max_sessions,),
                        ).fetchall()
                if "subagent_heads" in tables:
                    sub_heads = con.execute(
                        "SELECT session_id, agent_id, updated_at FROM subagent_heads"
                    ).fetchall()
                    head_sids = sorted({str(h[0]) for h in sub_heads if h[0]})
                    if head_sids:
                        sub_titles = _devin_subagent_titles(con, head_sids)
            finally:
                con.close()
        except sqlite3.Error as e:
            logger.debug("devin sessions.db read failed %s: %s", db_path, e)
            rows = []
        for sid, title, wd, activity, db_model in rows:
            if not sid:
                continue
            try:
                act = float(activity or 0)
            except (TypeError, ValueError):
                continue
            if act <= 0 or (now - act) > ENDED_SECONDS:
                continue
            project = Path(wd).name if isinstance(wd, str) and wd else ""
            existing = by_key.get(sid)
            if existing is not None:
                if not existing.project:
                    existing.project = project
                if not existing.title and title:
                    existing.title = _clip(str(title), 60)
                if not existing.requested_model and isinstance(db_model, str):
                    existing.requested_model = db_model
                # sessions.db last_activity_at 이 transcript mtime 보다 최신이면
                # recency를 끌어올린다 — 긴 도구 실행 중 transcript가 멈춰도
                # working이 유지되도록 (decision 상태는 더 강한 신호라 유지)
                if act > mtimes.get(sid, 0.0):
                    mtimes[sid] = act
                    if existing.status != "decision":
                        existing.status = _base_status(act, now)
                    existing.event_at = _iso(act)
                # transcript가 신선하지 않아 스캔에서 빠졌어도 metrics는 보강
                if existing.tokens_in is None or not existing.model:
                    _devin_transcript_enrich(tdir / f"{sid}.json", existing)
                continue
            st = DevinSessionState(
                session_key=sid,
                project=project,
                title=_clip(str(title or ""), 60),
                status=_base_status(act, now),
                event_at=_iso(act),
                requested_model=db_model if isinstance(db_model, str) else "",
                path=str(db_path),
            )
            _devin_transcript_enrich(tdir / f"{sid}.json", st)
            states.append(st)
            by_key[sid] = st

    # subagent_heads — 백그라운드 서브에이전트를 가상 세션으로 노출하고,
    # 활동 중인 서브에이전트가 있으면 부모 세션을 working으로 승격한다.
    # session_key는 "<session>:sub:<agent_id>" — path param 안전 문자만 사용.
    active_by_parent: dict[str, int] = {}
    emitted: set[str] = set()
    for h in sub_heads:
        sid, agent_id, upd = h[0], h[1], h[2]
        if not sid or not agent_id:
            continue
        try:
            upd_f = float(upd or 0)
        except (TypeError, ValueError):
            continue
        if upd_f <= 0 or (now - upd_f) > ENDED_SECONDS:
            continue
        parent = by_key.get(str(sid))
        if parent is None:
            continue
        busy = (now - upd_f) <= SUBAGENT_BUSY_SECONDS
        if busy:
            active_by_parent[str(sid)] = active_by_parent.get(str(sid), 0) + 1
        vkey = f"{sid}:sub:{agent_id}"
        if vkey in emitted:
            continue
        emitted.add(vkey)
        states.append(
            DevinSessionState(
                session_key=vkey,
                project=parent.project,
                title=(sub_titles.get(str(sid)) or {}).get(str(agent_id), "")
                or f"subagent {agent_id}",
                status="working" if busy else "rest",
                event_at=_iso(upd_f),
                path=str(db_path),
            )
        )
    for sid, n in active_by_parent.items():
        parent = by_key.get(sid)
        if parent is not None and parent.status == "rest":
            parent.status = "working"
            parent.doing = _clip(f"{parent.doing} · sub×{n}" if parent.doing else f"sub×{n}", 80)

    # 최근 활동순 상한 — transcripts 다수 + sessions.db 합산 결과를 자른다.
    if max_sessions > 0 and len(states) > max_sessions:

        def _recency(s: DevinSessionState) -> float:
            try:
                return datetime.fromisoformat(s.event_at.replace("Z", "+00:00")).timestamp()
            except (ValueError, AttributeError):
                return 0.0

        states = sorted(states, key=_recency, reverse=True)[:max_sessions]
    return states


# ---------------------------------------------------------------------------
# 영속 상태 — 세션별 seq/토탈/마지막 시그니처 (Bridge._last/_last_push/
# _ended_sent에 대응)
# ---------------------------------------------------------------------------

_ENDED_KEEP_SECONDS = 30 * 24 * 3600.0  # ended 항목은 델타 기준 유지를 위해 보존
_STATE_VERSION = 1


@dataclass
class SessionTrack:
    """세션별 영속 추적 상태."""

    seq: int = 0  # 이 세션의 다음 source_sequence
    last_push: float = 0.0
    sig: str = ""  # 마지막 emit 시그니처 (status|doing|title|project|model)
    ended: bool = False
    # 마지막으로 관측/emit된 누적값 — usage_reported 델타 계산 기준
    tokens_in: int | None = None
    tokens_out: int | None = None
    requests: int | None = None
    tool_calls: int | None = None
    # ended 이벤트 재구성용 마지막 스냅샷
    title: str = ""
    status: str = ""
    doing: str = ""
    project: str = ""
    model: str = ""
    requested_model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "last_push": self.last_push,
            "sig": self.sig,
            "ended": self.ended,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "requests": self.requests,
            "tool_calls": self.tool_calls,
            "title": self.title,
            "status": self.status,
            "doing": self.doing,
            "project": self.project,
            "model": self.model,
            "requested_model": self.requested_model,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> SessionTrack:
        def _i(v: Any) -> int | None:
            return v if isinstance(v, int) and not isinstance(v, bool) else None

        return SessionTrack(
            seq=_i(d.get("seq")) or 0,
            last_push=float(d.get("last_push") or 0.0),
            sig=str(d.get("sig") or ""),
            ended=bool(d.get("ended")),
            tokens_in=_i(d.get("tokens_in")),
            tokens_out=_i(d.get("tokens_out")),
            requests=_i(d.get("requests")),
            tool_calls=_i(d.get("tool_calls")),
            title=str(d.get("title") or ""),
            status=str(d.get("status") or ""),
            doing=str(d.get("doing") or ""),
            project=str(d.get("project") or ""),
            model=str(d.get("model") or ""),
            requested_model=str(d.get("requested_model") or ""),
        )


@dataclass
class CollectorState:
    sessions: dict[str, SessionTrack] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": _STATE_VERSION,
            "sessions": {k: v.to_dict() for k, v in self.sessions.items()},
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> CollectorState:
        st = CollectorState()
        raw = d.get("sessions") if isinstance(d, dict) else None
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, dict):
                    st.sessions[str(k)] = SessionTrack.from_dict(v)
        return st


def load_state(path: Path) -> CollectorState:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return CollectorState()
    return CollectorState.from_dict(data if isinstance(data, dict) else {})


def save_state(path: Path, state: CollectorState, *, now: float) -> None:
    """tmp+rename 원자적 저장. ended 장기 항목은 프루닝한다."""
    # ended 세션은 재등장 시 seq/델타 기준이 필요해 보존하되, 너무 오래된
    # 것은 버린다 — 재등장하면 새 세션처럼 session_started부터 다시 시작.
    cutoff = now - _ENDED_KEEP_SECONDS
    state.sessions = {
        k: v for k, v in state.sessions.items() if not v.ended or v.last_push >= cutoff
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    # pid 포함 tmp명 — 동시 실행 인스턴스가 서로의 임시 파일을 rename으로
    # 훔치거나 혼합 JSON을 쓰는 것을 막는다(인스턴스 락과 이중 방어).
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state.to_dict(), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _signature(state: DevinSessionState) -> str:
    """변경 감지용 시그니처 — 토큰/시각은 제외(usage/heartbeat이 담당)."""
    return "|".join(
        [
            state.status,
            state.doing,
            state.title,
            state.project,
            state.model,
            state.requested_model,
        ]
    )


def _event_id(session_key: str, etype: str, status: str, seq: int, tag: str) -> str:
    """결정적 이벤트 id — 내용 태그를 포함해 "같은 seq + 다른 payload"가
    서버 conflict가 아닌 신규 이벤트로 수용되게 한다. 동일 내용 재전송은
    동일 id+동일 payload라 duplicate로 판정된다."""
    raw = f"{session_key}|{etype}|{status}|{seq}|{tag}"
    # sha1은 보안 용도가 아니라 결정적 dedupe id 생성 — 충돌 저항이면 충분.
    return "devin-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:32]  # noqa: S324


# ---------------------------------------------------------------------------
# HTTP — urllib stdlib, 타임아웃 10s, 네트워크 오류 지수 백오프 재시도
# ---------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """리디렉션 거부 — urllib 기본 핸들러는 301/302/303에서 Authorization
    헤더를 새 호스트로 그대로 전달해 Bearer token이 유출될 수 있다.
    AgentCenter API는 리디렉션을 반환하지 않으므로 3xx는 오류로 처리한다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN202
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirect)

# 응답 본문 상한 — 서버가 계속 데이터를 흘려도 read()가 무기한 블록되지
# 않도록 총량을 제한한다(초과 시 잘린 본문은 JSON 파싱 실패로 수렴).
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class CollectorHTTP:
    """events/batch + heartbeats POST 클라이언트."""

    def __init__(self, base_url: str, token: str, *, timeout: float = HTTP_TIMEOUT):
        base = base_url.rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise ValueError("AGENTCENTER_BASE_URL must be http(s)")
        self.base_url = base
        self._token = token
        self._timeout = timeout

    def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> tuple[int, bytes]:
        """POST JSON 1회 — (status, body). 네트워크 오류는 호출자에게 전파."""
        url = f"{self.base_url}{path}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "User-Agent": "agentcenter-devin-collector/0.1",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        # noqa: S310 — base_url은 운영자가 지정한 커넥터 엔드포인트이며
        # http/https 스킴만 허용한다(__init__에서 검증).
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)  # noqa: S310
        try:
            with _NO_REDIRECT_OPENER.open(req, timeout=self._timeout) as resp:  # noqa: S310
                return resp.status, resp.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as e:
            raw = b""
            try:
                raw = e.read(_MAX_RESPONSE_BYTES + 1) if e.fp else b""
            except Exception as read_err:
                logger.debug("error body read failed: %s", read_err)
            return e.code, raw

    def post_batch(self, events: list[dict[str, Any]]) -> dict[str, Any] | None:
        """POST /api/v1/events/batch — 결과 dict 또는 None(전송 실패).

        재시도 시 새 Idempotency-Key를 쓰지만 이벤트 id는 동일하므로
        서버 측 이벤트 dedupe가 중복 수용을 보장한다."""
        payload = {"events": events}
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                status, raw = self._post_json(
                    "/api/v1/events/batch",
                    payload,
                    idempotency_key=uuid.uuid4().hex,
                )
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last_err = e
                logger.warning("events/batch network error (attempt %d/3): %s", attempt + 1, e)
                time.sleep(min(2.0**attempt, 8.0))
                continue
            if status == 200:
                if len(raw) > _MAX_RESPONSE_BYTES:
                    logger.warning("events/batch response exceeds %d bytes", _MAX_RESPONSE_BYTES)
                    return None
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except (UnicodeDecodeError, json.JSONDecodeError):
                    logger.warning("events/batch returned non-JSON 200")
                    return None
                return data if isinstance(data, dict) else {"results": []}
            if 500 <= status < 600 or status == 429:
                logger.warning("events/batch HTTP %d (attempt %d/3)", status, attempt + 1)
                time.sleep(min(2.0**attempt, 8.0))
                continue
            # 4xx — 재시도 무의미. 본문은 로깅하지 않는다(내용물 불명).
            logger.warning("events/batch HTTP %d — batch rejected", status)
            return None
        logger.warning("events/batch failed after retries: %s", last_err)
        return None

    def post_heartbeat(self) -> bool:
        """POST /api/v1/heartbeats — 성공 여부."""
        try:
            status, _ = self._post_json("/api/v1/heartbeats", {})
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            logger.warning("heartbeats network error: %s", e)
            return False
        if not (200 <= status < 300):
            logger.warning("heartbeats HTTP %d", status)
            return False
        return True


# ---------------------------------------------------------------------------
# Collector — Bridge.push 의미론을 이벤트 배치로 포팅
# ---------------------------------------------------------------------------


class DevinCollector:
    """scan_devin 결과를 diff해 events/batch로 emit한다.

    - 변경(상태/doing/title/project/model) 또는 heartbeat 주기마다
      run_state_changed emit.
    - 세션 소멸 시 session_ended를 1회 emit 후 추적 중단(토탈은 ended
      기준선으로 보존). 재등장 시 ended 추적을 리셋하고 session_started부터
      다시 시작한다.
    - usage_reported는 누적 토큰이 마지막 emit 대비 증가했을 때만,
      델타 값으로 emit한다.

    POST 실패 시 사이클 중간 상태(seq 증가·스냅샷·ended 플래그)를 전부
    롤백한다 — 다음 사이클이 동일 seq로 이벤트를 재생성하므로 이벤트 id도
    동일해 서버에서 duplicate로 판정된다(conflict 아님)."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        data_dir: Path,
        state_path: Path,
        poll_seconds: float = 30.0,
        heartbeat_seconds: float = 60.0,
        max_sessions: int = 50,
        adapter: DevinAdapter | None = None,
        http: CollectorHTTP | None = None,
        clock: Any = time.time,
    ) -> None:
        self.data_dir = data_dir
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.max_sessions = max_sessions
        self.adapter = adapter or DevinAdapter()
        self.http = http or CollectorHTTP(base_url, token)
        self._clock = clock
        self.state = load_state(state_path)
        self._state_path = state_path
        self._last_heartbeat = 0.0
        # 사이클 단위 임시 상태 — __init__에서 초기화하고 cycle 시작 시 리셋.
        self._pending: dict[str, dict[str, Any]] = {}
        self._backup: dict[str, tuple[int, bool]] = {}
        self._ended_keys: set[str] = set()

    # -- 세션 트랙 접근 ---------------------------------------------------

    def _track(self, key: str) -> SessionTrack:
        """세션 트랙 조회/생성. 첫 접근 시 (seq, ended)를 백업해 롤백에 쓴다."""
        tr = self.state.sessions.get(key)
        if tr is None:
            tr = SessionTrack()
            self.state.sessions[key] = tr
        if key not in self._backup:
            self._backup[key] = (tr.seq, tr.ended)
        return tr

    def _alloc_seq(self, key: str) -> int:
        tr = self._track(key)
        tr.seq += 1
        return tr.seq

    # -- 레코드 생성 -------------------------------------------------------

    def _record(
        self,
        state: DevinSessionState,
        *,
        kind: str,
        occurred_at: str,
        status: str = "",
        usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """세션 상태 → 입력 레코드. seq는 emit 성공 시에만 커밋된다."""
        key = state.session_key
        seq = self._alloc_seq(key)
        # 내용 태그 — 상태 이벤트는 signature, usage는 토큰 델타 내용.
        # seq 롤백 후 내용이 바뀐 재emit이 conflict로 유실되지 않게 한다.
        if usage is not None:
            tag = "u:" + json.dumps(usage, sort_keys=True, separators=(",", ":"))
        else:
            tag = _signature(state)
        record: dict[str, Any] = {
            "id": _event_id(key, kind, status, seq, tag),
            "kind": kind,
            "occurred_at": occurred_at,
            "session_id": key,
            "run_id": key,
            "source_sequence": seq,
            "title": _clip(state.title, 60),
            "doing": _clip(state.doing, 80),
            "project": state.project,
            "response_model": state.model or None,
            "requested_model": state.requested_model or None,
            "provider_family": "cognition",
            "surface": "devin-cli",
            "evidence": "devin-cli",
        }
        if status:
            record["status"] = status
        if usage is not None:
            record["usage"] = usage
        return record

    # -- 사이클 -----------------------------------------------------------

    def cycle(self) -> dict[str, int]:
        """스캔 → diff → 배치 emit 1회. 반환: 카운트 dict."""
        now = self._clock()
        counts = {
            "sessions": 0,
            "emitted": 0,
            "ended": 0,
            "usage": 0,
            "accepted": 0,
            "rejected": 0,
            "skipped": 0,
        }
        # 사이클 임시 상태 리셋 — 이전 사이클 예외 잔여물이 남지 않게.
        self._pending = {}
        self._backup = {}
        self._ended_keys = set()
        try:
            states = scan_devin(self.data_dir, now, max_sessions=self.max_sessions)
        except Exception as e:  # 스캐너 실패가 루프를 죽이지 않게
            logger.warning("scan_devin failed: %s", e)
            return counts
        counts["sessions"] = len(states)
        current = {s.session_key: s for s in states}

        records: list[tuple[dict[str, Any], str]] = []
        # (record, session_key)

        # 1) 사라진 세션 → session_ended 1회 (Bridge._ended_sent 의미론)
        for key, tr in list(self.state.sessions.items()):
            if key in current or tr.ended:
                continue
            pseudo = DevinSessionState(
                session_key=key,
                title=tr.title,
                status=tr.status or "rest",
                model=tr.model,
                requested_model=tr.requested_model,
                project=tr.project,
                event_at=_iso(now),
            )
            records.append(
                (
                    self._record(pseudo, kind="session_ended", occurred_at=_now_iso()),
                    key,
                )
            )
            self._ended_keys.add(key)
            counts["ended"] += 1

        # 2) 현재 세션 diff — emit이 1건이라도 있는 세션만 스냅샷 보류
        for key, st in current.items():
            tr = self._track(key)
            reappeared = tr.ended
            is_new = tr.seq == 0 or reappeared
            sig = _signature(st)
            changed = is_new or tr.sig != sig
            heartbeat_due = (now - tr.last_push) >= self.heartbeat_seconds
            touched = False

            if is_new:
                records.append(
                    (
                        self._record(
                            st,
                            kind="session_started",
                            occurred_at=st.event_at or _now_iso(),
                        ),
                        key,
                    )
                )
                touched = True
            if changed or heartbeat_due:
                records.append(
                    (
                        self._record(
                            st,
                            kind="run_state_changed",
                            occurred_at=st.event_at or _now_iso(),
                            status=run_status_for(st.status),
                        ),
                        key,
                    )
                )
                counts["emitted"] += 1
                touched = True
            else:
                counts["skipped"] += 1

            # usage_reported — 누적 토큰 증가 시 델타만
            if st.tokens_in is not None and st.tokens_out is not None:
                prev_in = tr.tokens_in if tr.tokens_in is not None else 0
                prev_out = tr.tokens_out if tr.tokens_out is not None else 0
                cur_in = st.tokens_in or 0
                cur_out = st.tokens_out or 0
                if cur_in > prev_in or cur_out > prev_out:
                    usage: dict[str, Any] = {}
                    if cur_in > prev_in:
                        usage["input_tokens"] = cur_in - prev_in
                    if cur_out > prev_out:
                        usage["output_tokens"] = cur_out - prev_out
                    if (
                        st.requests is not None
                        and tr.requests is not None
                        and st.requests > tr.requests
                    ):
                        usage["requests"] = st.requests - tr.requests
                    if (
                        st.tool_calls is not None
                        and tr.tool_calls is not None
                        and st.tool_calls > tr.tool_calls
                    ):
                        usage["tool_calls"] = st.tool_calls - tr.tool_calls
                    records.append(
                        (
                            self._record(
                                st,
                                kind="usage_reported",
                                occurred_at=_now_iso(),
                                usage=usage,
                            ),
                            key,
                        )
                    )
                    counts["usage"] += 1
                    touched = True

            if touched:
                self._pending[key] = {
                    "last_push": now,
                    "sig": sig,
                    "ended": False,  # 재등장 세션의 ended 추적 리셋
                    "tokens_in": st.tokens_in,
                    "tokens_out": st.tokens_out,
                    "requests": st.requests,
                    "tool_calls": st.tool_calls,
                    "title": st.title,
                    "status": st.status,
                    "doing": st.doing,
                    "project": st.project,
                    "model": st.model,
                    "requested_model": st.requested_model,
                }

        if not records:
            return counts

        # 3) 배치 emit
        events = [self.adapter.normalize(rec) for rec, _ in records]
        resp = self.http.post_batch(events)
        if resp is None:
            # 전송 실패 — seq/스냅샷/ended 플래그를 롤백해 다음 사이클이
            # 동일 이벤트를 재생성한다(동일 id → 서버 duplicate 안전).
            self._rollback()
            return counts

        results = resp.get("results") if isinstance(resp, dict) else None
        rejected = 0
        if isinstance(results, list):
            for r in results:
                if isinstance(r, dict) and r.get("status") in (
                    "rejected",
                    "conflict",
                    "unresolved",
                ):
                    rejected += 1
                    logger.warning(
                        "event %s status=%s reason=%s",
                        str(r.get("event_id") or "?")[:80],
                        r.get("status"),
                        str(r.get("reason") or "")[:120],
                    )
        counts["accepted"] = len(events) - rejected
        counts["rejected"] = rejected
        logger.info(
            "batch: sessions=%d emitted=%d ended=%d usage=%d accepted=%d rejected=%d skipped=%d",
            counts["sessions"],
            counts["emitted"],
            counts["ended"],
            counts["usage"],
            counts["accepted"],
            counts["rejected"],
            counts["skipped"],
        )

        # 성공 — 보류 스냅샷 커밋 + ended 마킹
        for key, snap in self._pending.items():
            tr = self.state.sessions[key]
            for k, v in snap.items():
                setattr(tr, k, v)
        for key in self._ended_keys:
            ended_tr = self.state.sessions.get(key)
            if ended_tr is not None:
                ended_tr.ended = True
        self._pending = {}
        self._backup = {}
        self._ended_keys = set()
        self._maybe_save()
        return counts

    def _rollback(self) -> None:
        """POST 실패 — 사이클 중 seq/ended 변경을 백업으로 되돌린다."""
        for key, (seq0, ended0) in self._backup.items():
            tr = self.state.sessions.get(key)
            if tr is not None:
                tr.seq = seq0
                tr.ended = ended0
        # 신규 세션 트랙은 백업값 (seq=0, ended=False)으로 복원됐으므로
        # 다음 사이클이 처음부터 다시 emit한다 — 제거 불필요.
        self._pending = {}
        self._backup = {}
        self._ended_keys = set()

    def _maybe_save(self) -> None:
        try:
            save_state(self._state_path, self.state, now=self._clock())
        except OSError as e:
            logger.warning("state save failed: %s", e)

    # -- heartbeat / run -------------------------------------------------

    def maybe_heartbeat(self) -> None:
        now = self._clock()
        if (now - self._last_heartbeat) >= self.heartbeat_seconds:
            if self.http.post_heartbeat():
                self._last_heartbeat = now

    def run(self) -> None:
        logger.info(
            "devin collector starting: base=%s data_dir=%s poll=%ss heartbeat=%ss max_sessions=%d",
            self.http.base_url,
            self.data_dir,
            self.poll_seconds,
            self.heartbeat_seconds,
            self.max_sessions,
        )
        stop = False

        def _sig(_signum: int, _frame: Any) -> None:
            nonlocal stop
            stop = True

        signal.signal(signal.SIGINT, _sig)
        signal.signal(signal.SIGTERM, _sig)
        while not stop:
            try:
                self.cycle()
            except Exception as e:  # 루프는 절대 죽지 않는다
                logger.warning("cycle failed: %s", e)
            self.maybe_heartbeat()
            # poll 간격 sleep — signal은 sleep을 깨운다
            for _ in range(max(1, int(self.poll_seconds))):
                if stop:
                    break
                time.sleep(1)
        self._maybe_save()
        logger.info("devin collector stopped")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("invalid %s=%r — using default %s", name, raw, default)
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("invalid %s=%r — using default %s", name, raw, default)
        return default


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    base_url = os.environ.get("AGENTCENTER_BASE_URL", "").strip()
    token = os.environ.get("AGENTCENTER_CONNECTOR_TOKEN", "").strip()
    if not base_url or not token:
        logger.error("AGENTCENTER_BASE_URL and AGENTCENTER_CONNECTOR_TOKEN are required")
        return 2
    data_dir = Path(
        os.environ.get("DEVIN_DATA_DIR") or (Path.home() / ".local" / "share" / "devin" / "cli")
    )
    state_path = Path(
        os.environ.get("DEVIN_STATE_PATH")
        or (Path.home() / ".local" / "share" / "agentcenter-devin-collector" / "state.json")
    )
    # 단일 인스턴스 보장 — 같은 state 파일을 쓰는 두 수집기가 동시에
    # 돌면 seq/토탈 기준선이 서로를 덮어쓴다. 락은 프로세스 수명 동안 유지.
    lock_path = state_path.with_name(state_path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(lock_path, "a+b")  # noqa: SIM115 — 프로세스 수명 동안 유지
    try:
        import fcntl

        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.error("another devin collector instance holds %s — exiting", lock_path)
            return 3
    except ImportError:
        logger.warning("fcntl unavailable — running without instance lock")
    collector = DevinCollector(
        base_url=base_url,
        token=token,
        data_dir=data_dir,
        state_path=state_path,
        poll_seconds=_env_float("DEVIN_POLL_SECONDS", 30.0),
        heartbeat_seconds=_env_float("DEVIN_HEARTBEAT_SECONDS", 60.0),
        max_sessions=_env_int("DEVIN_MAX_SESSIONS", 50),
    )
    collector.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
