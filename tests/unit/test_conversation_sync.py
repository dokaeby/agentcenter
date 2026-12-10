"""대화 전송(수집기) 단위 테스트 — 추출, 확정 턴 규칙, 재시도, 분할, 제외, 마스킹 (1209-SV03)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from connector import conversation_extract as cx
from connector import conversation_sync as cs

SECRET = "sk-abcdef1234567890ABCD"


class FakeHTTP:
    """CollectorHTTP.post_json 대역 — 응답을 스크립트로 준다."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.mode = "ok"  # ok | offline | server_error | reject_all

    def post_json(self, path, payload, *, idempotency_key=None):
        self.calls.append({"path": path, "body": payload, "key": idempotency_key})
        if self.mode == "offline":
            return 0, None
        if self.mode == "server_error":
            return 500, None
        results = []
        for t in payload["turns"]:
            if self.mode == "reject_all":
                results.append({"turn_key": t["turn_key"], "status": "rejected", "reason": "bad"})
            else:
                results.append({"turn_key": t["turn_key"], "status": "inserted"})
        return 200, {"results": results}


def _claude_session(root: Path, name: str, turns: int, secret_in_first: bool = False) -> Path:
    d = root / "proj-a"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{name}.jsonl"
    lines = []
    for i in range(1, turns + 1):
        text = f"질문 {i}" + (f" 키는 {SECRET}" if secret_in_first and i == 1 else "")
        lines.append({"type": "user", "sessionId": name, "timestamp": f"2026-12-09T0{i}:00:00Z",
                      "message": {"content": text}})
        lines.append({"type": "assistant", "sessionId": name,
                      "message": {"content": [{"type": "text", "text": f"안내 {i}"}]}})
        lines.append({"type": "assistant", "sessionId": name,
                      "message": {"content": [{"type": "text", "text": f"답변 {i}"}]}})
    p.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
    return p


def _sync(tmp_path, http, clock, **kw):
    roots = {"claude": tmp_path / "claude", "codex": tmp_path / "none", "antigravity": []}
    return cs.ConversationSync(http, tmp_path / "state", roots=roots, clock=clock,
                               settle_seconds=300, **kw), roots


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_upload_is_off_by_default():
    assert cs.upload_enabled({}) is False
    assert cs.upload_enabled({cs.UPLOAD_ENV: "1"}) is True


def test_last_turn_waits_until_settled_then_sends_once(tmp_path):
    p = _claude_session(tmp_path / "claude", "s1", 3)
    clock = Clock(p.stat().st_mtime + 10)  # 방금 바뀜
    http = FakeHTTP()
    sync, _ = _sync(tmp_path, http, clock)
    stats = sync.cycle()
    sent = [t["turn_key"] for c in http.calls for t in c["body"]["turns"]]
    assert len(sent) == 2 and stats["deferred"] >= 1  # 마지막 턴은 보류
    clock.t += 400  # 300초 이상 변화 없음
    sync.cycle()
    sent = [t["turn_key"] for c in http.calls for t in c["body"]["turns"]]
    assert len(sent) == 3 and len(set(sent)) == 3
    n = len(http.calls)
    sync.cycle()
    assert len(http.calls) == n  # 더 보낼 것 없음


def test_payload_content_and_masking(tmp_path):
    p = _claude_session(tmp_path / "claude", "s2", 1, secret_in_first=True)
    http = FakeHTTP()
    sync, _ = _sync(tmp_path, http, Clock(p.stat().st_mtime + 1000))
    sync.cycle()
    body = http.calls[0]["body"]
    assert body["session_id"] == "s2" and body["client_name"] == "claude-unknown"
    t = body["turns"][0]
    assert SECRET not in json.dumps(body, ensure_ascii=False)
    assert t["commentary_text"] == ["안내 1"] and t["final_answer_text"] == "답변 1"
    assert http.calls[0]["key"].startswith("conv-")


def test_offline_retry_with_backoff_then_success(tmp_path):
    p = _claude_session(tmp_path / "claude", "s3", 2)
    clock = Clock(p.stat().st_mtime + 1000)
    http = FakeHTTP()
    http.mode = "offline"
    sync, _ = _sync(tmp_path, http, clock)
    assert sync.cycle()["sessions"] == 1
    assert sync.last_error == "HTTP 0"
    calls = len(http.calls)
    sync.cycle()  # 백오프 중이라 호출하지 않는다
    assert len(http.calls) == calls
    http.mode = "ok"
    clock.t += 4000  # 백오프 만료
    sync.cycle()
    assert sum(len(c["body"]["turns"]) for c in http.calls[calls:]) == 2
    # 재시작해도 상태가 이어져 다시 보내지 않는다
    again, _ = _sync(tmp_path, http, clock)
    n = len(http.calls)
    again.cycle()
    assert len(http.calls) == n


def test_server_error_is_retried(tmp_path):
    p = _claude_session(tmp_path / "claude", "s4", 1)
    clock = Clock(p.stat().st_mtime + 1000)
    http = FakeHTTP()
    http.mode = "server_error"
    sync, _ = _sync(tmp_path, http, clock)
    sync.cycle()
    http.mode = "ok"
    clock.t += 4000
    sync.cycle()
    assert http.calls[-1]["body"]["turns"][0]["turn_key"]


def test_large_session_is_split(tmp_path):
    p = _claude_session(tmp_path / "claude", "s5", 5)
    http = FakeHTTP()
    sync, _ = _sync(tmp_path, http, Clock(p.stat().st_mtime + 1000), max_turns=2)
    sync.cycle()
    sizes = [len(c["body"]["turns"]) for c in http.calls]
    assert sizes == [2, 2, 1]
    assert len({c["key"] for c in http.calls}) == 3


