"""원클릭 설치 스크립트 생성·API 테스트 (디바이스 코드 등록).

검증: 플랫폼별 파일명/에셋, 셸/배치 주입 거부, 설치 키 없이 --device 사용,
무인증 API 동작, 잘못된 입력 422.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agentcenter.api.app import create_app
from agentcenter.config import Settings
from agentcenter.services.installer import build_installer
from agentcenter.store.db import Store


@pytest.fixture()
def api_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCENTER_API_KEY", "test-machine-key")
    store = Store(tmp_path / "agentcenter.db")
    app = create_app(
        settings=Settings(
            mode="debug",
            db_path=tmp_path / "agentcenter.db",
            public_base_url="https://agentcenter.test",
        ),
        store=store,
    )
    yield store, app
    store.close()


def test_macos_script_uses_device_enrollment() -> None:
    name, mime, body = build_installer(
        "macos", "https://agentcenter.example.com/"
    )
    assert name == "install-agentcenter-collector.command"
    assert mime.startswith("text/x-shellscript")
    assert "agentcenter-collector-macos-universal" in body
    assert "BASE='https://agentcenter.example.com'" in body
    assert "enroll --url \"$BASE\" --device" in body
    assert "acik_" not in body and "TOKEN=" not in body
    assert "install-service" in body
    mac_sha = "3c93e6395a2a1206834908fd8572a9310eabb2cff64346e261b5f9b35d6e6d6b"
    assert f"EXPECTED_SHA256='{mac_sha}'" in body
    assert "sha256sum" in body and "shasum -a 256" in body


def test_windows_and_linux_scripts() -> None:
    win, _m, win_body = build_installer("windows", "https://x.test")
    assert win.endswith(".cmd")
    assert "agentcenter-collector-windows-x86_64.exe" in win_body
    assert 'set "BASE=https://x.test"' in win_body
    assert 'enroll --url "%BASE%" --device' in win_body
    assert "acik_" not in win_body
    assert "348f4e9c873439f0606287cef565f731166d869a87c0ed7f6f66ca5c39721c2d" in win_body
    assert "SecurityProtocol" in win_body
    assert "chcp 65001" in win_body
    assert '"%SYS%\\curl.exe"' in win_body
    assert '"%SYS%\\certutil.exe" -hashfile' in win_body
    assert "set \"PART=%EXE%.part\"" in win_body and "move /Y" in win_body

    arm, _m2, arm_body = build_installer("linux", "https://x.test", arch="arm")
    assert arm.endswith(".sh")
    assert "linux-aarch64" in arm_body


def test_rejects_injection_attempts() -> None:
    with pytest.raises(ValueError):
        build_installer("macos", "file:///etc/passwd")
    with pytest.raises(ValueError):
        build_installer("plan9", "https://x.test")
    for bad in (
        "https://x/%PATH%", "https://x/a&calc", "https://x/a(b)",
        "https://x/?a=1", "https://x/a b",
        "http://agentcenter.example.com",
    ):
        with pytest.raises(ValueError):
            build_installer("windows", bad)
    # loopback http는 로컬 개발용으로 허용한다.
    assert "http://127.0.0.1:8000" in build_installer("macos", "http://127.0.0.1:8000")[2]
    assert "http://localhost:8000" in build_installer("macos", "http://localhost:8000")[2]


def test_scripts_cleanup_and_exit_codes() -> None:
    _n, _m, mac = build_installer("macos", "https://x.test")
    assert "trap 'rm -f -- \"$0\"' EXIT HUP INT TERM" in mac
    win = build_installer("windows", "https://x.test")[2]
    assert "exit /b 0" in win and "exit /b 1" in win


def test_api_installer_is_public(api_env) -> None:
    _store, app = api_env
    with TestClient(app) as c:
        r = c.post("/api/v1/collector/installer", json={"os": "macos"})
        assert r.status_code == 200, r.text
        assert r.headers["content-disposition"].endswith(
            'filename="install-agentcenter-collector.command"'
        )
        assert "--device" in r.text
        assert "acik_" not in r.text
        # 실패 응답도 키를 만들지 않는다 (설치 키 개념 제거)
        r = c.post("/api/v1/collector/installer", json={"os": "linux", "arch": "sparc"})
        assert r.status_code == 422


def test_api_bad_public_base_url_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AGENTCENTER_API_KEY", "test-machine-key")
    store = Store(tmp_path / "bad.db")
    app = create_app(
        settings=Settings(
            mode="debug", db_path=tmp_path / "bad.db", public_base_url="https://bad host"
        ),
        store=store,
    )
    try:
        with TestClient(app) as c:
            r = c.post("/api/v1/collector/installer", json={"os": "macos"})
            assert r.status_code == 422
    finally:
        store.close()


def test_unpinned_release_is_rejected(monkeypatch) -> None:
    """해시 맵에 없는 릴리스 태그는 설치 스크립트를 발급하지 않는다."""
    from agentcenter.services import installer

    monkeypatch.setattr(installer, "_RELEASE", "collector-v9.9.9")
    with pytest.raises(ValueError):
        installer.build_installer("macos", "https://x.test")
