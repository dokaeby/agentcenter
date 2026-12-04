"""Codex CLI → agentcenter 이벤트 수집기.

workmateboard `bridge_codex.py` + `agent_bridge.py`(Bridge diff/push)의
의미론을 agentcenter 수집 계약(POST /api/v1/events/batch,
POST /api/v1/heartbeats)으로 포팅한 독립 실행형 커넥터다.

수집 원천: ``CODEX_SESSIONS_DIR``(기본 ~/.codex/sessions) 아래
``**/*.jsonl`` + ``**/*.jsonl.zst``(rollout, zstd 압축) +
``~/.codex/sqlite/codex.db``의 ``local_thread_catalog``(데스크톱/IDE
스레드 — rollout과 thread_id가 겹치면 rollout 우선). emits:

- session_started / session_ended — agent_session 수명주기
- run_state_changed — status ∈ running|waiting_input|idle
  (미해결 decision tool call이 마지막 신호면 waiting_input,
  task_complete가 마지막 신호면 idle)
- usage_reported — 세션별 누적 토큰이 증가했을 때 델타만 전송
  (token_count의 total_token_usage는 누적값 — 마지막 것을 취한다)

실행::

    uv run python connector/codex_collector.py
    # 또는
    python -m connector.codex_collector

필요 env: AGENTCENTER_BASE_URL, AGENTCENTER_CONNECTOR_TOKEN.
선택 env: CODEX_SESSIONS_DIR, CODEX_STATE_PATH, CODEX_POLL_SECONDS,
CODEX_MAX_SESSIONS, CODEX_HEARTBEAT_SECONDS,
AGENTCENTER_CODEX_CONNECTOR_ENV(env 파일 경로). .zst 압축 rollout은
시스템 ``zstd`` 바이너리가 필요하다(없으면 해당 파일은 건너뛴다).

로그에는 토큰·프롬프트·페이로드 원문을 남기지 않는다.
"""

from __future__ import annotations

import logging
import os
import re
import select
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    # `python connector/codex_collector.py` 직접 실행 대비 — 리포 루트를
    # sys.path에 추가해 `connector.adapters` 임포트를 가능하게 한다.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connector.adapters.codex import CodexAdapter
from connector.collector_common import (
    ENDED_SECONDS,
    CollectorEngine,
    SessionSnapshot,
    TurnSnapshot,
    _alive,
    _base_status,
    _clip,
    _env_float,
    _env_int,
    _is_decision_tool,
    _iso,
    _iter_jsonl,
    _mtime,
    _read_edges,
    _usage_int,
    acquire_instance_lock,
    load_env_file,
)

logger = logging.getLogger("agentcenter.codex_collector")

_CODEX_HEAD_BYTES = 256 * 1024
_CODEX_TAIL_BYTES = 256 * 1024

_CODEX_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


# ---------------------------------------------------------------------------
# 스캔 — bridge_codex.py 포팅
# ---------------------------------------------------------------------------


def _codex_session_key(name: str) -> str:
    m = _CODEX_UUID_RE.search(name)
    return m.group(0) if m else name


# zstd 해제 스트림의 상한 — 비정상적으로 큰/끝없는 스트림이 스캔을
# 무한정 블록하지 않게 벽시계 deadline과 총량 상한을 둔다.
_ZSTD_DEADLINE_SECONDS = 30.0
_ZSTD_MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024


