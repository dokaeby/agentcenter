"""원클릭 설치 스크립트 생성·API 테스트.

검증: 플랫폼별 파일명/에셋, 토큰·URL 주입 거부, API 발급 키가
1일·3회 제한이고 스크립트 본문에만 평문으로 포함되는지.
"""

from __future__ import annotations

import secrets

import pytest
from fastapi.testclient import TestClient

from agentcenter.api.app import create_app
from agentcenter.config import Settings
from agentcenter.security import SESSION_COOKIE, hash_token
from agentcenter.services.installer import build_installer
from agentcenter.store.db import Store


@pytest.fixture()
def api_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCENTER_API_KEY", "test-machine-key")
    store = Store(tmp_path / "agentcenter.db")
    app = create_app(
        settings=Settings(mode="debug", db_path=tmp_path / "agentcenter.db"),
        store=store,
    )
    yield store, app
    store.close()


def test_macos_script_contains_asset_and_enroll() -> None:
    name, mime, body = build_installer(
        "macos", "https://agentcenter.example.com/", "acik_abc12345"
    )
    assert name == "install-agentcenter-collector.command"
    assert mime.startswith("text/x-shellscript")
    assert "agentcenter-collector-macos-universal" in body
    assert "BASE='https://agentcenter.example.com'" in body
    assert "enroll --url \"$BASE\"" in body
    assert "install-service" in body


def test_windows_and_linux_scripts() -> None:
    win, _m, win_body = build_installer(
        "windows", "https://x.test", "acik_abc12345"
    )
    assert win.endswith(".cmd")
    assert "agentcenter-collector-windows-x86_64.exe" in win_body
    assert 'set "TOKEN=acik_abc12345"' in win_body

    arm, _m2, arm_body = build_installer(
        "linux", "https://x.test", "acik_abc12345", arch="arm"
    )
    assert arm.endswith(".sh")
    assert "linux-aarch64" in arm_body


def test_rejects_injection_attempts() -> None:
    with pytest.raises(ValueError):
        build_installer("macos", "https://x.test", "acik_$(curl evil)")
    with pytest.raises(ValueError):
        build_installer("macos", "file:///etc/passwd", "acik_abc12345")
    with pytest.raises(ValueError):
        build_installer("plan9", "https://x.test", "acik_abc12345")
    # cmd 파싱 시점 확장 문자·공백·쿼리는 두 셸 모두에서 금지
    for bad in ("https://x/%PATH%", "https://x/a&calc", "https://x/a(b)", "https://x/?a=1", "https://x/a b"):
        with pytest.raises(ValueError):
            build_installer("windows", bad, "acik_abc12345")


def test_scripts_delete_themselves_on_any_exit() -> None:
    """토큰이 든 스크립트는 성공·실패와 무관하게 삭제돼야 한다."""
    _n, _m, mac = build_installer("macos", "https://x.test", "acik_abc12345")
    assert "trap 'rm -f -- \"$0\"' EXIT HUP INT TERM" in mac
    assert mac.count('rm -f -- "$0"') == 1  # trap에만 존재
    win = build_installer("windows", "https://x.test", "acik_abc12345")[2]
    fail_part = win.split(":fail", 1)[1]
    assert 'del "%~f0"' in fail_part
    assert "exit /b 1" in fail_part


def _session(store: Store, role: str) -> str:
    user = store.upsert_oidc_user(
        "https://idp.test", f"inst-{role}", display_name=role, email=f"{role}@e.com"
    )
    org = store.create_organization(f"OrgInst-{role}")
    store.ensure_membership(str(org["id"]), str(user["id"]), role=role)
    token = "sess_" + secrets.token_urlsafe(24)
    store.create_session(user["id"], hash_token(token), org_id=str(org["id"]))
    return token


def test_api_generates_limited_key(api_env) -> None:
    store, app = api_env
    sess = _session(store, "operator")
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        r = c.post("/api/v1/collector/installer", json={"os": "macos"})
        assert r.status_code == 200, r.text
        assert r.headers["content-disposition"].endswith(
            'filename="install-agentcenter-collector.command"'
        )
        body = r.text
        assert "acik_" in body
        # 발급된 키는 3회 제한·해시만 저장
        rows = store._conn.execute(
            "SELECT max_uses, expires_at, key_hash FROM install_keys"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] == 3
        assert rows[0][1] is not None
        token = body.split("TOKEN='", 1)[1].split("'", 1)[0]
        assert rows[0][2] == hash_token(token)


def test_api_rejects_bad_arch_and_anonymous(api_env) -> None:
    store, app = api_env
    sess = _session(store, "operator")
    with TestClient(app) as c:
        r = c.post("/api/v1/collector/installer", json={"os": "macos"})
        assert r.status_code == 401
        c.cookies.set(SESSION_COOKIE, sess)
        r = c.post(
            "/api/v1/collector/installer", json={"os": "linux", "arch": "sparc"}
        )
        assert r.status_code == 422
        # 실패 응답은 키를 남기지 않는다
        rows = store._conn.execute("SELECT COUNT(*) FROM install_keys").fetchone()
        assert rows[0] == 0


def test_api_bad_public_base_url_does_not_mint_key(tmp_path, monkeypatch) -> None:
    """설정된 public_base_url이 스크립트에 넣을 수 없으면 키를 만들지 않는다."""
    monkeypatch.setenv("AGENTCENTER_API_KEY", "test-machine-key")
    store = Store(tmp_path / "bad.db")
    app = create_app(
        settings=Settings(
            mode="debug",
            db_path=tmp_path / "bad.db",
            public_base_url="https://bad host",
        ),
        store=store,
    )
    sess = _session(store, "operator")
    try:
        with TestClient(app) as c:
            c.cookies.set(SESSION_COOKIE, sess)
            r = c.post("/api/v1/collector/installer", json={"os": "macos"})
            assert r.status_code == 422
            assert store._conn.execute(
                "SELECT COUNT(*) FROM install_keys"
            ).fetchone()[0] == 0
    finally:
        store.close()


def test_api_rejects_non_operator(api_env) -> None:
    store, app = api_env
    sess = _session(store, "viewer")
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        r = c.post("/api/v1/collector/installer", json={"os": "macos"})
        assert r.status_code == 403