def test_exclude_tool_and_path(tmp_path):
    p = _claude_session(tmp_path / "claude", "s6", 1)
    now = Clock(p.stat().st_mtime + 1000)
    http = FakeHTTP()
    sync, _ = _sync(tmp_path, http, now, excluded_tools={"claude"})
    sync.cycle()
    assert http.calls == []
    http2 = FakeHTTP()
    sync2, _ = _sync(tmp_path / "x", http2, now, excluded_paths=["proj-a"])
    sync2._roots = {"claude": tmp_path / "claude", "codex": tmp_path / "none", "antigravity": []}
    sync2.cycle()
    assert http2.calls == []


def test_rejected_turn_is_not_resent_unless_changed(tmp_path):
    p = _claude_session(tmp_path / "claude", "s7", 1)
    clock = Clock(p.stat().st_mtime + 1000)
    http = FakeHTTP()
    http.mode = "reject_all"
    sync, _ = _sync(tmp_path, http, clock)
    sync.cycle()
    n = len(http.calls)
    sync.cycle()
    assert len(http.calls) == n


def test_changed_answer_is_resent(tmp_path):
    p = _claude_session(tmp_path / "claude", "s8", 1)
    clock = Clock(p.stat().st_mtime + 1000)
    http = FakeHTTP()
    sync, _ = _sync(tmp_path, http, clock)
    sync.cycle()
    with p.open("a", encoding="utf-8") as f:
        extra = {"type": "assistant", "sessionId": "s8",
                 "message": {"content": [{"type": "text", "text": "추가 답변"}]}}
        f.write("\n" + json.dumps(extra, ensure_ascii=False))
    clock.t = p.stat().st_mtime + 1000
    sync.cycle()
    assert http.calls[-1]["body"]["turns"][0]["final_answer_text"] == "추가 답변"


def test_custom_title_secret_is_masked(tmp_path):
    p = _claude_session(tmp_path / "claude", "s9", 1)
    with p.open("a", encoding="utf-8") as f:
        f.write("\n" + json.dumps(
            {"type": "custom-title", "sessionId": "s9",
             "customTitle": f"배포 토큰 {SECRET} password=hunter2"},
            ensure_ascii=False))
    session = cx.extract_claude(p)
    assert session["title"]
    assert SECRET not in session["title"] and "hunter2" not in session["title"]
    http = FakeHTTP()
    sync, _ = _sync(tmp_path, http, Clock(p.stat().st_mtime + 1000))
    sync.cycle()
    raw = json.dumps(http.calls[0]["body"], ensure_ascii=False)
    assert SECRET not in raw and "hunter2" not in raw


def _agy_brain(root: Path, name: str) -> Path:
    d = root / name / "logs"
    d.mkdir(parents=True)
    (d / "transcript.jsonl").write_text("", encoding="utf-8")
    return root / name


def test_antigravity_symlinked_session_is_skipped(tmp_path):
    base = tmp_path / "agy"
    brain = base / "brain"
    brain.mkdir(parents=True)
    outside = tmp_path / "outside"
    normal = _agy_brain(brain, "normal")
    _agy_brain(outside, "hidden")
    (brain / "link").symlink_to(outside, target_is_directory=True)
    leak = brain / "leak"
    (leak / "logs").mkdir(parents=True)
    (leak / "logs" / "transcript.jsonl").symlink_to(
        outside / "hidden" / "logs" / "transcript.jsonl")
    roots = {"claude": tmp_path / "none-claude", "codex": tmp_path / "none-codex",
             "antigravity": [base]}
    srcs = list(cs.discover(set(), [], roots=roots))
    assert [s.key for s in srcs] == ["normal"]
    assert srcs[0].path.resolve() == (normal / "logs" / "transcript.jsonl").resolve()


# ---- 추출기: 수정 전 추출기와 같은 결과(복사본이 있을 때만) ----
SAMPLES = Path(__file__).resolve().parents[2] / "data" / "ss01-samples"


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\[REDACTED\]|\*\*\*", "#", t)).strip()


def _view(turns):
    return [(_norm(t["user"]["text"]), t["status"],
             _norm("\n\n".join(a["text"] for a in t["answers"] if a["kind"] == "final_answer")),
             sum(1 for a in t["answers"] if a["kind"] == "commentary")) for t in turns]


@pytest.mark.skipif(not (SAMPLES / "normalized").is_dir(), reason="SS01 복사본 없음")
def test_extractor_matches_ss01_normalized_results():
    checked = 0
    for f in sorted((SAMPLES / "claude").glob("*.jsonl")):
        new = cx.extract_claude(f)
        old = SAMPLES / "normalized" / f"claude-{new['session_id'][:8]}.json"
        if old.exists():
            assert _view(new["turns"]) == _view(json.loads(old.read_text("utf-8"))["turns"])
            checked += 1
    for d in sorted((SAMPLES / "antigravity").glob("brain-*")):
        sid = d.name.removeprefix("brain-")
        old = SAMPLES / "normalized" / f"antigravity-{sid[:8]}.json"
        if not old.exists() or cx.transcript_path(d) is None:
            continue
        db = SAMPLES / "antigravity" / f"{sid}.db"
        new = cx.extract_agy(d, sid, db if db.exists() else None)
        assert _view(new["turns"]) == _view(json.loads(old.read_text("utf-8"))["turns"])
        checked += 1
    assert checked >= 1