def _zstd_edges(path: Path, head_bytes: int, tail_bytes: int) -> tuple[bytes, bytes]:
    """`zstd -dc` 출력을 앞/뒤 일부만 메모리에 유지하며 스트리밍.

    bufsize=0(unbuffered) + select 대기로 read가 무한 블록하지 않게 하고,
    deadline/총량 상한 초과 시 자식 프로세스를 반드시 kill한다.
    상한 초과 시 지금까지의 head/tail을 반환한다 — tail은 kill 시점까지의
    최신 바이트라 부분적이지만 유효하며, 엔트리 파서가 잘린 첫 라인을
    버리므로 안전하다(세션을 통째로 놓치는 것보다 낫다)."""
    try:
        zstd = shutil.which("zstd")
        if not zstd:
            logger.debug("zstd not found; skip %s", path)
            return b"", b""
        proc = subprocess.Popen(  # noqa: S603 - 고정 argv, 로컬 파일 경로만 전달
            [zstd, "-dc", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
    except OSError as e:
        logger.debug("zstd spawn failed for %s: %s", path, e)
        return b"", b""
    assert proc.stdout is not None
    head = bytearray()
    tail = bytearray()
    head_done = False
    chunk_size = 1024 * 1024
    aborted = False
    deadline = time.monotonic() + _ZSTD_DEADLINE_SECONDS
    total = 0
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or total >= _ZSTD_MAX_DECOMPRESSED_BYTES:
                aborted = True
                break
            try:
                ready = select.select([proc.stdout], [], [], remaining)[0]
            except (OSError, ValueError):
                # select 불가 환경 — 블로킹 read로 진행(총량 상한은 유지).
                ready = [proc.stdout]
            if not ready:
                aborted = True
                break
            chunk = proc.stdout.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if not head_done:
                need = head_bytes - len(head)
                if len(chunk) <= need:
                    head.extend(chunk)
                    continue
                head.extend(chunk[:need])
                chunk = chunk[need:]
                head_done = True
            tail.extend(chunk)
            if len(tail) > tail_bytes:
                del tail[: len(tail) - tail_bytes]
    finally:
        proc.stdout.close()
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if aborted:
        logger.warning(
            "zstd decompress aborted for %s (deadline=%.0fs cap=%dB) — partial edges",
            path,
            _ZSTD_DEADLINE_SECONDS,
            _ZSTD_MAX_DECOMPRESSED_BYTES,
        )
    return bytes(head), bytes(tail)


def _codex_entries(head: bytes, tail: bytes) -> tuple[list[dict], list[dict]]:
    head_entries = list(_iter_jsonl(head))
    if tail:
        tail = tail.split(b"\n", 1)[1] if b"\n" in tail else b""
        return head_entries, list(_iter_jsonl(tail))
    return head_entries, []


def _payload(entry: dict) -> dict:
    p = entry.get("payload")
    return p if isinstance(p, dict) else {}


def _codex_text(payload: dict) -> str:
    content = payload.get("content")
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    if isinstance(content, str):
        return content
    return ""


def _codex_title_entry(entry: dict) -> str:
    if entry.get("type") != "response_item":
        return ""
    p = _payload(entry)
    if p.get("type") == "message" and p.get("role") == "user":
        return _clip(_codex_text(p), 60)
    return ""


def _codex_tokens(entries: Iterable[dict]) -> tuple[int | None, int | None, int | None]:
    """event_msg/token_count의 total_token_usage — 누적값이라 마지막 것을 취한다.

    head+tail을 시간순으로 넘기면 tail의 최신 이벤트가 마지막에 온다."""
    tokens_in = tokens_out = tokens_cached = None
    for e in entries:
        if e.get("type") != "event_msg":
            continue
        p = _payload(e)
        if p.get("type") != "token_count":
            continue
        info = p.get("info")
        total = info.get("total_token_usage") if isinstance(info, dict) else None
        if not isinstance(total, dict):
            continue
        i = _usage_int(total.get("input_tokens"))
        o = _usage_int(total.get("output_tokens"))
        cached = _usage_int(total.get("cached_input_tokens"))
        if i is not None:
            tokens_in = i
        if o is not None:
            tokens_out = o
        if cached is not None:
            tokens_cached = cached
    return tokens_in, tokens_out, tokens_cached


def _scan_rollout(
    path: Path, now: float, *, check_alive: bool = True
) -> tuple[SessionSnapshot | None, float]:
    """rollout jsonl/.zst 1개를 파싱해 (snapshot|None, mtime) 반환.

    None은 스킵 대상(생존 창 밖·AgentCenter probe·판독 불가)이다.
    check_alive=False면 catalog 조인용으로 mtime과 무관하게 파싱한다."""
    mtime = _mtime(path)
    if check_alive and not _alive(mtime, now):
        return None, mtime
    if path.name.endswith(".zst"):
        head, tail = _zstd_edges(path, _CODEX_HEAD_BYTES, _CODEX_TAIL_BYTES)
    else:
        head, tail = _read_edges(path, _CODEX_HEAD_BYTES, _CODEX_TAIL_BYTES)
    head_entries, tail_entries = _codex_entries(head, tail)
    # claude와 동일 — head+tail 모두 사용해 중간 구간 엔트리 누락 방지.
    entries = head_entries + tail_entries

    project = ""
    title = ""
    model = ""
    requested_model = ""
    is_agentcenter_probe = any(
        _codex_title_entry(entry).startswith("AgentCenter demo health check.")
        for entry in head_entries + tail_entries
    )
    for e in head_entries:
        p = _payload(e)
        if e.get("type") == "session_meta":
            cwd = p.get("cwd")
            if isinstance(cwd, str) and cwd:
                project = Path(cwd).name
        # 모델은 turn_context/world_state/session_meta 어느 엔트리에든 올 수 있다
        for container in (p, p.get("state") if isinstance(p.get("state"), dict) else {}):
            mv = container.get("model") if isinstance(container, dict) else None
            if isinstance(mv, str) and mv:
                model = mv
        candidate_title = _codex_title_entry(e)
        if not title:
            title = candidate_title
    if is_agentcenter_probe:
        # App Server 전용 점검 수집기가 같은 턴의 사용량을 보고한다.
        # 파일 수집기가 다시 투영하면 별도 Run으로 이중 집계된다.
        return None, mtime
    if not project:
        # sessions/YYYY/MM/DD 구조 — 날짜 디렉터리를 건너뛰고
        # 프로젝트명에 가까운 조상을 사용 (없으면 "")
        for anc in path.parents:
            n = anc.name
            if not n or n.startswith(".") or n == "sessions":
                break
            if re.fullmatch(r"\d{4}|\d{2}", n):
                continue
            project = n
            break

    # 마지막 의미 payload 기준 상태 판정
    # (name, call_id) — output은 call_id가 일치하는 call만 제거한다.
    # call_id 없는 output은 가장 최근 call과 짝지어 제거 (FIFO 가정).
    pending_calls: list[tuple[str, str]] = []
    doing = ""
    saw_task_complete = False
    last_signal = ""  # assistant | call | output | task_complete
    requests = 0
    tool_calls = 0
    # 턴 단위 run — turn_context(시작)·task_complete(종료)를 turn_id로 추적.
    # head+tail 스캔이라 중간 턴은 누락될 수 있다(아래에서 마지막만 running).
    turn_info: dict[str, dict[str, str]] = {}
    turn_order: list[str] = []
    # 턴별 누적 토큰 — token_usage_record.turn_token_usage(턴 내 누적,
    # 응답마다 갱신)의 마지막 값을 취한다. 세션 총량과 별도로 턴 run의
    # usage_reported 원천이 된다.
    turn_tokens: dict[str, tuple[int | None, int | None, int | None]] = {}
    for e in entries:
        etype = e.get("type")
        p = _payload(e)
        ptype = p.get("type")
        if etype == "token_usage_record":
            tid = str(p.get("turn_id") or p.get("root_turn_id") or "")
            ttu = p.get("turn_token_usage")
            if tid and isinstance(ttu, dict):
                turn_tokens[tid] = (
                    _usage_int(ttu.get("input_tokens")),
                    _usage_int(ttu.get("output_tokens")),
                    _usage_int(ttu.get("cached_input_tokens")),
                )
            continue
        # 모델/요청/도구 집계 — head+tail 스캔 범위 내 best-effort
        if not model:
            for container in (
                p,
                p.get("state") if isinstance(p.get("state"), dict) else {},
            ):
                mv = container.get("model") if isinstance(container, dict) else None
                if isinstance(mv, str) and mv:
                    model = mv
        if etype == "event_msg":
            if ptype == "token_count":
                requests += 1
            elif ptype == "thread_settings_applied":
                # 요청 모델 — thread_settings.model은 -m/설정값이 반영된
                # 적용값이다(turn_context의 model은 관측/해석 모델).
                # 세션 중 /model 변경이 있으면 마지막 값을 취한다.
                ts = p.get("thread_settings")
                if isinstance(ts, dict):
                    rm = ts.get("model")
                    if isinstance(rm, str) and rm:
                        requested_model = rm
        elif etype == "response_item" and ptype in (
            "function_call",
            "custom_tool_call",
            "local_shell_call",
        ):
            tool_calls += 1
        if etype == "event_msg" and ptype == "task_complete":
            saw_task_complete = True
            last_signal = "task_complete"
            tid = str(p.get("turn_id") or p.get("root_turn_id") or "")
            if tid:
                if tid not in turn_info:
                    turn_order.append(tid)
                ca = p.get("completed_at")
                try:
                    eat = _iso(float(ca)) if ca else str(e.get("timestamp") or "")
                except (TypeError, ValueError):
                    eat = str(e.get("timestamp") or "")
                turn_info[tid] = {
                    "status": "completed",
                    "event_at": eat,
                    "doing": _clip(str(p.get("last_agent_message") or ""), 60),
                }
            continue
        if etype == "turn_context":
            tid = str(p.get("turn_id") or "")
            if tid and tid not in turn_info:
                turn_info[tid] = {
                    "status": "running",
                    "event_at": str(e.get("timestamp") or ""),
                    "doing": "",
                }
                turn_order.append(tid)
            continue
        if etype != "response_item":
            continue
        if ptype == "message":
            role = p.get("role")
            text = _clip(_codex_text(p), 80)
            if role == "assistant" and text:
                doing = text
                last_signal = "assistant"
            elif role == "user" and not title:
                title = _clip(text, 60)
        elif ptype in ("function_call", "custom_tool_call", "local_shell_call"):
            pending_calls.append((str(p.get("name") or "tool"), str(p.get("call_id") or "")))
            last_signal = "call"
        elif isinstance(ptype, str) and ptype.endswith("_output"):
            cid = str(p.get("call_id") or "")
            if cid:
                pending_calls = [c for c in pending_calls if c[1] != cid]
            elif pending_calls:
                pending_calls.pop()
            last_signal = "output"

    pending_call = pending_calls[-1][0] if pending_calls else ""
    decision = bool(pending_call) and _is_decision_tool(pending_call) and last_signal == "call"
    if decision:
        status = "decision"
    elif saw_task_complete and last_signal == "task_complete":
        status = "rest"
    else:
        status = _base_status(mtime, now)

    tokens_in = tokens_out = tokens_cached = None
    try:
        tokens_in, tokens_out, tokens_cached = _codex_tokens(head_entries + tail_entries)
    except Exception as e:
        logger.debug("codex token scan failed %s: %s", path, e)

    # 턴 목록 — head+tail 스캔 범위 내 best-effort. task_complete가 없는
    # turn_context는 running이지만, 중간 구간 절단으로 완료 이벤트를 놓친
    # 경우가 있어 가장 마지막 turn_context만 running 후보로 남긴다.
    turns: list[TurnSnapshot] = []
    for tid in turn_order:
        info = turn_info[tid]
        if info["status"] == "running" and tid != turn_order[-1]:
            continue
        ti, to, tc = turn_tokens.get(tid, (None, None, None))
        turns.append(
            TurnSnapshot(
                turn_id=tid,
                status=info["status"],
                event_at=info["event_at"],
                doing=info["doing"],
                tokens_in=ti,
                tokens_out=to,
                tokens_cached=tc,
            )
        )

    return (
        SessionSnapshot(
            session_key=_codex_session_key(path.name),
            turns=turns,
            project=project,
            title=title,
            status=status,
            doing=doing or pending_call,
            model=model,
            requested_model=requested_model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            tokens_cached=tokens_cached,
            event_at=_iso(mtime),
            path=str(path),
            requests=requests or None,
            tool_calls=tool_calls or None,
        ),
        mtime,
    )


def scan_codex(root: Path, now: float, *, max_sessions: int = 50) -> list[SessionSnapshot]:
    """root = ~/.codex/sessions 디렉터리."""
    states: list[SessionSnapshot] = []
    key_mtimes: dict[str, float] = {}  # session_key → 파일 mtime (catalog 병합용)
    rollout_by_key: dict[str, Path] = {}  # session_key → rollout 경로 (catalog 조인용)
    if not root.is_dir():
        return states
    paths = sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and (p.name.endswith(".jsonl") or p.name.endswith(".jsonl.zst"))
    )
    for path in paths:
        skey = _codex_session_key(path.name)
        rollout_by_key.setdefault(skey, path)
        snap, mtime = _scan_rollout(path, now)
        key_mtimes[skey] = mtime
        if snap is not None:
            states.append(snap)

    # 데스크톱/앱 서버 스레드 — ~/.codex/sqlite/codex.db (local_thread_catalog)
    # rollout jsonl과 thread_id가 같으면 rollout 쪽을 우선한다.
    by_key = {s.session_key: s for s in states}
    db_path = root.parent / "sqlite" / "codex.db"
    states.extend(_codex_catalog_sessions(db_path, by_key, key_mtimes, now, rollout_by_key))

    # 최근 활동순 상한 — rollout 다수 + catalog 합산 결과를 자른다.
    if max_sessions > 0 and len(states) > max_sessions:

        def _recency(s: SessionSnapshot) -> float:
            try:
                return datetime.fromisoformat(s.event_at.replace("Z", "+00:00")).timestamp()
            except (ValueError, AttributeError):
                return 0.0

        states = sorted(states, key=_recency, reverse=True)[:max_sessions]
    return states


def _codex_catalog_sessions(
    db_path: Path,
    by_key: dict[str, SessionSnapshot],
    key_mtimes: dict[str, float],
    now: float,
    rollout_by_key: dict[str, Path] | None = None,
) -> list[SessionSnapshot]:
    """codex.db local_thread_catalog — Codex 데스크톱/IDE(chatgpt, vscode) 스레드.

    rollout과 thread_id가 겹치면 상태만 갱신한다 — catalog의
    source_recency_at이 rollout mtime보다 최신이면 recency를 끌어올려
    긴 도구 실행 중 rest로 떨어지는 것을 막는다.
    catalog에 대응 rollout이 없으면 thread_id로 rollout 파일을 찾아
    모델·토큰·상태를 보강한다(catalog 스키마에는 해당 컬럼이 없다)."""
    states: list[SessionSnapshot] = []
    if not db_path.is_file():
        return states
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        try:
            tables = {
                r[0]
                for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "local_thread_catalog" not in tables:
                return states
            rows = con.execute(
                "SELECT thread_id, display_title, cwd, source_kind,"
                " source_recency_at FROM local_thread_catalog"
                " WHERE missing_candidate = 0"
                " ORDER BY source_recency_at DESC LIMIT 50"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.debug("codex catalog read failed %s: %s", db_path, e)
        return states

    for thread_id, title, cwd, source_kind, recency in rows:
        if not thread_id:
            continue
        try:
            recency_f = float(recency or 0)
        except (TypeError, ValueError):
            continue
        existing = by_key.get(thread_id)
        if existing is not None:
            # rollout 세션 — catalog recency가 더 최신이면 상태만 끌어올린다
            if recency_f > key_mtimes.get(thread_id, 0.0):
                key_mtimes[thread_id] = recency_f
                if existing.status != "decision":
                    existing.status = _base_status(recency_f, now)
                existing.event_at = _iso(recency_f)
            continue
        if recency_f <= 0 or (now - recency_f) > ENDED_SECONDS:
            continue
        project = Path(cwd).name if isinstance(cwd, str) and cwd else str(source_kind or "")
        # catalog 행은 모델·토큰이 없다 — thread_id로 rollout을 찾아 보강.
        # rollout이 없거나 probe/판독 불가면 기존처럼 제목·프로젝트만 보낸다.
        rollout_path = (rollout_by_key or {}).get(thread_id)
        if rollout_path is not None:
            snap, rmtime = _scan_rollout(rollout_path, now, check_alive=False)
            if snap is not None:
                eff = max(rmtime, recency_f)
                if snap.status != "decision":
                    snap.status = _base_status(eff, now)
                snap.event_at = _iso(eff)
                if not snap.title:
                    snap.title = _clip(str(title or ""), 60)
                if not snap.project:
                    snap.project = project
                key_mtimes[thread_id] = eff
                states.append(snap)
                continue
        states.append(
            SessionSnapshot(
                session_key=thread_id,
                project=project,
                title=_clip(str(title or ""), 60),
                status=_base_status(recency_f, now),
                doing="",
                event_at=_iso(recency_f),
                path=str(db_path),
            )
        )
    return states


# ---------------------------------------------------------------------------
# Collector — collector_common.CollectorEngine 상속
# ---------------------------------------------------------------------------


class CodexCollector(CollectorEngine):
    """scan_codex 결과를 diff해 events/batch로 emit한다."""

    tool = "codex"
    client_name = "codex"
    provider_family = "openai"
    surface = "codex-cli"
    evidence = "codex-cli"
    event_prefix = "codex-"
    session_cls = SessionSnapshot
    adapter_cls = CodexAdapter

    def _scan_sessions(self, now: float) -> list[SessionSnapshot]:
        return scan_codex(self.data_dir, now, max_sessions=self.max_sessions)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    env_file = os.environ.get("AGENTCENTER_CODEX_CONNECTOR_ENV")
    if env_file:
        load_env_file(Path(env_file))
    base_url = os.environ.get("AGENTCENTER_BASE_URL", "").strip()
    token = os.environ.get("AGENTCENTER_CONNECTOR_TOKEN", "").strip()
    if not base_url or not token:
        logger.error("AGENTCENTER_BASE_URL and AGENTCENTER_CONNECTOR_TOKEN are required")
        return 2
    data_dir = Path(os.environ.get("CODEX_SESSIONS_DIR") or (Path.home() / ".codex" / "sessions"))
    state_path = Path(
        os.environ.get("CODEX_STATE_PATH")
        or (Path.home() / ".agentcenter-codex-collector" / "state.json")
    )
    lock_fh = acquire_instance_lock(state_path.with_name(state_path.name + ".lock"), "codex")
    if lock_fh is None:
        return 3
    collector = CodexCollector(
        base_url=base_url,
        token=token,
        data_dir=data_dir,
        state_path=state_path,
        poll_seconds=_env_float("CODEX_POLL_SECONDS", 30.0),
        heartbeat_seconds=_env_float("CODEX_HEARTBEAT_SECONDS", 60.0),
        max_sessions=_env_int("CODEX_MAX_SESSIONS", 50),
    )
    collector.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
