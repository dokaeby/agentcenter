"""Gemini / Antigravity CLI → agentcenter 이벤트 수집기.

workmateboard `bridge_gemini.py` + `agent_bridge.py`(Bridge diff/push)의
의미론을 agentcenter 수집 계약(POST /api/v1/events/batch,
POST /api/v1/heartbeats)으로 포팅한 독립 실행형 커넥터다.

수집 원천: ``GEMINI_CONVERSATIONS_DIR``(기본
~/.gemini/antigravity-cli/conversations) 아래 ``*.db``(SQLite —
steps.step_payload는 protobuf blob) + ``../conversation_summaries.db``
(제목/워크스페이스 메타) + ``../presence/*.lock``(db가 오래돼도 lock이
최근이면 활성 세션). emits:

- session_started / session_ended — agent_session 수명주기
- run_state_changed — status ∈ running|idle (스캔 상태는 mtime
  기반 working/rest 뿐 — decision 판정 없음)
- usage_reported — antigravity-cli 대화 db에는 누적 토큰 필드를
  확인하지 못했으므로 현재 emit하지 않는다(스키마 안정화 후 추가).
- run_step — steps.step_type=132(도구 실행) 행의 metadata protobuf에서
  call_id/도구명을 읽어 완료(3)/실패(7) 단계를 emit한다. 결과 본문은
  암호문이라 result_summary는 비운다(에러는 error_details에서 읽는다).

실행::

    uv run python connector/gemini_collector.py
    # 또는
    python -m connector.gemini_collector

필요 env: AGENTCENTER_BASE_URL, AGENTCENTER_CONNECTOR_TOKEN.
선택 env: GEMINI_CONVERSATIONS_DIR, GEMINI_STATE_PATH,
GEMINI_POLL_SECONDS, GEMINI_MAX_SESSIONS, GEMINI_HEARTBEAT_SECONDS,
AGENTCENTER_GEMINI_CONNECTOR_ENV(env 파일 경로).

주의: steps 테이블은 protobuf blob 기반이라 스키마가 불안정하다.
최신 step의 payload에서 텍스트 조각을 best-effort로 추출하고,
실패하면 doing='gemini session'으로 degrade한다.

로그에는 토큰·프롬프트·페이로드 원문을 남기지 않는다.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

if __package__ in (None, ""):
    # `python connector/gemini_collector.py` 직접 실행 대비 — 리포 루트를
    # sys.path에 추가해 `connector.adapters` 임포트를 가능하게 한다.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connector.adapters.gemini import GeminiAdapter
from connector.collector_common import (
    CollectorEngine,
    SessionSnapshot,
    _alive,
    _base_status,
    _clip,
    _env_float,
    _env_int,
    _iso,
    _mtime,
    _now_iso,
    acquire_instance_lock,
    load_env_file,
)

logger = logging.getLogger("agentcenter.gemini_collector")

_STEP_MAX = 100
_STEP_KEY_MAX = 200
# steps.step_type — 실측 conversations/*.db에서 132가 도구 실행(metadata 필드 4에
# call_id·도구명·인자가 들어 있다). 14/15/17/101은 메시지/사고 단계다.
_GEMINI_TOOL_STEP = 132
# steps.status — 3=성공, 7=실패(error_details 존재). 6은 중단으로 보이며
# completed/failed 어느 쪽으로도 단정할 수 없어 건너뛴다.
_GEMINI_STEP_STATUS = {3: "completed", 7: "failed"}


@dataclass
class _StepSnapshot(SessionSnapshot):
    """스캔 스냅샷 + run_step 승격 후보(scan_gemini → Collector)."""

    steps: list[dict] = field(default_factory=list)
    steps_unmatched: int = 0


# ---------------------------------------------------------------------------
# 스캔 — bridge_gemini.py 포팅
# ---------------------------------------------------------------------------


def _blob_snippet(blob: object, limit: int = 80) -> str:
    """protobuf blob에서 읽을 수 있는 문자열 조각을 추출 (best-effort)."""
    if not isinstance(blob, (bytes, bytearray)) or not blob:
        return ""
    text = bytes(blob).decode("utf-8", errors="ignore")
    # 길이 있는 printable run 중 가장 긴 것을 사용
    runs = re.findall(r"[\w가-힣][\w가-힣 .,:;_\-/()\[\]{}<>#%'\"+=!?]{7,}", text)
    if not runs:
        return ""
    return _clip(max(runs, key=len), limit)


def _gemini_summaries(root: Path) -> dict[str, dict[str, str]]:
    """conversation_summaries.db — conversation_id → {title, project}.

    conversations/*.db는 protobuf blob이라 제목/워크스페이스를 못 읽지만
    summaries DB에는 정리된 메타데이터가 있다. 실패 시 빈 맵."""
    db_path = root.parent / "conversation_summaries.db"
    out: dict[str, dict[str, str]] = {}
    if not db_path.is_file():
        return out
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        try:
            tables = {
                r[0]
                for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "conversation_summaries" not in tables:
                return out
            rows = con.execute(
                "SELECT conversation_id, title, workspace_uris"
                " FROM conversation_summaries LIMIT 200"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.debug("gemini summaries read failed %s: %s", db_path, e)
        return out
    for cid, title, uris in rows:
        if not cid:
            continue
        project = ""
        try:
            ws = json.loads(uris) if isinstance(uris, str) else uris
            if isinstance(ws, list) and ws:
                project = Path(str(ws[0]).removeprefix("file://")).name
        except (ValueError, TypeError):
            project = ""
        out[str(cid)] = {"title": _clip(str(title or ""), 60), "project": project}
    return out


def _gemini_db_mtime(path: Path) -> float:
    """대화 db의 실효 mtime — 본체 + WAL 부산물(-wal) 중 최댓값.

    Antigravity는 SQLite WAL 모드로 쓴다 — 활성 세션의 쓰기는 -wal에
    먼저 기록되므로 본체 .db mtime만 보면 진행 중인 세션을 놓쳐
    ENDED로 수렴시킨다. -shm은 wal-index(공유 메모리 인덱스)라
    읽기 트랜잭션의 read-mark 갱신으로도 최신화된다 — 이 수집기
    자신을 포함한 reader가 mtime을 계속 갱신해 유휴 세션이 영구
    '활성'으로 남는 자기영속 루프가 되므로 활동 근거에서 제외한다."""
    latest = _mtime(path)
    wal = _mtime(path.with_name(path.name + "-wal"))
    if wal > latest:
        latest = wal
    return latest


def _pb_varint(data: bytes, i: int) -> tuple[int | None, int]:
    value = shift = 0
    while i < len(data):
        b = data[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7
        if shift > 63:
            break
    return None, i


def _pb_fields(data: bytes) -> dict[int, bytes | int]:
    """스키마 없이 protobuf wire 포맷의 최상위 필드만 best-effort 디코드."""
    out: dict[int, bytes | int] = {}
    i = 0
    while i < len(data):
        key, i = _pb_varint(data, i)
        if key is None or key >> 3 <= 0:
            break
        field_no, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _pb_varint(data, i)
            if value is None:
                break
            out.setdefault(field_no, value)
        elif wire == 2:
            size, i = _pb_varint(data, i)
            if size is None or i + size > len(data):
                break
            out.setdefault(field_no, data[i : i + size])
            i += size
        elif wire == 1:
            i += 8
        elif wire == 5:
            i += 4
        else:
            break
    return out


def _pb_time(field_value: object) -> float | None:
    """google.protobuf.Timestamp 유사 필드 {1: seconds, 2: nanos}."""
    if not isinstance(field_value, (bytes, bytearray)):
        return None
    fields = _pb_fields(bytes(field_value))
    seconds, nanos = fields.get(1), fields.get(2)
    if not isinstance(seconds, int) or seconds <= 0:
        return None
    return seconds + (nanos if isinstance(nanos, int) else 0) / 1e9


def _iso_ts(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _gemini_error_text(blob: object) -> str | None:
    if not isinstance(blob, (bytes, bytearray)) or not blob:
        return None
    raw = _pb_fields(bytes(blob)).get(2)
    text = raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else ""
    return _clip(_first_line(text), 300) or None


def _gemini_steps(con: sqlite3.Connection) -> tuple[list[dict], int]:
    """마지막 100개 도구 실행 행 → run_step payload. 결과 본문은 암호문이라
    result_summary는 비운다(본문/비밀값 유출 방지)."""
    rows = con.execute(
        "SELECT idx, status, metadata, error_details FROM steps"
        " WHERE step_type = ? ORDER BY idx DESC LIMIT ?",
        (_GEMINI_TOOL_STEP, _STEP_MAX),
    ).fetchall()
    steps: list[dict] = []
    attempts: dict[str, int] = {}
    missing = 0
    for idx, status, metadata, error_details in reversed(rows):
        top = _pb_fields(bytes(metadata or b""))
        raw_call = top.get(4)
        call = _pb_fields(bytes(raw_call)) if isinstance(raw_call, (bytes, bytearray)) else {}
        name_raw = call.get(2)
        if not isinstance(name_raw, bytes) or not name_raw:
            missing += 1
            continue
        name = name_raw.decode("utf-8", "replace")
        attempt = attempts.get(name, 0)
        attempts[name] = attempt + 1
        mapped = _GEMINI_STEP_STATUS.get(status)
        if mapped is None:
            missing += 1
            continue
        call_id = call.get(1)
        call_id_s = call_id.decode("utf-8", "replace") if isinstance(call_id, bytes) else ""
        started_ts = _pb_time(top.get(6))
        ended_ts = _pb_time(top.get(8))
        duration_ms = None
        if started_ts is not None and ended_ts is not None:
            duration_ms = max(0, int((ended_ts - started_ts) * 1000))
        key = call_id_s or f"{name}:{idx}"
        steps.append(
            {
                "step_key": key[:_STEP_KEY_MAX],
                "name": name[:_STEP_KEY_MAX],
                "kind": "tool",
                "status": mapped,
                "started_at": _iso_ts(started_ts) if started_ts is not None else None,
                "ended_at": _iso_ts(ended_ts) if ended_ts is not None else None,
                "duration_ms": duration_ms,
                "attempt": attempt,
                "error": _gemini_error_text(error_details) if mapped == "failed" else None,
                "result_summary": None,
            }
        )
    return steps, missing


def _step_event_id(session_key: str, step_key: str) -> str:
    return f"step:{session_key}:{step_key}"[:256]


def scan_gemini(root: Path, now: float, *, max_sessions: int = 50) -> list[SessionSnapshot]:
    """root = ~/.gemini/antigravity-cli/conversations 디렉터리.

    주의: steps 테이블은 protobuf blob 기반이라 스키마가 불안정하다.
    최신 step의 payload에서 텍스트 조각을 best-effort로 추출하고,
    실패하면 mtime 기반 working/rest + doing='gemini session'으로 degrade한다.
    """
    states: list[SessionSnapshot] = []
    summaries = _gemini_summaries(root)
    mtimes: dict[str, float] = {}  # session_key → db 파일 mtime (lock 병합용)
    if not root.is_dir():
        return states
    for path in sorted(root.glob("*.db")):
        if not path.is_file():
            continue
        # WAL 모드 — 본체가 오래돼도 -wal이 최신이면 활성 세션이다.
        mtime = _gemini_db_mtime(path)
        if not _alive(mtime, now):
            continue
        mtimes[path.stem] = mtime
        doing = "gemini session"
        steps: list[dict] = []
        steps_unmatched = 0
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
            try:
                tables = {
                    r[0]
                    for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "steps" in tables:
                    row = con.execute(
                        "SELECT step_payload FROM steps ORDER BY idx DESC LIMIT 1"
                    ).fetchone()
                    if row:
                        doing = _blob_snippet(row[0]) or doing
                    steps, steps_unmatched = _gemini_steps(con)
            finally:
                con.close()
        except sqlite3.Error as e:
            logger.debug("gemini db read failed %s: %s", path, e)

        meta = summaries.get(path.stem) or {}
        states.append(
            _StepSnapshot(
                session_key=path.stem,
                project=meta.get("project", ""),
                title=meta.get("title", ""),
                status=_base_status(mtime, now),
                doing=doing,
                event_at=_iso(mtime),
                path=str(path),
                steps=steps,
                steps_unmatched=steps_unmatched,
            )
        )

    # presence/*.lock — 대화 db 파일이 오래돼도 lock이 최근이면 활성 세션.
    # lock stem = conversations/*.db stem 이므로 같은 session_key로 병합한다.
    by_key = {s.session_key: s for s in states}
    pdir = root.parent / "presence"
    if pdir.is_dir():
        for lock in sorted(pdir.glob("*.lock")):
            lm = _mtime(lock)
            if not _alive(lm, now):
                continue
            existing = by_key.get(lock.stem)
            if existing is not None:
                # lock이 db mtime보다 최신일 때만 끌어올린다 — 오래된 lock이
                # working을 rest로 다운그레이드하는 것을 방지 (다른 스캐너와 동일 규칙)
                if lm <= mtimes.get(lock.stem, 0.0):
                    continue
                mtimes[lock.stem] = lm
                existing.status = _base_status(lm, now)
                existing.event_at = _iso(lm)
            else:
                meta = summaries.get(lock.stem) or {}
                st = SessionSnapshot(
                    session_key=lock.stem,
                    project=meta.get("project", ""),
                    title=meta.get("title", ""),
                    status=_base_status(lm, now),
                    doing="gemini session",
                    event_at=_iso(lm),
                    path=str(lock),
                )
                states.append(st)
                by_key[lock.stem] = st

    # 최근 활동순 상한 — db 다수 + lock 합산 결과를 자른다.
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


class GeminiCollector(CollectorEngine):
    """scan_gemini 결과를 diff해 events/batch로 emit한다."""

    tool = "gemini"
    client_name = "antigravity"
    provider_family = "google"
    surface = "antigravity-cli"
    evidence = "antigravity-cli"
    event_prefix = "gemini-"
    session_cls = SessionSnapshot
    adapter_cls = GeminiAdapter

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._scan_steps: dict[str, list[dict]] = {}
        self._steps_missing = 0
        self._emitted_steps: set[str] = set()

    def _scan_sessions(self, now: float) -> list[SessionSnapshot]:
        states = scan_gemini(self.data_dir, now, max_sessions=self.max_sessions)
        for state in states:
            steps = getattr(state, "steps", None)
            if steps:
                self._scan_steps[state.session_key] = steps
            self._steps_missing += getattr(state, "steps_unmatched", 0)
        return states

    def cycle(self) -> dict[str, int]:
        self._scan_steps = {}
        self._steps_missing = 0
        counts = super().cycle()
        counts["steps"] = self._emit_steps()
        if self._steps_missing:
            self._log.debug("run_step skipped: %d tool steps without verdict", self._steps_missing)
        return counts

    def _emit_steps(self) -> int:
        events: list[dict] = []
        event_ids: list[str] = []
        seq0: dict[str, int] = {}
        for skey, steps in self._scan_steps.items():
            tr = self.state.sessions.get(skey)
            if tr is None or tr.seq == 0:
                continue
            for step in steps:
                eid = _step_event_id(skey, step["step_key"])
                if eid in self._emitted_steps:
                    continue
                if skey not in seq0:
                    seq0[skey] = tr.seq
                rec = {
                    "kind": "run_step",
                    "id": eid,
                    "occurred_at": step["ended_at"] or step["started_at"] or _now_iso(),
                    "session_id": skey,
                    "run_id": skey,
                    "source_sequence": self._alloc_seq(skey),
                    "title": tr.title,
                    "doing": _clip(step["name"], 80),
                    "project": tr.project,
                    "provider_family": self.provider_family,
                    "surface": self.surface,
                    "evidence": self.evidence,
                }
                env = self.adapter.normalize(rec)
                env["type"] = "run_step"
                env["payload"].update(step)
                events.append(env)
                event_ids.append(eid)
        if not events:
            return 0
        resp = self.http.post_batch(events)
        if resp is None:
            for key, seq in seq0.items():
                self.state.sessions[key].seq = seq
            self._log.warning("run_step emit failed — will retry next cycle")
            return 0
        self._emitted_steps.update(event_ids)
        self._maybe_save()
        return len(events)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    env_file = os.environ.get("AGENTCENTER_GEMINI_CONNECTOR_ENV")
    if env_file:
        load_env_file(Path(env_file))
    base_url = os.environ.get("AGENTCENTER_BASE_URL", "").strip()
    token = os.environ.get("AGENTCENTER_CONNECTOR_TOKEN", "").strip()
    if not base_url or not token:
        logger.error("AGENTCENTER_BASE_URL and AGENTCENTER_CONNECTOR_TOKEN are required")
        return 2
    data_dir = Path(
        os.environ.get("GEMINI_CONVERSATIONS_DIR")
        or (Path.home() / ".gemini" / "antigravity-cli" / "conversations")
    )
    state_path = Path(
        os.environ.get("GEMINI_STATE_PATH")
        or (Path.home() / ".agentcenter-gemini-collector" / "state.json")
    )
    lock_fh = acquire_instance_lock(state_path.with_name(state_path.name + ".lock"), "gemini")
    if lock_fh is None:
        return 3
    collector = GeminiCollector(
        base_url=base_url,
        token=token,
        data_dir=data_dir,
        state_path=state_path,
        poll_seconds=_env_float("GEMINI_POLL_SECONDS", 30.0),
        heartbeat_seconds=_env_float("GEMINI_HEARTBEAT_SECONDS", 60.0),
        max_sessions=_env_int("GEMINI_MAX_SESSIONS", 50),
    )
    collector.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
