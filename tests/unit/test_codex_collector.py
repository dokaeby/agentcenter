"""codex_collector 단위 테스트 — scan_codex 픽스처(jsonl/catalog),
상태 매핑, delta 계산, ended 감지, seq 롤백, HTTP 목킹."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest
from connector.codex_collector import (
    CodexCollector,
    _codex_session_key,
    _codex_text,
    _codex_title_entry,
    _codex_tokens,
    _zstd_edges,
    scan_codex,
)

NOW = time.time()
UUID = "01a21b74-f68a-7b92-9397-b8d9049829b2"


def _write_rollout(
    root: Path,
    entries: list,
    *,
    name: str | None = None,
    mtime: float | None = None,
) -> Path:
    day = root / "2026" / "11" / "27"
    day.mkdir(parents=True, exist_ok=True)
    fname = name or f"rollout-2026-11-27T14-22-59-{UUID}.jsonl"
    path = day / fname
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    ts = mtime if mtime is not None else NOW - 10
    os.utime(path, (ts, ts))
    return path


def _meta(cwd: str = "/repo/proj", model: str = "gpt-5") -> dict:
    return {
        "timestamp": "2026-11-27T05:22:59.877Z",
        "type": "session_meta",
        "payload": {"cwd": cwd, "model": model, "id": UUID},
    }


def _msg(role: str, text: str) -> dict:
    return {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": role,
            "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
        },
    }


def _call(name: str, call_id: str = "call_1", ts: str = "2026-11-27T05:23:00.000Z") -> dict:
    return {
        "timestamp": ts,
        "type": "response_item",
        "payload": {"type": "function_call", "name": name, "call_id": call_id, "arguments": "{}"},
    }


def _output(
    call_id: str = "call_1",
    text: str = "ok",
    ts: str = "2026-11-27T05:23:01.500Z",
    **payload,
) -> dict:
    return {
        "timestamp": ts,
        "type": "response_item",
        "payload": {"type": "function_call_output", "call_id": call_id, "output": text, **payload},
    }


def _token_count(i: int, o: int) -> dict:
    return {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"total_token_usage": {"input_tokens": i, "output_tokens": o}},
        },
    }


def _task_complete() -> dict:
    return {"type": "event_msg", "payload": {"type": "task_complete"}}


# ---------------------------------------------------------------------------
# scan_codex
# ---------------------------------------------------------------------------


def test_scan_basic(tmp_path):
    root = tmp_path / "sessions"
    _write_rollout(
        root,
        [
            _meta(),
            _msg("user", "fix the flaky test"),
            _msg("assistant", "looking at it"),
            _token_count(100, 40),
            _token_count(130, 55),  # 누적값 — 마지막 것을 취한다
        ],
    )
    states = scan_codex(root, NOW)
    assert len(states) == 1
    s = states[0]
    assert s.session_key == UUID  # 파일명에서 UUID 추출
    assert s.title == "fix the flaky test"
    assert s.status == "working"  # 마지막 신호 assistant → mtime 기반
    assert s.model == "gpt-5"
    assert s.project == "proj"
    assert s.doing == "looking at it"
    assert s.tokens_in == 130  # 누적 마지막 값
    assert s.tokens_out == 55
    assert s.requests == 2


def test_scan_stale_skipped(tmp_path):
    root = tmp_path / "sessions"
    _write_rollout(root, [_meta()], mtime=NOW - 700)
    assert scan_codex(root, NOW) == []


def test_scan_missing_root(tmp_path):
    assert scan_codex(tmp_path / "nope", NOW) == []


def test_decision_pending_call(tmp_path):
    root = tmp_path / "sessions"
    _write_rollout(
        root,
        [
            _meta(),
            _msg("user", "deploy?"),
            _call("ask_user_question"),
        ],
    )
    states = scan_codex(root, NOW)
    assert states[0].status == "decision"
    assert states[0].doing == "ask_user_question"


def test_call_output_clears_pending(tmp_path):
    root = tmp_path / "sessions"
    _write_rollout(
        root,
        [
            _meta(),
            _msg("user", "deploy?"),
            _call("ask_user_question"),
            _output(),
            _msg("assistant", "done"),
        ],
    )
    states = scan_codex(root, NOW)
    # output으로 pending 해소 + 마지막 신호 assistant → working
    assert states[0].status == "working"


def test_nondecision_pending_call_is_not_decision(tmp_path):
    root = tmp_path / "sessions"
    _write_rollout(
        root,
        [
            _meta(),
            _msg("user", "run ls"),
            _call("shell"),
        ],
    )
    states = scan_codex(root, NOW)
    # decision tool이 아닌 pending call → mtime 기반 상태
    assert states[0].status == "working"
    assert states[0].doing == "shell"


def test_task_complete_forces_rest(tmp_path):
    root = tmp_path / "sessions"
    _write_rollout(
        root,
        [
            _meta(),
            _msg("user", "hi"),
            _msg("assistant", "all done"),
            _task_complete(),
        ],
    )
    states = scan_codex(root, NOW)
    assert states[0].status == "rest"


def test_zst_garbage_degrades(tmp_path):
    root = tmp_path / "sessions"
    day = root / "2026" / "11" / "27"
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"rollout-2026-11-27T00-00-00-{UUID}.jsonl.zst"
    path.write_bytes(b"not a zstd stream")
    os.utime(path, (NOW - 10, NOW - 10))
    states = scan_codex(root, NOW)
    # zstd 실패/빈 결과여도 세션 자체는 mtime 기준으로 보고된다
    assert len(states) == 1
    assert states[0].session_key == UUID
    assert states[0].tokens_in is None


def test_session_key_uuid_extraction():
    assert _codex_session_key(f"rollout-x-{UUID}.jsonl") == UUID
    assert _codex_session_key("plain-name.jsonl") == "plain-name.jsonl"


def test_catalog_merge_and_recency_boost(tmp_path):
    root = tmp_path / "sessions"
    root.mkdir(parents=True)
    # rollout 세션 — mtime 100초 전(rest)인데 catalog recency가 5초 전
    _write_rollout(root, [_meta(), _msg("user", "t")], mtime=NOW - 100)
    dbdir = tmp_path / "sqlite"
    dbdir.mkdir()
    db = dbdir / "codex.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE local_thread_catalog (thread_id TEXT, display_title TEXT,"
        " cwd TEXT, source_kind TEXT, source_recency_at REAL, missing_candidate INTEGER)"
    )
    con.execute(
        "INSERT INTO local_thread_catalog VALUES (?,?,?,?,?,0)",
        (UUID, "catalog title", "/repo/other", "vscode", NOW - 5),
    )
    # rollout과 무관한 신규 스레드
    con.execute(
        "INSERT INTO local_thread_catalog VALUES (?,?,?,?,?,0)",
        ("thread-new", "new thread", "/repo/newproj", "chatgpt", NOW - 3),
    )
    # 오래된 스레드는 제외
    con.execute(
        "INSERT INTO local_thread_catalog VALUES (?,?,?,?,?,0)",
        ("thread-old", "old", "/repo/old", "vscode", NOW - 700),
    )
    con.commit()
    con.close()

    states = scan_codex(root, NOW)
    by_key = {s.session_key: s for s in states}
    assert UUID in by_key
    # catalog recency(5s)가 rollout mtime(100s)보다 최신 → working으로 끌어올림
    assert by_key[UUID].status == "working"
    assert "thread-new" in by_key
    assert by_key["thread-new"].project == "newproj"
    assert "thread-old" not in by_key


def test_catalog_corrupt_db_degrades(tmp_path):
    root = tmp_path / "sessions"
    root.mkdir(parents=True)
    dbdir = tmp_path / "sqlite"
    dbdir.mkdir()
    (dbdir / "codex.db").write_bytes(b"not a sqlite db")
    _write_rollout(root, [_meta()])
    states = scan_codex(root, NOW)
    assert len(states) == 1  # rollout은 정상, catalog 실패는 무시


def test_helpers():
    assert _codex_text({"content": [{"text": "a"}, {"text": "b"}]}) == "a\nb"
    assert _codex_text({"content": "plain"}) == "plain"
    assert _codex_text({}) == ""
    assert _codex_title_entry(_msg("user", "title here")) == "title here"
    assert _codex_title_entry(_msg("assistant", "no")) == ""
    entries = [_token_count(1, 1), _token_count(5, 9)]
    assert _codex_tokens(entries) == (5, 9)
    assert _codex_tokens([_meta()]) == (None, None)


# ---------------------------------------------------------------------------
# run_step — call/output 승격
# ---------------------------------------------------------------------------


def test_run_step_completed(tmp_path):
    http = FakeHTTP()
    c, root, _ = _collector(tmp_path, http)
    _write_rollout(
        root,
        [_meta(), _msg("user", "run ls"), _call("shell", "call_1"), _output()],
    )
    counts = c.cycle()
    assert counts["steps"] == 1
    event = _steps(http)[0]
    assert event["id"] == f"step:{UUID}:call_1"
    p = event["payload"]
    assert p["step_key"] == "call_1"
    assert p["name"] == "shell"
    assert p["kind"] == "tool"
    assert p["status"] == "completed"
    assert p["started_at"] == "2026-11-27T05:23:00.000Z"
    assert p["ended_at"] == "2026-11-27T05:23:01.500Z"
    assert p["duration_ms"] == 1500
    assert p["attempt"] == 0
    assert p["error"] is None
    assert p["result_summary"] == "ok"


def test_run_step_failed_signal(tmp_path):
    http = FakeHTTP()
    c, root, _ = _collector(tmp_path, http)
    _write_rollout(
        root,
        [
            _meta(),
            _msg("user", "run ls"),
            _call("shell", "call_1"),
            _output(is_error=True, text="permission denied\nretry later"),
        ],
    )
    c.cycle()
    p = _steps(http)[0]["payload"]
    assert p["status"] == "failed"
    assert p["error"] == "permission denied"
    assert p["result_summary"] == "permission denied"


def test_run_step_same_name_attempts(tmp_path):
    http = FakeHTTP()
    c, root, _ = _collector(tmp_path, http)
    _write_rollout(
        root,
        [
            _meta(),
            _msg("user", "run twice"),
            _call("shell", "call_1"),
            _output("call_1"),
            _call("shell", "call_2", ts="2026-11-27T05:23:02.000Z"),
            _output("call_2", ts="2026-11-27T05:23:03.000Z"),
        ],
    )
    c.cycle()
    steps = _steps(http)
    assert [(s["payload"]["name"], s["payload"]["attempt"]) for s in steps] == [
        ("shell", 0),
        ("shell", 1),
    ]


def test_run_step_missing_output_omitted(tmp_path):
    http = FakeHTTP()
    c, root, _ = _collector(tmp_path, http)
    _write_rollout(root, [_meta(), _msg("user", "run ls"), _call("shell", "call_1")])
    counts = c.cycle()
    assert counts["steps"] == 0
    assert _steps(http) == []


def test_run_step_event_id_stable_across_rescan(tmp_path):
    http = FakeHTTP()
    c, root, _ = _collector(tmp_path, http)
    _write_rollout(
        root,
        [_meta(), _msg("user", "run ls"), _call("shell", "call_1"), _output()],
    )
    c.cycle()
    first_ids = [e["id"] for e in _steps(http)]

    # 재시작(새 인스턴스, 같은 state) — 동일 로그를 다시 스캔해도 같은 id.
    http2 = FakeHTTP()
    c2, _, _ = _collector(tmp_path, http2)
    c2.cycle()
    assert [e["id"] for e in _steps(http2)] == first_ids


# ---------------------------------------------------------------------------
# Collector.cycle — HTTP 목킹
# ---------------------------------------------------------------------------


class FakeHTTP:
    def __init__(self, fail: bool = False):
        self.batches: list[list[dict]] = []
        self.fail = fail
        self.heartbeats = 0

    def post_batch(self, events):
        if self.fail:
            return None
        self.batches.append(events)
        return {
            "summary": {"accepted": len(events)},
            "results": [{"event_id": e["id"], "status": "accepted"} for e in events],
        }

    def post_heartbeat(self):
        self.heartbeats += 1
        return True


def _collector(tmp_path, http, *, heartbeat_seconds=3600.0, now=None):
    root = tmp_path / "sessions"
    root.mkdir(parents=True, exist_ok=True)
    state_path = tmp_path / "state.json"
    t = {"now": now if now is not None else NOW}
    c = CodexCollector(
        base_url="http://localhost:9",
        token="tok",
        data_dir=root,
        state_path=state_path,
        heartbeat_seconds=heartbeat_seconds,
        max_sessions=50,
        http=http,
        clock=lambda: t["now"],
    )
    return c, root, t


def _types(events):
    return [e["type"] for e in events]


def _steps(http):
    return [e for b in http.batches for e in b if e["type"] == "run_step"]


def _sess_entries(i: int = 100, o: int = 40):
    return [
        _meta(),
        _msg("user", "hello task"),
        _msg("assistant", "working"),
        _token_count(i, o),
    ]


def test_cycle_first_emit(tmp_path):
    http = FakeHTTP()
    c, root, _ = _collector(tmp_path, http)
    _write_rollout(root, _sess_entries())

    counts = c.cycle()
    assert counts["sessions"] == 1
    assert len(http.batches) == 1
    events = http.batches[0]
    types = _types(events)
    assert "session_started" in types
    assert "run_state_changed" in types
    assert "usage_reported" in types
    rsc = next(e for e in events if e["type"] == "run_state_changed")
    assert rsc["payload"]["status"] == "running"
    assert rsc["session_id"] == UUID and rsc["run_id"] == UUID
    assert rsc["payload"]["client_name"] == "codex"
    assert rsc["payload"]["provider_family"] == "openai"
    assert rsc["payload"]["surface"] == "codex-cli"
    assert rsc["project_id"] == "proj"
    assert rsc["payload"]["response_model"] == "gpt-5"
    usage = next(e for e in events if e["type"] == "usage_reported")
    assert usage["payload"]["usage"]["input_tokens"] == 100
    assert usage["payload"]["usage"]["output_tokens"] == 40
    assert all(e["id"].startswith("codex-") for e in events)
    assert c.state.sessions[UUID].seq >= 3


def test_cycle_no_change_skips(tmp_path):
    http = FakeHTTP()
    c, root, t = _collector(tmp_path, http)
    _write_rollout(root, _sess_entries())
    c.cycle()
    n_batches = len(http.batches)
    t["now"] += 5
    counts = c.cycle()
    assert counts["skipped"] == 1
    assert len(http.batches) == n_batches


def test_cycle_heartbeat_reemits(tmp_path):
    http = FakeHTTP()
    c, root, t = _collector(tmp_path, http, heartbeat_seconds=10.0)
    _write_rollout(root, [_meta(), _msg("user", "hi")])
    c.cycle()
    t["now"] += 20
    counts = c.cycle()
    assert counts["emitted"] == 1
    assert _types(http.batches[-1]) == ["run_state_changed"]


def test_cycle_usage_delta_only(tmp_path):
    http = FakeHTTP()
    c, root, t = _collector(tmp_path, http)
    _write_rollout(root, _sess_entries(100, 50))
    c.cycle()
    # token_count 누적값 증가 — 마지막 total_token_usage만 취한다
    _write_rollout(root, _sess_entries(130, 70))
    t["now"] = NOW
    counts = c.cycle()
    assert counts["usage"] == 1
    last = http.batches[-1]
    usage_events = [e for e in last if e["type"] == "usage_reported"]
    assert len(usage_events) == 1
    u = usage_events[0]["payload"]["usage"]
    # 델타만 — 130-100=30, 70-50=20
    assert u["input_tokens"] == 30
    assert u["output_tokens"] == 20


def test_cycle_session_ended_once_and_reappear(tmp_path):
    http = FakeHTTP()
    c, root, t = _collector(tmp_path, http)
    path = _write_rollout(root, [_meta(), _msg("user", "hi")])
    c.cycle()
    base_batches = len(http.batches)

    path.unlink()
    t["now"] += 5
    counts = c.cycle()
    assert counts["ended"] == 1
    last = http.batches[-1]
    assert _types(last) == ["session_ended"]
    assert c.state.sessions[UUID].ended is True

    t["now"] += 5
    c.cycle()
    assert len(http.batches) == base_batches + 1

    _write_rollout(root, [_meta(), _msg("user", "hi again")])
    t["now"] += 5
    c.cycle()
    last = http.batches[-1]
    assert "session_started" in _types(last)
    assert c.state.sessions[UUID].ended is False


def test_cycle_post_failure_rolls_back(tmp_path):
    http = FakeHTTP(fail=True)
    c, root, _ = _collector(tmp_path, http)
    _write_rollout(root, [_meta(), _msg("user", "hi")])
    c.cycle()
    assert http.batches == []
    assert c.state.sessions[UUID].seq == 0
    http.fail = False
    c.cycle()
    events = http.batches[0]
    ids = [e["id"] for e in events]
    assert len(ids) == len(set(ids))
    assert all(i.startswith("codex-") for i in ids)


def test_cycle_multiple_sessions_isolated(tmp_path):
    http = FakeHTTP()
    c, root, _ = _collector(tmp_path, http)
    for i, stem in enumerate(
        ("aaaa1111-1111-4111-8111-111111111111", "bbbb2222-2222-4222-8222-222222222222")
    ):
        _write_rollout(
            root,
            [_meta(), _msg("user", f"task {i}")],
            name=f"rollout-2026-11-27T00-0{i}-00-{stem}.jsonl",
        )
    c.cycle()
    events = http.batches[0]
    sessions = {e["session_id"] for e in events}
    assert len(sessions) == 2
    for s in sessions:
        assert c.state.sessions[s].seq > 0


# ---------------------------------------------------------------------------
# .zst 압축 rollout — 상한/deadline 회귀
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd binary required")
def test_zstd_edges_size_cap_returns_partial(tmp_path, monkeypatch):
    """압축 해제 총량이 상한을 넘으면 프로세스를 kill하고 부분 head/tail 반환."""
    monkeypatch.setattr("connector.codex_collector._ZSTD_MAX_DECOMPRESSED_BYTES", 4096)
    src = tmp_path / "big.jsonl"
    # ~40KB 비압축 — 상한(4KB)을 확실히 초과
    src.write_bytes(b'{"type":"x","pad":"' + b"y" * 900 + b'"}\n' * 40)
    zpath = tmp_path / "big.jsonl.zst"
    zstd = shutil.which("zstd")
    assert zstd is not None
    subprocess.run(  # noqa: S603 - 테스트 전용, 고정 argv
        [zstd, "-q", "-f", "-o", str(zpath), str(src)],
        check=True,
    )
    head, tail = _zstd_edges(zpath, 1024, 1024)
    assert head.startswith(b'{"type"')
    assert len(head) <= 1024
    assert len(tail) <= 1024


@pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd binary required")
def test_zst_rollout_scanned_with_cap(tmp_path, monkeypatch):
    """상한 초과 zst도 세션을 놓치지 않고 스캔된다 (부분 head/tail)."""
    monkeypatch.setattr("connector.codex_collector._ZSTD_MAX_DECOMPRESSED_BYTES", 4096)
    root = tmp_path / "sessions"
    src = tmp_path / "roll.jsonl"
    lines = [_meta(), _msg("user", "zst task")]
    # 패딩으로 상한 초과 유도
    lines += [{"type": "x", "pad": "z" * 900} for _ in range(40)]
    src.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    zpath = root / "2026" / "11" / "27" / f"rollout-{UUID}.jsonl.zst"
    zpath.parent.mkdir(parents=True)
    zstd = shutil.which("zstd")
    assert zstd is not None
    subprocess.run(  # noqa: S603 - 테스트 전용, 고정 argv
        [zstd, "-q", "-f", "-o", str(zpath), str(src)],
        check=True,
    )
    states = scan_codex(root, NOW)
    assert len(states) == 1
    assert states[0].session_key == UUID
