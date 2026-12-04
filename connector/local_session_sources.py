"""로컬 에이전트 추가 세션 소스 — opencode/goose/crush SQLite 스캔.

``local_agent_collector`` 전용 보조 모듈. 전용 커넥터가 없는 도구들의
로컬 상태 DB를 stdlib ``sqlite3``로 best-effort 읽는다(트랜스크립트
파일 콘텐츠가 아니라 DB 행만 — ``mode=ro`` 읽기 전용 연결).

- opencode: ``<root>/opencode.db`` — ``session_v2``(우선)/``session``
  테이블. time_updated는 epoch 밀리초.
- goose: ``<root>/sessions/sessions.db`` — ``sessions`` 테이블.
  updated_at은 ``"YYYY-MM-DD HH:MM:SS"`` UTC 텍스트(sqlite
  ``datetime('now')``)일 수 있고 RFC3339/epoch도 방어적으로 파싱한다.
- crush: ``<root>/projects.json`` 레지스트리가 나열하는 프로젝트별
  ``<data_dir>/crush.db`` — ``sessions`` 테이블. updated_at은 epoch
  초(마이그레이션 주석상 ms 가능 — 둘 다 처리).

스키마는 도구 버전에 따라 바뀌므로 테이블/컬럼 존재를 먼저 확인하고
없으면 빈 리스트를 반환한다 — 한 소스의 스키마 드리프트가 다른 소스
스캔을 죽이지 않는다(호출부에서도 소스별 예외를 격리한다).

시각 파싱·DB 접근만 다루는 순수 헬퍼는 단위 테스트 대상이다.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from connector.collector_common import (
    SessionSnapshot,
    _alive,
    _base_status,
    _clip,
    _iso,
    _usage_int,
)

logger = logging.getLogger("agentcenter.local_session_sources")

# epoch 초/밀리초 판별 기준 — goose 저장소의 MILLISECOND_TIMESTAMP_THRESHOLD와
# 동일 값. 이 값보다 크면 밀리초로 본다(2023-11 이후 epoch 초는 ~1.7e9).
_MS_THRESHOLD = 10_000_000_000.0

# DB에서 가져오는 후보 행 상한 — 이후 recency 필터/max_sessions가 자른다.
_DB_ROW_LIMIT = 200


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    """읽기 전용 SQLite 연결 — WAL DB도 안전하게 열기 위해 mode=ro.

    ``Path.as_uri()``는 경로를 퍼센트 인코딩하므로 ``#``/``?``/공백이
    들어간 프로젝트 경로도 URI 파라미터를 깨지 않는다."""
    return sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def _table_names(con: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(r[1]) for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _epoch_seconds(value: object) -> float:
    """sqlite 시각 값 → epoch 초. best-effort.

    int/float 또는 숫자 문자열은 epoch으로 보고 1e10 초과 시 밀리초로
    환산한다. 텍스트는 ``"%Y-%m-%d %H:%M:%S"``(UTC), ISO8601 순으로
    파싱한다. 해석 불가 시 0.0."""
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        v = float(value)
        return v / 1000.0 if v > _MS_THRESHOLD else v
    s = str(value).strip()
    if not s:
        return 0.0
    try:
        v = float(s)
    except ValueError:
        v = -1.0
    if v >= 0:
        return v / 1000.0 if v > _MS_THRESHOLD else v
    try:
        # ISO8601/RFC3339를 먼저 — 오프셋(+09:00 등)을 보존해야 한다.
        # naive 문자열은 fromisoformat이 tzinfo=None을 반환 → UTC 간주.
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=UTC).timestamp()
        except ValueError:
            continue
    return 0.0


def _text(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _opt_int(value: object) -> int | None:
    return _usage_int(value)


def _model_from_json(value: object) -> str:
    """opencode/goose의 model 컬럼(JSON 문자열 또는 평문) → 모델 id."""
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    if s.startswith("{"):
        try:
            obj = json.loads(s)
        except (json.JSONDecodeError, ValueError):
            return ""
        if isinstance(obj, dict):
            for key in ("id", "model_name", "model", "name"):
                v = obj.get(key)
                if isinstance(v, str) and v.strip():
                    return _clip(v.strip(), 80)
            return ""
        return ""
    return _clip(s, 80)


def _trim_by_recency(states: list[SessionSnapshot], max_sessions: int) -> list[SessionSnapshot]:
    """최근 활동순 상한 — 다른 스캐너들과 동일한 recency 정렬."""
    if max_sessions <= 0 or len(states) <= max_sessions:
        return states

    def _recency(s: SessionSnapshot) -> float:
        try:
            return datetime.fromisoformat(s.event_at.replace("Z", "+00:00")).timestamp()
        except (ValueError, AttributeError):
            return 0.0

    return sorted(states, key=_recency, reverse=True)[:max_sessions]


def _alive_snapshot(
    *,
    session_key: str,
    recency: float,
    now: float,
    title: str = "",
    project: str = "",
    doing: str = "",
    model: str = "",
    status: str = "",
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    path: str = "",
) -> SessionSnapshot | None:
    """recency가 살아있는 세션이면 스냅샷, 아니면 None."""
    if recency <= 0 or not _alive(recency, now):
        return None
    return SessionSnapshot(
        session_key=session_key,
        title=_clip(title, 60),
        status=status or _base_status(recency, now),
        doing=_clip(doing, 80),
        model=model,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        event_at=_iso(recency),
        project=project,
        path=path,
    )


# ---------------------------------------------------------------------------
# opencode — ~/.local/share/opencode/opencode.db
# ---------------------------------------------------------------------------


def scan_opencode(root: Path, now: float, *, max_sessions: int = 50) -> list[SessionSnapshot]:
    """root = opencode 데이터 디렉터리(opencode.db가 있는 곳)."""
    states: list[SessionSnapshot] = []
    db_path = root / "opencode.db"
    if not db_path.is_file():
        return states
    try:
        con = _connect_ro(db_path)
        try:
            tables = _table_names(con)
            # session_v2가 최신 스키마 — 없으면 레거시 session으로 폴백.
            table = (
                "session_v2"
                if "session_v2" in tables
                else ("session" if "session" in tables else "")
            )
            if not table:
                return states
            cols = _columns(con, table)
            if not {"id", "time_updated"} <= cols:
                return states
            # 컬럼은 존재 확인 후에만 SELECT에 넣는다 — 스키마 드리프트 방어.
            title_col = "title" if "title" in cols else "NULL"
            dir_col = "directory" if "directory" in cols else "NULL"
            model_col = "model" if "model" in cols else "NULL"
            tin_col = "tokens_input" if "tokens_input" in cols else "NULL"
            tout_col = "tokens_output" if "tokens_output" in cols else "NULL"
            busy_col = "time_busy" if "time_busy" in cols else "NULL"
            idle_col = "time_idle" if "time_idle" in cols else "NULL"
            rows = con.execute(
                # 컬럼/테이블명은 pragma 조회 결과와 리터럴 분기에서만
                # 온다 — 외부 입력이 아니므로 인젝션 경로가 없다.
                f"SELECT id, {title_col}, {dir_col}, {model_col}, time_updated,"  # noqa: S608
                f" {tin_col}, {tout_col}, {busy_col}, {idle_col}"
                f" FROM {table} ORDER BY time_updated DESC LIMIT {_DB_ROW_LIMIT}"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.debug("opencode db read failed %s: %s", db_path, e)
        return states

    for sid, title, directory, model, updated, tin, tout, busy, idle in rows:
        if not sid:
            continue
        recency = _epoch_seconds(updated)
        # time_busy > time_idle이면 마지막 전이가 busy 종료가 아니라
        # busy 시작 — 세션이 아직 작업 중일 가능성이 높다.
        busy_f = _epoch_seconds(busy)
        idle_f = _epoch_seconds(idle)
        status = "working" if busy_f > 0 and busy_f > idle_f else ""
        project = Path(_text(directory)).name if _text(directory) else ""
        snap = _alive_snapshot(
            session_key=_text(sid),
            recency=recency,
            now=now,
            title=_text(title),
            project=project,
            model=_model_from_json(model),
            status=status,
            tokens_in=_opt_int(tin),
            tokens_out=_opt_int(tout),
            path=str(db_path),
        )
        if snap is not None:
            states.append(snap)
    return _trim_by_recency(states, max_sessions)


# ---------------------------------------------------------------------------
# goose — <root>/sessions/sessions.db
# ---------------------------------------------------------------------------


def scan_goose(root: Path, now: float, *, max_sessions: int = 50) -> list[SessionSnapshot]:
    """root = goose 데이터 디렉터리(~/.local/share/goose)."""
    states: list[SessionSnapshot] = []
    db_path = root / "sessions" / "sessions.db"
    if not db_path.is_file():
        return states
    try:
        con = _connect_ro(db_path)
        try:
            if "sessions" not in _table_names(con):
                return states
            cols = _columns(con, "sessions")
            if not {"id", "updated_at"} <= cols:
                return states
            if {"name", "description"} <= cols:
                name_col = "COALESCE(NULLIF(name, ''), NULLIF(description, ''), '')"
            elif "name" in cols:
                name_col = "name"
            elif "description" in cols:
                name_col = "description"
            else:
                name_col = "''"
            dir_col = "working_dir" if "working_dir" in cols else "NULL"
            model_col = "model_config_json" if "model_config_json" in cols else "NULL"
            parent_col = "parent_session_id" if "parent_session_id" in cols else "NULL"
            type_col = "session_type" if "session_type" in cols else "NULL"
            arch_col = "archived_at" if "archived_at" in cols else "NULL"
            tin_col = "input_tokens" if "input_tokens" in cols else "NULL"
            tout_col = "output_tokens" if "output_tokens" in cols else "NULL"
            rows = con.execute(
                # 컬럼명은 pragma 조회 결과 기반 리터럴 분기 — 인젝션 경로 없음.
                f"SELECT id, {name_col}, {dir_col}, updated_at,"  # noqa: S608
                f" {model_col}, {parent_col}, {type_col}, {arch_col},"
                f" {tin_col}, {tout_col}"
                f" FROM sessions ORDER BY updated_at DESC LIMIT {_DB_ROW_LIMIT}"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.debug("goose db read failed %s: %s", db_path, e)
        return states

    for sid, name, working_dir, updated, model_json, parent, stype, archived, tin, tout in rows:
        if not sid or parent or archived:
            continue  # 서브에이전트 세션·아카이브 제외
        if _text(stype).lower() in ("hidden", "subagent"):
            continue
        recency = _epoch_seconds(updated)
        project = Path(_text(working_dir)).name if _text(working_dir) else ""
        snap = _alive_snapshot(
            session_key=_text(sid),
            recency=recency,
            now=now,
            title=_text(name),
            project=project,
            # provider_name은 SessionSnapshot에 대응 필드가 없어 model에만 반영.
            model=_model_from_json(model_json),
            tokens_in=_opt_int(tin),
            tokens_out=_opt_int(tout),
            path=str(db_path),
        )
        if snap is not None:
            states.append(snap)
    return _trim_by_recency(states, max_sessions)


# ---------------------------------------------------------------------------
# crush — <root>/projects.json 레지스트리 → 프로젝트별 crush.db
# ---------------------------------------------------------------------------


def _crush_registry_entries(root: Path) -> list[tuple[Path, Path]]:
    """projects.json → [(프로젝트 루트, crush.db 경로)] 목록.

    레지스트리 형식: ``[{"path": ..., "data_dir": ...}]`` — data_dir은
    프로젝트 루트 기준 상대경로이거나 절대경로. 방어적으로 dict가
    아닌 항목·path 없는 항목은 건너뛴다."""
    reg_path = root / "projects.json"
    try:
        data = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        logger.debug("crush projects.json read failed %s: %s", reg_path, e)
        return []
    if not isinstance(data, list):
        return []
    out: list[tuple[Path, Path]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        proj = Path(raw_path).expanduser()
        data_dir = entry.get("data_dir")
        dd = Path(str(data_dir)).expanduser() if data_dir else Path(".crush")
        db_dir = dd if dd.is_absolute() else proj / dd
        db_path = db_dir / "crush.db"
        try:
            exists = db_path.is_file()
        except (OSError, ValueError):
            # NUL 등 잘못된 경로 문자가 들어오면 이 항목만 건너뛴다.
            continue
        if exists:
            out.append((proj, db_path))
    return out


def scan_crush(root: Path, now: float, *, max_sessions: int = 50) -> list[SessionSnapshot]:
    """root = crush 데이터 디렉터리(projects.json이 있는 곳)."""
    states: list[SessionSnapshot] = []
    for proj, db_path in _crush_registry_entries(root):
        try:
            con = _connect_ro(db_path)
            try:
                if "sessions" not in _table_names(con):
                    continue
                cols = _columns(con, "sessions")
                if not {"id", "updated_at"} <= cols:
                    continue
                title_col = "title" if "title" in cols else "''"
                parent_col = "parent_session_id" if "parent_session_id" in cols else "NULL"
                tin_col = "prompt_tokens" if "prompt_tokens" in cols else "NULL"
                tout_col = "completion_tokens" if "completion_tokens" in cols else "NULL"
                rows = con.execute(
                    # 컬럼명은 pragma 조회 결과 기반 리터럴 분기 — 인젝션 경로 없음.
                    f"SELECT id, {title_col}, updated_at, {parent_col},"  # noqa: S608
                    f" {tin_col}, {tout_col}"
                    f" FROM sessions WHERE {parent_col} IS NULL"
                    f" ORDER BY updated_at DESC LIMIT {_DB_ROW_LIMIT}"
                ).fetchall()
            finally:
                con.close()
        except sqlite3.Error as e:
            logger.debug("crush db read failed %s: %s", db_path, e)
            continue
        for sid, title, updated, _parent, tin, tout in rows:
            if not sid:
                continue
            snap = _alive_snapshot(
                session_key=_text(sid),
                recency=_epoch_seconds(updated),
                now=now,
                title=_text(title),
                project=proj.name,
                tokens_in=_opt_int(tin),
                tokens_out=_opt_int(tout),
                path=str(db_path),
            )
            if snap is not None:
                states.append(snap)
    return _trim_by_recency(states, max_sessions)
