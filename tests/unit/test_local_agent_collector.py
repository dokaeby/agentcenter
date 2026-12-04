"""local_agent_collector 단위 테스트 — 소스 집계, 호스트 세션,
프로세스 스캔, identity 복원, 상태 diff, redaction, HTTP 목킹."""

from __future__ import annotations

import json
import time
from pathlib import Path

import connector.local_agent_collector as lac
from connector.collector_common import SessionSnapshot
from connector.local_agent_collector import (
    LocalAgentCollector,
    LocalSource,
    _comm_basename,
    _hostname,
    _process_names,
    default_sources,
    scan_agent_processes,
)

NOW = time.time()


def _snap(key: str, *, status: str = "rest", title: str = "", doing: str = "", **kw):
    return SessionSnapshot(
        session_key=key,
        title=title,
        status=status,
        doing=doing,
        event_at=kw.pop("event_at", ""),
        **kw,
    )


def _src(name: str = "claude", scanner=None, *, root: Path | None = None) -> LocalSource:
    return LocalSource(
        name=name,
        root=root or Path("/nonexistent"),
        scanner=scanner or (lambda r, n, *, max_sessions=50: []),
    )


# ---------------------------------------------------------------------------
# scan — 소스 집계 + 호스트 세션
# ---------------------------------------------------------------------------


def test_scan_aggregates_sessions_and_host(tmp_path):
    def claude_scan(root, now, *, max_sessions=50):
        return [
            _snap("s1", status="working", title="fix bug", doing="editing"),
            _snap("s2", status="rest"),
        ]

    def codex_scan(root, now, *, max_sessions=50):
        return [_snap("c9", status="decision")]

    c = LocalAgentCollector(
        base_url="http://localhost:9",
        token="t",
        data_dir=tmp_path,
        state_path=tmp_path / "state.json",
        sources=[_src("claude", claude_scan), _src("codex", codex_scan)],
        process_scanner=lambda: {"Claude", "Codex", "not-an-agent"},
        hostname="testhost",
        http=_FakeHTTP(),
    )
    states = c._scan_sessions(NOW)
    keys = [s.session_key for s in states]
    # 도구 접두사 적용 + 호스트 세션 항상 존재
    assert "claude:s1" in keys and "claude:s2" in keys and "codex:c9" in keys
    host = next(s for s in states if s.session_key.startswith("local:host:"))
    assert host.session_key == "local:host:testhost"
    assert host.title == "testhost"
    # 집계 상태: decision이 가장 강한 신호
    assert host.status == "decision"
    assert "claude×2" in host.doing and "codex×1" in host.doing
    # 프로세스는 소문자 basename 매칭 — "not-an-agent"는 제외
    assert "claude,codex" in host.doing
    assert "not-an-agent" not in host.doing
    assert host.project  # platform 정보


def test_scan_source_failure_isolated(tmp_path):
    def boom(root, now, *, max_sessions=50):
        raise RuntimeError("source exploded")

    c = LocalAgentCollector(
        base_url="http://localhost:9",
        token="t",
        data_dir=tmp_path,
        state_path=tmp_path / "state2.json",
        sources=[
            _src("claude", boom),
            _src("devin", lambda r, n, *, max_sessions=50: [_snap("d1")]),
        ],
        process_scanner=lambda: set(),
        hostname="h",
        http=_FakeHTTP(),
    )
    states = c._scan_sessions(NOW)
    keys = [s.session_key for s in states]
    assert "devin:d1" in keys
    assert any(k.startswith("local:host:") for k in keys)


def test_scan_no_sessions_still_emits_host(tmp_path):
    c = LocalAgentCollector(
        base_url="http://localhost:9",
        token="t",
        data_dir=tmp_path,
        state_path=tmp_path / "state3.json",
        sources=[_src("claude")],
        process_scanner=lambda: set(),
        hostname="quiet-host",
        http=_FakeHTTP(),
    )
    states = c._scan_sessions(NOW)
    assert len(states) == 1
    host = states[0]
    assert host.session_key == "local:host:quiet-host"
    assert host.status == "rest"
    assert "sessions none" in host.doing
    assert "procs -" in host.doing


