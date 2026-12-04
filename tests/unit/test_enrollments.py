"""spec 009 US1 — 미바인딩 enrollment 토큰·enroll 머신 자동 생성 테스트.

contracts/self-enroll.md 계약 검증:

- POST /connector-enrollments: machine_id 생략/null → 미바인딩 토큰
  (응답 machine_id=null), 제공 시 기존 바인딩 동작
- POST /connectors/enroll: 미바인딩 토큰 + machine{name,os} 필수 →
  서버가 토큰 org로 머신 행 자동 생성 후 connector 발급.
  machine 누락·검증 실패 → 422 validation_failed(field 지정),
  토큰은 소비되지 않아 재시도 가능. 바인딩 토큰은 machine 무시.
- org는 토큰의 organization_id만 사용 — 요청 본문의 org 주장은 불신.
"""

from __future__ import annotations

import secrets

import pytest
from fastapi.testclient import TestClient

from agentcenter.api.app import create_app
from agentcenter.config import Settings
from agentcenter.security import SESSION_COOKIE, hash_token
from agentcenter.services import connectors as connector_svc
from agentcenter.services.connectors import EnrollMachineError
from agentcenter.store.db import Store


@pytest.fixture()
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def _org(store: Store, name: str = "Org") -> dict:
    return store.create_organization(name)


# ---------- 서비스 레벨: 미바인딩 토큰 발급·소비 ----------


def test_issue_enrollment_without_machine_id(store: Store) -> None:
    """machine_id=None → 미바인딩 토큰 행이 발급된다."""
    org = _org(store)
    token, row = connector_svc.issue_enrollment(store, org["id"], None)
    assert row["organization_id"] == org["id"]
    assert row["machine_id"] is None
    # 평문 토큰은 반환값에만 — DB에는 해시만
    assert row["token_hash"] == hash_token(token)


def test_enroll_unbound_token_creates_machine(store: Store) -> None:
    """미바인딩 토큰 + machine{name,os} → 머신 자동 생성 + connector 발급."""
    org = _org(store)
    token, _row = connector_svc.issue_enrollment(store, org["id"], None)

    result = connector_svc.enroll_with_token(
        store, token, machine={"name": "studio-mac", "os": "macOS 15"}
    )
    assert result is not None
    connector, credential = result
    machine_id = str(connector["machine_id"])
    machine = store.get_machine(machine_id)
    assert machine is not None
    assert machine["name"] == "studio-mac"
    assert machine["os"] == "macOS 15"
    # 조직은 토큰의 org — 클라이언트 주장이 아니라 서버 측 값
    assert machine["organization_id"] == org["id"]
    assert connector["organization_id"] == org["id"]
    assert credential.startswith("ac_")


def test_enroll_unbound_token_ignores_client_org_claim(store: Store) -> None:
    """machine 페이로드에 org 주장을 섞어 보내도 무시된다 — org는 토큰 소속."""
    org = _org(store, "OrgReal")
    other = _org(store, "OrgOther")
    token, _row = connector_svc.issue_enrollment(store, org["id"], None)

    result = connector_svc.enroll_with_token(
        store,
        token,
        machine={
            "name": "pc-1",
            "os": "linux",
            "organization_id": other["id"],  # 위조 주장 — 무시돼야 함
        },
    )
    assert result is not None
    connector, _cred = result
    machine = store.get_machine(str(connector["machine_id"]))
    assert machine is not None
    assert machine["organization_id"] == org["id"]
    assert machine["organization_id"] != other["id"]


def test_enroll_unbound_token_missing_machine_fails_and_keeps_token(
    store: Store,
) -> None:
    """machine 누락 → EnrollMachineError(field=machine.name), 토큰 미소비."""
    org = _org(store)
    token, enrollment = connector_svc.issue_enrollment(store, org["id"], None)

    with pytest.raises(EnrollMachineError) as ei:
        connector_svc.enroll_with_token(store, token)
    assert ei.value.field == "machine.name"

    # 검증 실패는 tx 롤백 — 토큰이 소비되지 않아 수정 후 재시도 가능
    row = store._conn.execute(
        "SELECT consumed_at FROM connector_enrollments WHERE id=?",
        (enrollment["id"],),
    ).fetchone()
    assert row["consumed_at"] is None
    result = connector_svc.enroll_with_token(
        store, token, machine={"name": "retry-pc", "os": "linux"}
    )
    assert result is not None


