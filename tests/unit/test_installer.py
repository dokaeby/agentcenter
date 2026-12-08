"""원클릭 설치 스크립트 생성·API 테스트 (조직 install key 내장).

검증: 플랫폼별 파일명/에셋, 셸/배치 주입 거부, install key 내장 enroll,
operator 인증 요구, 키 TTL 1년, 잘못된 입력 422(키 미발급).
"""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from agentcenter.api.app import create_app
from agentcenter.config import Settings
from agentcenter.security import SESSION_COOKIE, hash_token
from agentcenter.services.installer import build_installer
from agentcenter.store.db import Store

# token_urlsafe(32)와 같은 길이(43자)의 합성 키 — 실제 발급값 형태.
KEY = "acik_" + "a" * 43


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


def _operator_session(store: Store, *, org_name: str = "OrgInst", sub: str = "op-inst"):
    user = store.upsert_oidc_user(
        "https://idp.test", sub, display_name=sub, email=f"{sub}@example.com"
    )
    org = store.create_organization(org_name)
    store.ensure_membership(str(org["id"]), str(user["id"]), role="operator")
    token = "sess_" + secrets.token_urlsafe(24)
    store.create_session(user["id"], hash_token(token), org_id=str(org["id"]))
    return org, user, token


def test_macos_script_embeds_install_key() -> None:
    name, mime, body = build_installer("macos", "https://agentcenter.example.com/", install_key=KEY)
    assert name == "install-agentcenter-collector.command"
    assert mime.startswith("text/x-shellscript")
    assert "agentcenter-collector-macos-universal" in body
    assert "BASE='https://agentcenter.example.com'" in body
    assert f"KEY='{KEY}'" in body
    assert 'enroll --url "$BASE" --token "$KEY"' in body
    assert "--device" not in body
    assert "install-service" in body
    mac_sha = "3c93e6395a2a1206834908fd8572a9310eabb2cff64346e261b5f9b35d6e6d6b"
    assert f"EXPECTED_SHA256='{mac_sha}'" in body
    assert "sha256sum" in body and "shasum -a 256" in body


def test_windows_and_linux_scripts() -> None:
    win, _m, win_body = build_installer("windows", "https://x.test", install_key=KEY)
    assert win.endswith(".cmd")
    assert "agentcenter-collector-windows-x86_64.exe" in win_body
    assert 'set "BASE=https://x.test"' in win_body
    assert f'set "KEY={KEY}"' in win_body
    assert 'enroll --url "%BASE%" --token "%KEY%"' in win_body
    assert "--device" not in win_body
    assert "348f4e9c873439f0606287cef565f731166d869a87c0ed7f6f66ca5c39721c2d" in win_body
    assert "SecurityProtocol" in win_body
    assert "chcp 65001" in win_body
    assert '"%SYS%\\curl.exe"' in win_body
    assert '"%SYS%\\certutil.exe" -hashfile' in win_body
    assert 'set "PART=%EXE%.part"' in win_body and "move /Y" in win_body

    arm, _m2, arm_body = build_installer("linux", "https://x.test", arch="arm", install_key=KEY)
    assert arm.endswith(".sh")
    assert "linux-aarch64" in arm_body
    assert f"KEY='{KEY}'" in arm_body


def test_rejects_injection_attempts() -> None:
    with pytest.raises(ValueError):
        build_installer("macos", "file:///etc/passwd", install_key=KEY)
    with pytest.raises(ValueError):
        build_installer("plan9", "https://x.test", install_key=KEY)
    # 키 형식 검증 — acik_ 접두+token_urlsafe 문자만 허용(주입 차단)
    for bad_key in ("", "ac_" + "a" * 43, "acik_", "acik_bad;rm -rf", "acik_" + "a" * 10):
        with pytest.raises(ValueError):
            build_installer("macos", "https://x.test", install_key=bad_key)
    for bad in (
        "https://x/%PATH%",
        "https://x/a&calc",
        "https://x/a(b)",
        "https://x/?a=1",
        "https://x/a b",
        "http://agentcenter.example.com",
    ):
        with pytest.raises(ValueError):
            build_installer("windows", bad, install_key=KEY)
    # loopback http는 로컬 개발용으로 허용한다.
    assert (
        "http://127.0.0.1:8000"
        in build_installer("macos", "http://127.0.0.1:8000", install_key=KEY)[2]
    )
    assert (
        "http://localhost:8000"
        in build_installer("macos", "http://localhost:8000", install_key=KEY)[2]
    )


def test_scripts_cleanup_and_exit_codes() -> None:
    _n, _m, mac = build_installer("macos", "https://x.test", install_key=KEY)
    assert "trap 'rm -f -- \"$0\"' EXIT HUP INT TERM" in mac
    win = build_installer("windows", "https://x.test", install_key=KEY)[2]
    assert "exit /b 0" in win and "exit /b 1" in win


def test_api_installer_requires_auth(api_env) -> None:
    """무인증 요청은 401 — 설치 키가 새므로 인증이 필수다."""
    _store, app = api_env
    with TestClient(app) as c:
        r = c.post("/api/v1/collector/installer", json={"os": "macos"})
        assert r.status_code == 401