def test_scan_strips_usage_fields(tmp_path):
    """토큰/요청/도구 카운터는 None으로 내려 usage_reported 이중 집계를 막는다."""

    def scan(root, now, *, max_sessions=50):
        return [
            _snap(
                "s1",
                tokens_in=100,
                tokens_out=50,
                requests=3,
                tool_calls=7,
            )
        ]

    c = LocalAgentCollector(
        base_url="http://localhost:9",
        token="t",
        data_dir=tmp_path,
        state_path=tmp_path / "state4.json",
        sources=[_src("claude", scan)],
        process_scanner=lambda: set(),
        hostname="h",
        http=_FakeHTTP(),
    )
    states = c._scan_sessions(NOW)
    s = next(x for x in states if x.session_key == "claude:s1")
    assert s.tokens_in is None and s.tokens_out is None
    assert s.requests is None and s.tool_calls is None


def test_scan_aggregate_status_priority(tmp_path):
    """working만 있으면 working, 아무것도 없으면 rest."""

    def scan(root, now, *, max_sessions=50):
        return [_snap("w1", status="working")]

    c = LocalAgentCollector(
        base_url="http://localhost:9",
        token="t",
        data_dir=tmp_path,
        state_path=tmp_path / "state5.json",
        sources=[_src("claude", scan)],
        process_scanner=lambda: set(),
        hostname="h",
        http=_FakeHTTP(),
    )
    host = c._scan_sessions(NOW)[-1]
    assert host.status == "working"


# ---------------------------------------------------------------------------
# 프로세스 스캔
# ---------------------------------------------------------------------------


def test_comm_basename():
    assert _comm_basename("/opt/homebrew/bin/Claude") == "claude"
    assert _comm_basename("  codex  ") == "codex"
    assert _comm_basename("/usr/bin/python3") == "python3"


def test_proc_comm_names(tmp_path):
    for pid, comm in (("101", "claude"), ("102", "/usr/bin/python3"), ("x", "codex")):
        d = tmp_path / pid
        d.mkdir()
        (d / "comm").write_text(comm + "\n", encoding="utf-8")
    (tmp_path / "notapid").mkdir()
    names = lac._proc_comm_names(tmp_path)
    assert names == {"claude", "python3"}  # 'x'는 pid가 아니므로 comm을 읽지 않는다