def test_enroll_unbound_token_invalid_machine_payloads(store: Store) -> None:
    """name/os 검증 규칙 — 길이·타입·제어문자."""
    org = _org(store)

    def fresh_token() -> str:
        return connector_svc.issue_enrollment(store, org["id"], None)[0]

    cases = [
        ({"os": "linux"}, "machine.name"),  # name 누락
        ({"name": "", "os": "linux"}, "machine.name"),  # 빈 이름
        ({"name": "   ", "os": "linux"}, "machine.name"),  # 공백만
        ({"name": "x" * 129, "os": "linux"}, "machine.name"),  # 129자
        ({"name": 123, "os": "linux"}, "machine.name"),  # 비문자열
        ({"name": "pc"}, "machine.os"),  # os 누락
        ({"name": "pc", "os": "x" * 65}, "machine.os"),  # os 65자
        ({"name": "pc", "os": 42}, "machine.os"),  # os 비문자열
        ("not-a-dict", "machine"),  # machine 비객체
    ]
    for machine, field in cases:
        with pytest.raises(EnrollMachineError) as ei:
            connector_svc.enroll_with_token(store, fresh_token(), machine=machine)
        assert ei.value.field == field, f"machine={machine!r} → {ei.value.field}"


def test_enroll_unbound_token_strips_control_chars(store: Store) -> None:
    """제어문자는 제거된다 — name/os에 섞여도 정제 후 저장."""
    org = _org(store)
    token, _row = connector_svc.issue_enrollment(store, org["id"], None)
    result = connector_svc.enroll_with_token(
        store, token, machine={"name": "my\x00-pc\n", "os": "mac\x7fOS"}
    )
    assert result is not None
    connector, _cred = result
    machine = store.get_machine(str(connector["machine_id"]))
    assert machine is not None
    assert machine["name"] == "my-pc"
    assert machine["os"] == "macOS"


def test_enroll_unbound_token_name_collision_gets_suffix(store: Store) -> None:
    """같은 org에 동명 머신이 있으면 '<name>-<random6>' 접미."""
    org = _org(store)
    store.create_machine(org["id"], "dup-pc", os="linux")
    token, _row = connector_svc.issue_enrollment(store, org["id"], None)
    result = connector_svc.enroll_with_token(
        store, token, machine={"name": "dup-pc", "os": "linux"}
    )
    assert result is not None
    connector, _cred = result
    machine = store.get_machine(str(connector["machine_id"]))
    assert machine is not None
    assert machine["name"] != "dup-pc"
    assert machine["name"].startswith("dup-pc-")
    assert len(machine["name"].rsplit("-", 1)[-1]) == 6


def test_enroll_bound_token_ignores_machine_payload(store: Store) -> None:
    """바인딩 토큰은 machine 필드를 완전히 무시 — 기존 흐름 회귀."""
    org = _org(store)
    bound = store.create_machine(org["id"], "bound-m")
    token, _row = connector_svc.issue_enrollment(store, org["id"], bound["id"])
    # machine이 누락돼도·잘못돼도 바인딩 토큰은 기존 머신에 결합된다
    result = connector_svc.enroll_with_token(store, token, machine={"bogus": 1})
    assert result is not None
    connector, _cred = result
    assert connector["machine_id"] == bound["id"]
    # 자동 생성 머신은 생기지 않는다
    assert store.get_machine_by_name(org["id"], "bogus") is None


# ---------- API 레벨: 실제 라우트 계약 ----------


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


def _operator_session(store: Store, *, org_name: str = "OrgApi", sub: str = "op-api"):
    user = store.upsert_oidc_user(
        "https://idp.test", sub, display_name=sub, email=f"{sub}@example.com"
    )
    org = store.create_organization(org_name)
    store.ensure_membership(str(org["id"]), str(user["id"]), role="operator")
    token = "sess_" + secrets.token_urlsafe(24)
    store.create_session(user["id"], hash_token(token), org_id=str(org["id"]))
    return org, user, token


