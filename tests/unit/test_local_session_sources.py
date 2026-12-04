"""local_session_sources 단위 테스트 — opencode/goose/crush SQLite 스캔,
시각 파싱, 스키마 부재 방어."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from connector.local_session_sources import (
    _epoch_seconds,
    scan_crush,
    scan_goose,
    scan_opencode,
)

NOW = time.time()


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    return con


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# _epoch_seconds
# ---------------------------------------------------------------------------


def test_epoch_seconds_numeric_and_text():
    assert _epoch_seconds(0) == 0.0
    assert _epoch_seconds(None) == 0.0
    assert _epoch_seconds(True) == 0.0
    assert _epoch_seconds(1700000000) == 1700000000.0
    # 밀리초 → 초 환산
    assert _epoch_seconds(1700000000000) == 1700000000.0
    assert _epoch_seconds("1700000000000") == 1700000000.0
    # goose 스타일 "YYYY-MM-DD HH:MM:SS" UTC 텍스트
    assert _epoch_seconds("2023-11-14 22:13:20") == 1700000000.0
    # ISO8601
    assert _epoch_seconds("2023-11-14T22:13:20+00:00") == 1700000000.0
    assert _epoch_seconds("2023-11-14T22:13:20Z") == 1700000000.0
    assert _epoch_seconds("garbage") == 0.0


# ---------------------------------------------------------------------------
# opencode
# ---------------------------------------------------------------------------


def _make_opencode_db(root: Path) -> Path:
    db = root / "opencode.db"
    con = _connect(db)
    con.execute(
        "CREATE TABLE session_v2 ("
        " id TEXT PRIMARY KEY, title TEXT, directory TEXT, model TEXT,"
        " time_created INTEGER, time_updated INTEGER,"
        " tokens_input INTEGER, tokens_output INTEGER,"
        " time_busy INTEGER, time_idle INTEGER)"
    )
    con.execute(
        "INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            "ses_live",
            "fix the bug",
            "/Users/x/proj",
            json.dumps({"id": "gpt-x", "providerID": "openai"}),
            int((NOW - 300) * 1000),
            int((NOW - 30) * 1000),  # ms epoch
            100,
            50,
            int((NOW - 20) * 1000),
            int((NOW - 40) * 1000),  # busy > idle → working
        ),
    )
    con.execute(
        "INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            "ses_old",
            "old session",
            "/Users/x/old",
            None,
            int((NOW - 99999) * 1000),
            int((NOW - 99999) * 1000),
            1,
            1,
            None,
            None,
        ),
    )
    con.commit()
    con.close()
    return db


def test_scan_opencode(tmp_path):
    _make_opencode_db(tmp_path)
    states = scan_opencode(tmp_path, NOW)
    assert len(states) == 1
    s = states[0]
    assert s.session_key == "ses_live"
    assert s.title == "fix the bug"
    assert s.project == "proj"
    assert s.model == "gpt-x"
    assert s.status == "working"  # time_busy > time_idle
    assert s.tokens_in == 100 and s.tokens_out == 50
    assert s.event_at


def test_scan_opencode_missing_db(tmp_path):
    assert scan_opencode(tmp_path, NOW) == []


def test_scan_opencode_session_fallback(tmp_path):
    """session_v2가 없으면 레거시 session 테이블을 읽는다."""
    db = tmp_path / "opencode.db"
    con = _connect(db)
    con.execute(
        "CREATE TABLE session ("
        " id TEXT PRIMARY KEY, title TEXT, directory TEXT, model TEXT,"
        " time_created INTEGER, time_updated INTEGER)"
    )
    con.execute(
        "INSERT INTO session VALUES (?,?,?,?,?,?)",
        ("ses_old1", "t", "/a/b", None, 1, int((NOW - 10) * 1000)),
    )
    con.commit()
    con.close()
    states = scan_opencode(tmp_path, NOW)
    assert [s.session_key for s in states] == ["ses_old1"]


# ---------------------------------------------------------------------------
# goose
# ---------------------------------------------------------------------------


def _make_goose_db(root: Path) -> Path:
    db = root / "sessions" / "sessions.db"
    con = _connect(db)
    con.execute(
        "CREATE TABLE sessions ("
        " id TEXT PRIMARY KEY, name TEXT, description TEXT,"
        " working_dir TEXT, created_at TEXT, updated_at TEXT,"
        " provider_name TEXT, model_config_json TEXT,"
        " parent_session_id TEXT, session_type TEXT, archived_at TEXT,"
        " input_tokens INTEGER, output_tokens INTEGER)"
    )
    con.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "gs_live",
            "",
            "goose chat about auth",
            "/Users/x/gooseproj",
            _iso_utc(NOW - 600),
            _iso_utc(NOW - 20),
            "anthropic",
            json.dumps({"model_name": "claude-x"}),
            None,
            "user",
            None,
            10,
            5,
        ),
    )
    # 서브에이전트/아카이브는 제외
    con.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "gs_sub",
            "sub",
            "sub",
            "/x",
            _iso_utc(NOW - 20),
            _iso_utc(NOW - 10),
            None,
            None,
            "gs_live",
            "subagent",
            None,
            1,
            1,
        ),
    )
    con.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "gs_arch",
            "arch",
            "arch",
            "/x",
            _iso_utc(NOW - 20),
            _iso_utc(NOW - 10),
            None,
            None,
            None,
            "user",
            _iso_utc(NOW - 5),
            1,
            1,
        ),
    )
    con.commit()
    con.close()
    return db


def test_scan_goose(tmp_path):
    _make_goose_db(tmp_path)
    states = scan_goose(tmp_path, NOW)
    assert [s.session_key for s in states] == ["gs_live"]
    s = states[0]
    assert s.title == "goose chat about auth"  # name이 비면 description
    assert s.project == "gooseproj"
    assert s.model == "claude-x"
    assert s.tokens_in == 10


def test_scan_goose_missing(tmp_path):
    assert scan_goose(tmp_path, NOW) == []


# ---------------------------------------------------------------------------
# crush
# ---------------------------------------------------------------------------


def _make_crush_project(base: Path, name: str) -> Path:
    proj = base / name
    db = proj / ".crush" / "crush.db"
    con = _connect(db)
    con.execute(
        "CREATE TABLE sessions ("
        " id TEXT PRIMARY KEY, parent_session_id TEXT, title TEXT,"
        " prompt_tokens INTEGER, completion_tokens INTEGER,"
        " updated_at INTEGER, created_at INTEGER)"
    )
    con.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
        (
            f"crush-{name}",
            None,
            f"{name} session",
            7,
            3,
            int(NOW - 15),  # epoch 초
            int(NOW - 100),
        ),
    )
    con.commit()
    con.close()
    return proj


def test_scan_crush(tmp_path):
    root = tmp_path / "crushdata"
    root.mkdir()
    p1 = _make_crush_project(tmp_path, "projA")
    p2 = _make_crush_project(tmp_path, "projB")
    (root / "projects.json").write_text(
        json.dumps(
            [
                {"path": str(p1), "data_dir": ".crush"},
                {"path": str(p2)},  # data_dir 생략 → .crush 기본값
                {"path": ""},  # 깨진 항목은 무시
                "not-a-dict",
            ]
        ),
        encoding="utf-8",
    )
    states = scan_crush(root, NOW)
    assert {s.session_key for s in states} == {"crush-projA", "crush-projB"}
    by_key = {s.session_key: s for s in states}
    assert by_key["crush-projA"].project == "projA"
    assert by_key["crush-projB"].title == "projB session"


def test_scan_crush_missing_registry(tmp_path):
    assert scan_crush(tmp_path, NOW) == []
    (tmp_path / "projects.json").write_text("not json", encoding="utf-8")
    assert scan_crush(tmp_path, NOW) == []


def test_scan_crush_db_schema_drift(tmp_path):
    """sessions 테이블은 있지만 필요한 컬럼이 없으면 빈 결과."""
    root = tmp_path / "crushdata"
    root.mkdir()
    proj = tmp_path / "p"
    db = proj / ".crush" / "crush.db"
    con = _connect(db)
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
    con.commit()
    con.close()
    (root / "projects.json").write_text(json.dumps([{"path": str(proj)}]), encoding="utf-8")
    assert scan_crush(root, NOW) == []
