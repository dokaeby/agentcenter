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
from datetime import datetime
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
    acquire_instance_lock,
    load_env_file,
)

logger = logging.getLogger("agentcenter.gemini_collector")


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
            finally:
                con.close()
        except sqlite3.Error as e:
            logger.debug("gemini db read failed %s: %s", path, e)

        meta = summaries.get(path.stem) or {}
        states.append(
            SessionSnapshot(
                session_key=path.stem,
                project=meta.get("project", ""),
                title=meta.get("title", ""),
                status=_base_status(mtime, now),
                doing=doing,
                event_at=_iso(mtime),
                path=str(path),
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

    def _scan_sessions(self, now: float) -> list[SessionSnapshot]:
        return scan_gemini(self.data_dir, now, max_sessions=self.max_sessions)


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