def test_api_unbound_enrollment_full_flow(api_env) -> None:
    """machine_id 생략 발급 → enroll machine 자동 생성 → 계약 응답 형태."""
    store, app = api_env
    org, _user, sess = _operator_session(store)
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        # 1) machine_id 없이 발급 → 201, machine_id=null
        r = c.post("/api/v1/connector-enrollments", json={})
        assert r.status_code == 201
        issued = r.json()
        assert issued["machine_id"] is None
        assert issued["token"]
        assert issued["enrollment_id"]
        assert issued["expires_at"]

        # 2) enroll — machine{name,os} + 위조 org 주장(본문 최상위)
        r = c.post(
            "/api/v1/connectors/enroll",
            json={
                "token": issued["token"],
                "machine": {"name": "home-pc", "os": "Windows 11"},
                "organization_id": "org-forged",
            },
        )
        assert r.status_code == 201
        enrolled = r.json()
        # 계약 응답 필드 그대로
        assert set(enrolled) == {
            "connector_id",
            "machine_id",
            "organization_id",
            "credential",
            "recovery_epoch",
        }
        assert enrolled["organization_id"] == str(org["id"])
        machine = store.get_machine(str(enrolled["machine_id"]))
        assert machine is not None
        assert machine["name"] == "home-pc"
        assert machine["os"] == "Windows 11"
        assert machine["organization_id"] == str(org["id"])


def test_api_enroll_unbound_missing_machine_422(api_env) -> None:
    """미바인딩 토큰에 machine 누락 → 422 validation_failed(field=machine.name)."""
    store, app = api_env
    _org_row, _user, sess = _operator_session(store, org_name="Org422", sub="op-422")
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        issued = c.post("/api/v1/connector-enrollments", json={}).json()
        r = c.post("/api/v1/connectors/enroll", json={"token": issued["token"]})
        assert r.status_code == 422
        err = r.json()["error"]
        assert err["code"] == "validation_failed"
        assert err["details"]["field"] == "machine.name"
        # 토큰 미소비 — 같은 토큰으로 올바른 페이로드 재시도 성공
        r = c.post(
            "/api/v1/connectors/enroll",
            json={
                "token": issued["token"],
                "machine": {"name": "fixed-pc", "os": "linux"},
            },
        )
        assert r.status_code == 201


def test_api_enroll_unbound_invalid_machine_422(api_env) -> None:
    """machine.os 초과 → 422 field=machine.os."""
    store, app = api_env
    _org_row, _user, sess = _operator_session(store, org_name="OrgOs", sub="op-os")
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        issued = c.post("/api/v1/connector-enrollments", json={}).json()
        r = c.post(
            "/api/v1/connectors/enroll",
            json={
                "token": issued["token"],
                "machine": {"name": "pc", "os": "x" * 65},
            },
        )
        assert r.status_code == 422
        assert r.json()["error"]["details"]["field"] == "machine.os"


def test_api_bound_enrollment_unchanged(api_env) -> None:
    """바인딩 토큰 회귀 — machine_id 제공 발급 + enroll은 기존 머신에 결합,
    machine 페이로드는 무시된다."""
    store, app = api_env
    org, _user, sess = _operator_session(store, org_name="OrgBound", sub="op-bound")
    machine = store.create_machine(str(org["id"]), "bound-edge")
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sess)
        r = c.post("/api/v1/connector-enrollments", json={"machine_id": machine["id"]})
        assert r.status_code == 201
        issued = r.json()
        assert issued["machine_id"] == machine["id"]

        r = c.post(
            "/api/v1/connectors/enroll",
            json={
                "token": issued["token"],
                # 바인딩 토큰은 이 필드를 무시 — 없어도·있어도 동일 머신
                "machine": {"name": "ignored", "os": "ignored"},
            },
        )
        assert r.status_code == 201
        enrolled = r.json()
        assert enrolled["machine_id"] == machine["id"]
        assert enrolled["organization_id"] == str(org["id"])
        # 자동 생성 머신이 생기지 않았다
        assert store.get_machine_by_name(str(org["id"]), "ignored") is None
