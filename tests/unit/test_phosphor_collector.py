"""UsageHudCollector 검증 — payload 조립·report·백오프·enable 스위치."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from connector.phosphor.collector import UsageHudCollector
from connector.phosphor.models import ProviderInfo, ProviderSnapshot, UsageWindow


class FakeHTTP:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def post_json(self, path: str, payload: dict[str, Any]):
        self.posts.append((path, payload))
        return self.status, {"accepted": True}


class FakeDetector:
    def __init__(self, found: dict[str, str]) -> None:
        self._found = found

    def detected(self, specs=None) -> dict[str, str]:
        return dict(self._found)


class FakeSource:
    def __init__(self, snapshots: list[ProviderSnapshot]) -> None:
        self._snapshots = snapshots
        self.calls = 0

    def fetch(self) -> list[ProviderSnapshot]:
        self.calls += 1
        return self._snapshots


def _ok_snapshot(pid: str = "claude") -> ProviderSnapshot:
    return ProviderSnapshot(
        info=ProviderInfo.lookup(pid), state="ok",
        windows=[UsageWindow(label="5H", used_percent=50)], plan="Pro")


def _collector(tmp_path: Path, *, http=None, detected=None, sources=None,
               **kw) -> UsageHudCollector:
    interval = kw.pop("interval_seconds", 180)
    return UsageHudCollector(
        http or FakeHTTP(),
        state_dir=tmp_path / "hud",
        interval_seconds=interval,
        detector=FakeDetector(detected if detected is not None else {"claude": "bin claude"}),
        sources=sources,
        **kw,
    )


def test_payload_shape(tmp_path: Path) -> None:
    src = FakeSource([_ok_snapshot()])
    c = _collector(tmp_path, sources={"claude": src, "__custom__": None})
    payload = c.build_payload()
    assert payload["agent_version"] == "011-connector"
    assert payload["detected"] == {"claude": "bin claude"}
    assert payload["snapshots"][0]["instance"] == "claude"
    assert payload["snapshots"][0]["state"] == "ok"
    assert payload["snapshots"][0]["windows"][0]["label"] == "5H"
    # stubbed sections present but empty
    assert payload["token_daily"] == []
    assert payload["accounts"] == []
    assert payload["billing_screens"] == {}
    assert payload["devstats"] == {}
    # 자격증명/토큰 필드가 payload에 없어야 한다
    blob = json.dumps(payload)
    for forbidden in ("accessToken", "access_token", "refresh_token",
                      "refreshToken", "Authorization", "Bearer"):
        assert forbidden not in blob


def test_report_once_success_persists(tmp_path: Path) -> None:
    http = FakeHTTP(status=200)
    c = _collector(tmp_path, http=http, sources={"claude": FakeSource([_ok_snapshot()]),
                                                 "__custom__": None})
    assert c.report_once() is True
    assert http.posts[0][0] == "/api/v1/connectors/self/usage/report"
    state = json.loads((tmp_path / "hud" / "usage-hud.json").read_text())
    assert state["payload"]["snapshots"][0]["instance"] == "claude"
    assert c.last_error == "" and c._fails == 0


def test_report_once_http_failure_backoff(tmp_path: Path) -> None:
    http = FakeHTTP(status=500)
    c = _collector(tmp_path, http=http, sources={"claude": FakeSource([_ok_snapshot()]),
                                                 "__custom__": None})
    assert c.report_once() is False
    assert c._fails == 1 and c.last_error == "HTTP 500"
    # 상태 파일은 성공 시에만 기록된다
    assert not (tmp_path / "hud" / "usage-hud.json").exists()


def test_report_once_network_error(tmp_path: Path) -> None:
    class BadHTTP:
        def post_json(self, path, payload):
            raise OSError("conn refused")

    c = _collector(tmp_path, http=BadHTTP(),
                   sources={"claude": FakeSource([_ok_snapshot()]), "__custom__": None})
    assert c.report_once() is False
    assert "conn refused" in c.last_error


def test_disabled_skips_in_run_but_collect_works(tmp_path: Path) -> None:
    c = _collector(tmp_path, sources={"claude": FakeSource([_ok_snapshot()]),
                                      "__custom__": None})
    c.set_enabled(False)
    assert not c.enabled
    # build_payload는 enabled와 무관하게 동작(수동 호출)
    assert c.build_payload()["snapshots"]


def test_undetected_provider_not_fetched(tmp_path: Path) -> None:
    src = FakeSource([_ok_snapshot("codex")])
    c = _collector(tmp_path, detected={"codex": "bin codex"},
                   sources={"codex": src, "__custom__": None})
    payload = c.build_payload()
    assert [s["instance"] for s in payload["snapshots"]] == ["codex"]
    assert src.calls == 1


def test_source_crash_isolated(tmp_path: Path) -> None:
    class Boom:
        def fetch(self):
            raise RuntimeError("boom")

    good = FakeSource([_ok_snapshot("codex")])
    c = _collector(tmp_path, detected={"claude": "x", "codex": "y"},
                   sources={"claude": Boom(), "codex": good, "__custom__": None})
    payload = c.build_payload()
    assert [s["instance"] for s in payload["snapshots"]] == ["codex"]


def test_custom_source_always_runs(tmp_path: Path) -> None:
    custom = FakeSource([_ok_snapshot("perplexity")])
    c = _collector(tmp_path, detected=set(),
                   sources={"__custom__": custom})
    payload = c.build_payload()
    assert payload["snapshots"][0]["instance"] == "perplexity"


def test_run_loop_starts_and_stops(tmp_path: Path) -> None:
    http = FakeHTTP()
    c = _collector(tmp_path, http=http, interval_seconds=30,
                   sources={"claude": FakeSource([_ok_snapshot()]), "__custom__": None})
    c.start()
    try:
        import time
        deadline = time.time() + 5
        while not http.posts and time.time() < deadline:
            time.sleep(0.05)
        assert http.posts, "first report should happen immediately"
    finally:
        c.stop(timeout=5)
    assert not c._thread or not c._thread.is_alive()