def test_api_installer_issues_one_year_key(api_env) -> None:
    """operator 세션 → 스크립트에 acik_ 키 내장 + install_keys 행 TTL 365일."""
    store, app = api_env
    org, _user, sess = _operator_session(store)
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        r = c.post("/api/v1/collector/installer", json={"os": "macos"})
        assert r.status_code == 200, r.text
        assert r.headers["content-disposition"].endswith(
            'filename="install-agentcenter-collector.command"'
        )
        embedded = re.search(r"KEY='(acik_[A-Za-z0-9_-]+)'", r.text)
        assert embedded is not None
        # 발급된 키가 스크립트에 그대로 들어간다
        keys = store.list_install_keys(str(org["id"]))
        assert len(keys) == 1
        # label에 발급 시각·플랫폼이 들어가 유출 키를 특정할 수 있다
        assert keys[0]["label"].startswith("installer-macos-")
        assert keys[0]["key_hash"] == hash_token(embedded.group(1))
        # TTL 1년
        expires = datetime.fromisoformat(str(keys[0]["expires_at"]))
        delta = expires - datetime.now(UTC)
        assert 360 <= delta.days <= 366
        # 실패 응답은 키를 만들지 않는다
        r = c.post("/api/v1/collector/installer", json={"os": "linux", "arch": "sparc"})
        assert r.status_code == 422
        assert len(store.list_install_keys(str(org["id"]))) == 1


def test_api_installer_key_enrolls(api_env) -> None:
    """스크립트에 내장된 키로 실제 enroll이 동작한다."""
    from agentcenter.services import connectors as connector_svc

    store, app = api_env
    org, _user, sess = _operator_session(store)
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        r = c.post("/api/v1/collector/installer", json={"os": "linux"})
        assert r.status_code == 200, r.text
        embedded = re.search(r"KEY='(acik_[A-Za-z0-9_-]+)'", r.text).group(1)
        result = connector_svc.enroll_with_token(
            store, embedded, machine={"name": "edge-1", "os": "linux"}
        )
    assert result is not None
    connector, _cred = result
    assert connector["organization_id"] == str(org["id"])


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
        org = store.create_organization("BadOrg")
        user = store.upsert_oidc_user(
            "https://idp.test",
            "op-bad",
            display_name="op-bad",
            email="op-bad@example.com",
        )
        store.ensure_membership(str(org["id"]), str(user["id"]), role="operator")
        token = "sess_" + secrets.token_urlsafe(24)
        store.create_session(user["id"], hash_token(token), org_id=str(org["id"]))
        with TestClient(app) as c:
            c.cookies.set(SESSION_COOKIE, token)
            r = c.post("/api/v1/collector/installer", json={"os": "macos"})
            assert r.status_code == 422
    finally:
        store.close()


def test_api_installer_denies_viewer(api_env) -> None:
    """viewer/approver는 403 — operator 미만은 발급 불가."""
    store, app = api_env
    user = store.upsert_oidc_user(
        "https://idp.test", "view-inst", display_name="v", email="v@example.com"
    )
    org = store.create_organization("OrgViewer")
    store.ensure_membership(str(org["id"]), str(user["id"]), role="viewer")
    token = "sess_" + secrets.token_urlsafe(24)
    store.create_session(user["id"], hash_token(token), org_id=str(org["id"]))
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, token)
        r = c.post("/api/v1/collector/installer", json={"os": "macos"})
        assert r.status_code == 403
        assert store.list_install_keys(str(org["id"])) == []


def test_api_installer_api_key_principal(api_env) -> None:
    """env API 키 principal은 operator로 취급 — 200 + 키 발급."""
    store, app = api_env
    org = store.create_organization("OrgKey")
    with TestClient(app) as c:
        r = c.post(
            "/api/v1/collector/installer",
            json={"os": "linux"},
            headers={"Authorization": "Bearer test-machine-key"},
        )
        assert r.status_code == 200, r.text
        keys = store.list_install_keys(str(org["id"]))
    assert len(keys) == 1
    assert keys[0]["label"].startswith("installer-linux-")


def test_api_installer_revokes_key_on_build_failure(api_env, monkeypatch) -> None:
    """스크립트 빌드 실패(비핀 릴리스) 시 발급된 키를 즉시 폐기한다."""
    from agentcenter.services import installer

    store, app = api_env
    org, _user, sess = _operator_session(store)
    monkeypatch.setattr(installer, "_RELEASE", "collector-v9.9.9")
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        r = c.post("/api/v1/collector/installer", json={"os": "macos"})
        assert r.status_code == 422
        # 행은 남지만 revoked — 사용 불가
        keys = store.list_install_keys(str(org["id"]))
    assert len(keys) == 1
    assert keys[0]["revoked_at"] is not None


def test_unpinned_release_is_rejected(monkeypatch) -> None:
    """해시 맵에 없는 릴리스 태그는 설치 스크립트를 발급하지 않는다."""
    from agentcenter.services import installer

    monkeypatch.setattr(installer, "_RELEASE", "collector-v9.9.9")
    with pytest.raises(ValueError):
        installer.build_installer("macos", "https://x.test", install_key=KEY)