def test_scan_agent_processes_proc_root(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCENTER_LOCAL_PROCESS_NAMES", "")
    for pid, comm in (("1", "claude"), ("2", "node"), ("3", "devin")):
        d = tmp_path / pid
        d.mkdir()
        (d / "comm").write_text(comm, encoding="utf-8")
    out = scan_agent_processes(proc_root=tmp_path)
    assert out == {"claude", "devin"}  # node는 기본 대상이 아니다


def test_scan_agent_processes_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCENTER_LOCAL_PROCESS_NAMES", "node, MyAgent ")
    for pid, comm in (("1", "node"), ("2", "myagent"), ("3", "claude")):
        d = tmp_path / pid
        d.mkdir()
        (d / "comm").write_text(comm, encoding="utf-8")
    out = scan_agent_processes(proc_root=tmp_path)
    assert out == {"node", "myagent"}


def test_scan_agent_processes_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCENTER_LOCAL_PROCESS_NAMES", "none")
    d = tmp_path / "1"
    d.mkdir()
    (d / "comm").write_text("claude", encoding="utf-8")
    assert scan_agent_processes(proc_root=tmp_path) == set()


def test_scan_agent_processes_ps_fallback(tmp_path, monkeypatch):
    """proc_root가 디렉터리가 아니면 ps 폴백 — comm만 파싱한다."""
    monkeypatch.setattr(lac, "_ps_comm_names", lambda: {"claude", "vim", "codex"})
    out = scan_agent_processes(proc_root=tmp_path / "no-such-dir")
    assert out == {"claude", "codex"}


def test_process_names_default_and_none(monkeypatch):
    monkeypatch.delenv("AGENTCENTER_LOCAL_PROCESS_NAMES", raising=False)
    names = _process_names()
    # 세션 소스 도구 + 프로세스 전용 도구(amp/cursor-agent 등) 포함
    assert {"claude", "codex", "gemini", "devin", "opencode", "goose", "crush"} <= names
    assert {"amp", "cursor-agent", "plandex", "aider", "cline"} <= names
    monkeypatch.setenv("AGENTCENTER_LOCAL_PROCESS_NAMES", "off")
    assert _process_names() == frozenset()


def test_hostname_sanitized(monkeypatch):
    monkeypatch.setattr(lac.socket, "gethostname", lambda: "MacBook-Pro.local")
    assert _hostname() == "MacBook-Pro"
    monkeypatch.setattr(lac.socket, "gethostname", lambda: "bad host!")
    assert _hostname() == "bad-host-"
    monkeypatch.setattr(lac.socket, "gethostname", lambda: (_ for _ in ()).throw(OSError()))
    assert _hostname() == "localhost"


# ---------------------------------------------------------------------------
# default_sources / env 필터
# ---------------------------------------------------------------------------


def test_default_sources_env_filter(monkeypatch):
    monkeypatch.delenv("AGENTCENTER_LOCAL_SOURCES", raising=False)
    names = {s.name for s in default_sources()}
    assert names == {"claude", "codex", "gemini", "devin", "opencode", "goose", "crush"}
    monkeypatch.setenv("AGENTCENTER_LOCAL_SOURCES", "claude, codex")
    assert {s.name for s in default_sources()} == {"claude", "codex"}
    monkeypatch.setenv("AGENTCENTER_LOCAL_SOURCES", "bogus,devin")
    assert {s.name for s in default_sources()} == {"devin"}


def test_source_identities_match_dedicated_collectors():
    """_SOURCE_SPECS의 identity는 전용 커넥터 클래스 속성과 정확히 같아야 한다.

    서버는 (org, machine, payload.client_name)으로 agent를 해석하므로
    한 필드라도 어긋나면 로컬 수집 세션이 전용 커넥터와 다른 agent/session에
    귀속돼 관측이 분리된다(gemini client_name="gemini"→"antigravity" 사례)."""
    from connector.claude_code_collector import ClaudeCodeCollector
    from connector.codex_collector import CodexCollector
    from connector.devin_collector import DevinCollector
    from connector.gemini_collector import GeminiCollector

    dedicated = {
        "claude": ClaudeCodeCollector,
        "codex": CodexCollector,
        "gemini": GeminiCollector,
        "devin": DevinCollector,
    }
    for spec in lac._SOURCE_SPECS:
        cls = dedicated.get(spec.name)
        if cls is None:
            # 전용 커넥터가 없는 신규 소스(opencode/goose/crush)는
            # local_agent_collector 자체 identity가 단일 기준이다.
            assert lac._TOOL_IDENTITIES[spec.name] == (
                spec.client_name,
                spec.provider_family,
                spec.surface,
                spec.evidence,
            )
            continue
        cls = dedicated[spec.name]
        assert (spec.client_name, spec.provider_family, spec.surface, spec.evidence) == (
            cls.client_name,
            cls.provider_family,
            cls.surface,
            cls.evidence,
        ), spec.name
        assert lac._TOOL_IDENTITIES[spec.name] == (
            spec.client_name,
            spec.provider_family,
            spec.surface,
            spec.evidence,
        )


def test_default_sources_dir_override(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTCENTER_LOCAL_SOURCES", "claude")
    monkeypatch.setenv("CLAUDE_PROJECTS_DIR", str(tmp_path / "custom"))
    (src,) = default_sources()
    assert src.root == tmp_path / "custom"


# ---------------------------------------------------------------------------
# Collector.cycle — identity 복원 + diff + HTTP 목킹
# ---------------------------------------------------------------------------


class _FakeHTTP:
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


def _collector(tmp_path, http, *, sources=None, now=None, **kw):
    t = {"now": now if now is not None else NOW}
    c = LocalAgentCollector(
        base_url="http://localhost:9",
        token="tok",
        data_dir=tmp_path,
        state_path=tmp_path / "state.json",
        sources=sources if sources is not None else [_src("claude")],
        process_scanner=kw.pop("process_scanner", lambda: {"claude"}),
        hostname=kw.pop("hostname", "testhost"),
        # 기본 테스트에서는 host_metric emit을 끈다 — 주기 테스트는
        # health_seconds를 명시한다.
        health_seconds=kw.pop("health_seconds", 0.0),
        http=http,
        clock=lambda: t["now"],
        **kw,
    )
    return c, t


def _all_events(http):
    return [e for batch in http.batches for e in batch]


def test_cycle_first_emit_identity(tmp_path):
    http = _FakeHTTP()
    src = _src(
        "claude",
        lambda r, n, *, max_sessions=50: [
            _snap("uuid-1", status="working", title="fix flaky test", doing="editing")
        ],
    )
    c, _ = _collector(tmp_path, http, sources=[src])
    counts = c.cycle()
    # 세션 1 + 호스트 1
    assert counts["sessions"] == 2
    events = _all_events(http)
    types = [e["type"] for e in events]
    assert types.count("session_started") == 2
    assert types.count("run_state_changed") == 2

    sess = next(
        e for e in events if e["session_id"] == "uuid-1" and e["type"] == "run_state_changed"
    )
    assert sess["payload"]["client_name"] == "claude-code"
    assert sess["payload"]["provider_family"] == "anthropic"
    assert sess["payload"]["surface"] == "claude-code"
    assert sess["payload"]["status"] == "running"
    # 이벤트 id는 local- 접두사 — 전용 커넥터 이벤트와 dedupe 키가 다르다
    assert sess["id"].startswith("local-")

    host = next(e for e in events if e["session_id"].startswith("host:"))
    assert host["payload"]["client_name"] == "local-agent"
    assert host["payload"]["provider_family"] == "local"
    assert host["payload"]["surface"] == "local-host"
    assert "sessions claude×1" in host["payload"]["doing"]
    assert "procs claude" in host["payload"]["doing"]


def test_cycle_per_tool_identities(tmp_path):
    http = _FakeHTTP()
    sources = [
        _src("claude", lambda r, n, *, max_sessions=50: [_snap("a")]),
        _src("devin", lambda r, n, *, max_sessions=50: [_snap("b")]),
    ]
    # 두 번째 소스의 identity도 실제 devin 값이어야 한다 — _src 헬퍼는
    # name 기준 identity를 쓰므로 devin은 cognition/devin-cli.
    c, _ = _collector(tmp_path, http, sources=sources)
    c.cycle()
    events = _all_events(http)
    by_sid = {e["session_id"]: e for e in events if e["type"] == "session_started"}
    assert by_sid["a"]["payload"]["client_name"] == "claude-code"
    assert by_sid["b"]["payload"]["client_name"] == "devin"
    assert by_sid["b"]["payload"]["provider_family"] == "cognition"


def test_cycle_no_change_skips_but_host_heartbeat(tmp_path):
    http = _FakeHTTP()
    src = _src("claude", lambda r, n, *, max_sessions=50: [_snap("s1")])
    c, t = _collector(tmp_path, http, sources=[src], heartbeat_seconds=10.0)
    c.cycle()
    n_batches = len(http.batches)
    t["now"] += 5  # heartbeat 미도래, 변화 없음
    counts = c.cycle()
    assert counts["skipped"] == 2  # 세션 + 호스트 모두 스킵
    assert len(http.batches) == n_batches
    t["now"] += 10  # heartbeat 도래 → run_state_changed 재emit
    counts = c.cycle()
    assert counts["emitted"] == 2
    last = http.batches[-1]
    assert sorted(e["type"] for e in last) == ["run_state_changed", "run_state_changed"]


def test_cycle_host_status_follows_sessions(tmp_path):
    """세션 상태 변화가 호스트 doing/status 시그니처를 바꿔 emit을 유발한다."""
    state = {"snap": _snap("s1", status="rest")}

    def scan(root, now, *, max_sessions=50):
        return [state["snap"]]

    http = _FakeHTTP()
    c, t = _collector(tmp_path, http, sources=[_src("claude", scan)])
    c.cycle()
    t["now"] += 1
    state["snap"] = _snap("s1", status="working", doing="busy")
    c.cycle()
    host_events = [
        e
        for e in _all_events(http)
        if e["session_id"].startswith("host:") and e["type"] == "run_state_changed"
    ]
    assert host_events[-1]["payload"]["status"] == "running"


def test_cycle_session_ended(tmp_path):
    state = {"alive": True}

    def scan(root, now, *, max_sessions=50):
        return [_snap("s1")] if state["alive"] else []

    http = _FakeHTTP()
    c, t = _collector(tmp_path, http, sources=[_src("claude", scan)])
    c.cycle()
    state["alive"] = False
    t["now"] += 5
    counts = c.cycle()
    assert counts["ended"] == 1
    ended = [e for e in _all_events(http) if e["type"] == "session_ended"]
    assert ended and ended[0]["session_id"] == "s1"
    # ended 이벤트도 원래 도구 identity를 유지한다
    assert ended[0]["payload"]["client_name"] == "claude-code"


def test_cycle_no_usage_reported(tmp_path):
    """토큰이 있어도 strip되므로 usage_reported는 절대 emit되지 않는다."""

    def scan(root, now, *, max_sessions=50):
        return [
            _snap(
                "s1",
                tokens_in=10,
                tokens_out=5,
                requests=1,
                tool_calls=2,
            )
        ]

    http = _FakeHTTP()
    c, _ = _collector(tmp_path, http, sources=[_src("claude", scan)])
    c.cycle()
    assert all(e["type"] != "usage_reported" for e in _all_events(http))


def test_cycle_post_failure_rolls_back(tmp_path):
    http = _FakeHTTP(fail=True)
    src = _src("claude", lambda r, n, *, max_sessions=50: [_snap("s1")])
    c, _ = _collector(tmp_path, http, sources=[src])
    c.cycle()
    assert http.batches == []
    assert c.state.sessions["claude:s1"].seq == 0
    http.fail = False
    c.cycle()
    ids = [e["id"] for e in _all_events(http)]
    assert len(ids) == len(set(ids))
    assert all(i.startswith("local-") for i in ids)


def test_cycle_redaction_in_payload(tmp_path):
    """제목/doing에 섞인 비밀값은 _clip 마스킹으로 payload에 새지 않는다."""
    secret_title = "fix bug with api_key=sk-abcdefghijklmnop and token=ghp_abcdefghijklmnop"

    def scan(root, now, *, max_sessions=50):
        return [_snap("s1", title=secret_title, doing="using sk-zzz999999999999")]

    http = _FakeHTTP()
    c, _ = _collector(tmp_path, http, sources=[_src("claude", scan)])
    c.cycle()
    blob = json.dumps(_all_events(http), ensure_ascii=False)
    assert "sk-abcdefghijklmnop" not in blob
    assert "ghp_abcdefghijklmnop" not in blob
    assert "sk-zzz999999999999" not in blob
    assert "***" in blob


def test_chunked_http_splits_merges_and_fails_closed(tmp_path):
    """서버 배치 상한 초과 방지 — 큰 배치를 chunk_size로 분할하고,
    중간 청크 실패 시 None을 반환해 엔진 전체 롤백에 맡긴다."""
    inner = _FakeHTTP()
    http = lac._ChunkedHTTP(inner, chunk_size=2)
    events = [{"id": f"e{i}"} for i in range(5)]
    resp = http.post_batch(events)
    assert [len(b) for b in inner.batches] == [2, 2, 1]
    assert resp is not None and len(resp["results"]) == 5

    inner2 = _FakeHTTP(fail=True)
    http2 = lac._ChunkedHTTP(inner2, chunk_size=2)
    assert http2.post_batch(events) is None

    # 상한 이하 배치는 래핑 없이 그대로 통과
    inner3 = _FakeHTTP()
    http3 = lac._ChunkedHTTP(inner3, chunk_size=100)
    http3.post_batch(events[:2])
    assert inner3.batches == [events[:2]]


def test_cycle_heartbeat_posts(tmp_path):
    http = _FakeHTTP()
    c, t = _collector(tmp_path, http, heartbeat_seconds=5.0)
    c.maybe_heartbeat()
    assert http.heartbeats == 1
    # 주기 미만 — 재호출해도 안 보냄
    t["now"] += 1
    c.maybe_heartbeat()
    assert http.heartbeats == 1
    t["now"] += 10
    c.maybe_heartbeat()
    assert http.heartbeats == 2


def test_cycle_host_only_when_all_sources_empty(tmp_path):
    """소스가 전부 비어도 호스트 세션 하나는 emit된다 — 머신 생존 신호."""
    http = _FakeHTTP()
    c, _ = _collector(tmp_path, http)
    counts = c.cycle()
    assert counts["sessions"] == 1
    events = _all_events(http)
    assert all(e["session_id"].startswith("host:") for e in events)
    assert "session_started" in [e["type"] for e in events]


def test_state_roundtrip_preserves_internal_keys(tmp_path):
    http = _FakeHTTP()
    src = _src("claude", lambda r, n, *, max_sessions=50: [_snap("s1")])
    state_path = tmp_path / "state.json"
    c, _ = _collector(tmp_path, http, sources=[src])
    c.cycle()
    # 재기동 — state에서 internal key(claude:s1)가 복원된다
    c2 = LocalAgentCollector(
        base_url="http://localhost:9",
        token="tok",
        data_dir=tmp_path,
        state_path=state_path,
        sources=[src],
        process_scanner=lambda: {"claude"},
        hostname="testhost",
        http=_FakeHTTP(),
        clock=lambda: NOW + 1,
    )
    assert "claude:s1" in c2.state.sessions
    assert "local:host:testhost" in c2.state.sessions


def test_main_requires_env(monkeypatch):
    monkeypatch.delenv("AGENTCENTER_BASE_URL", raising=False)
    monkeypatch.delenv("AGENTCENTER_CONNECTOR_TOKEN", raising=False)
    assert lac.main() == 2


# ---------------------------------------------------------------------------
# 세션 활동 신호 — event_at 전진 비교 (콘텐츠 미열람)
# ---------------------------------------------------------------------------


def test_activity_counts_sessions_with_advanced_event_at(tmp_path):
    """첫 스캔은 기준선, 두 번째 스캔에서 event_at이 전진한 세션만 active."""
    state = {"snap": _snap("s1", event_at="2024-01-01T00:00:00.000Z")}

    def scan(root, now, *, max_sessions=50):
        return [state["snap"]]

    http = _FakeHTTP()
    c, t = _collector(tmp_path, http, sources=[_src("claude", scan)])
    c.cycle()
    # 첫 관측 — active 없음
    host = next(
        e
        for e in _all_events(http)
        if e["session_id"].startswith("host:") and e["type"] == "run_state_changed"
    )
    assert "active" not in host["payload"]["doing"]

    # event_at 전진 → 다음 스캔에서 active claude×1
    state["snap"] = _snap("s1", event_at="2024-01-01T00:00:30.000Z")
    t["now"] += 31
    c.cycle()
    host_events = [
        e
        for e in _all_events(http)
        if e["session_id"].startswith("host:") and e["type"] == "run_state_changed"
    ]
    assert "active claude×1" in host_events[-1]["payload"]["doing"]


def test_activity_off_via_flag(tmp_path):
    state = {"snap": _snap("s1", event_at="2024-01-01T00:00:00.000Z")}

    def scan(root, now, *, max_sessions=50):
        return [state["snap"]]

    http = _FakeHTTP()
    c, t = _collector(tmp_path, http, sources=[_src("claude", scan)], activity_enabled=False)
    c.cycle()
    state["snap"] = _snap("s1", event_at="2024-01-01T00:00:30.000Z")
    t["now"] += 31
    c.cycle()
    for e in _all_events(http):
        assert "active" not in e["payload"].get("doing", "")


# ---------------------------------------------------------------------------
# host_metric emit — custom:host_metric, 주기 게이트, seq 롤백
# ---------------------------------------------------------------------------


def test_cycle_emits_host_metric(tmp_path):
    http = _FakeHTTP()
    c, t = _collector(
        tmp_path,
        http,
        health_seconds=300.0,
        health_probe=lambda: {"load1": 0.5, "cpu_count": 8, "mem_used_pct": 42.0},
    )
    c.cycle()
    metrics_events = [e for e in _all_events(http) if e["type"] == "custom:host_metric"]
    assert len(metrics_events) == 1
    ev = metrics_events[0]
    assert ev["session_id"].startswith("host:")
    assert ev["payload"]["client_name"] == "local-agent"
    assert ev["payload"]["metrics"]["cpu_count"] == 8
    assert ev["payload"]["metrics"]["mem_used_pct"] == 42.0

    # 주기 미만 — 재emit 없음
    t["now"] += 100
    c.cycle()
    assert len([e for e in _all_events(http) if e["type"] == "custom:host_metric"]) == 1
    # 주기 경과 — 재emit
    t["now"] += 250
    c.cycle()
    assert len([e for e in _all_events(http) if e["type"] == "custom:host_metric"]) == 2


def test_host_metric_disabled_when_seconds_zero(tmp_path):
    http = _FakeHTTP()
    c, _ = _collector(
        tmp_path,
        http,
        health_seconds=0.0,
        health_probe=lambda: {"load1": 1.0},
    )
    c.cycle()
    assert not [e for e in _all_events(http) if e["type"] == "custom:host_metric"]


def test_host_metric_empty_metrics_skipped(tmp_path):
    http = _FakeHTTP()
    c, _ = _collector(tmp_path, http, health_seconds=300.0, health_probe=lambda: {})
    c.cycle()
    assert not [e for e in _all_events(http) if e["type"] == "custom:host_metric"]


def test_host_metric_post_failure_rolls_back_seq(tmp_path):
    http = _FakeHTTP(fail=True)
    c, t = _collector(
        tmp_path,
        http,
        health_seconds=300.0,
        health_probe=lambda: {"load1": 1.0},
    )
    c.cycle()
    host_key = "local:host:testhost"
    # 호스트 세션 seq는 health emit 실패로 롤백 — session_started/run_state_changed
    # 배치도 실패했으므로 seq는 0이다.
    assert c.state.sessions[host_key].seq == 0
    http.fail = False
    # 실패해도 emit 주기는 진행된다 — 다음 주기까지 기다린다.
    t["now"] += 301
    c.cycle()
    # 복구 후 동일 seq로 재emit — 이벤트 id도 동일해 duplicate 안전
    types = [e["type"] for e in _all_events(http)]
    assert "custom:host_metric" in types


def test_collect_host_health_smoke():
    """실제 호스트에서 best-effort 수집 — 최소 disk 지표는 항상 있다."""
    metrics = lac.collect_host_health()
    assert isinstance(metrics, dict)
    # 최소 하나의 지표 그룹은 수집되어야 한다(완전 실패 환경 제외).
    assert any(k in metrics for k in ("load1", "mem_used_pct", "disk_used_pct"))
    assert all(isinstance(v, (int, float)) for v in metrics.values())
