"""radar-access-v1: Radar lists are served only while the user's own collector is connected."""

import secrets
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from radar_gate_helpers import connect_owned
from test_local_skills import _cookie, _seed
from test_radar_install import REPO, _radar

from agentcenter.api.app import create_app
from agentcenter.config import Settings
from agentcenter.security import hash_token
from agentcenter.services import radar_access
from agentcenter.store.db import Store
from agentcenter.store.util import _iso, _now

TRENDING = "/api/v1/radar/trending"
LIST_PATHS = [
    ("/api/v1/radar/skill-list", {"repo": REPO}),
    ("/api/v1/radar/published-skills", {"repos": REPO}),
    (TRENDING, {"platform": "claude"}),
    ("/api/v1/radar/dates", {"platform": "claude"}),
    ("/api/v1/radar/topics", {}),
    ("/api/v1/radar/topic-repos", {"topic": "x"}),
    ("/api/v1/radar/related-topics", {"topic": "x"}),
    ("/api/v1/radar/ranking", {}),
    (f"/api/v1/radar/repo/{REPO}", {}),
    ("/api/v1/radar/korean-content", {"repo": REPO}),
    ("/api/v1/radar/install-candidates", {"repo": REPO}),
]


def _set_seen(store, connector_id, when):
    with store.tx() as c:
        c.execute(
            "UPDATE connectors SET last_seen_at=? WHERE id=?",
            (_iso(when) if when else None, connector_id),
        )


@pytest.fixture(name="env")
def access_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCENTER_API_KEY", "test-machine-key")
    store = Store(tmp_path / "access.db")
    app = create_app(settings=Settings(mode="debug", db_path=tmp_path / "access.db"), store=store)
    yield store, app
    store.close()


def _viewer(store):
    oid, _mid, _cid, _cred, _op, viewer = _seed(store)  # _seed machine has no owner
    user = store.upsert_oidc_user("https://idp.test", "sk-viewer")
    _radar(store)
    return oid, str(user["id"]), viewer


def _assert_blocked(client, headers, reason, status=403):
    for path, params in LIST_PATHS:
        r = client.get(path, params=params, headers=headers)
        assert r.status_code == status, path
        err = r.json()["error"]
        assert err["code"] == "radar_collector_required", path
        assert err["details"]["access"]["reason"] == reason, path
        assert err["details"]["access"]["allowed"] is False
        assert "items" not in r.json() and "repos" not in r.json()


def test_unregistered_user_is_blocked_on_every_list_path(env):
    store, app = env
    _oid, _uid, viewer = _viewer(store)
    with TestClient(app) as c:
        _assert_blocked(c, _cookie(viewer), "machine_not_registered")
        state = c.get("/api/v1/radar/access", headers=_cookie(viewer))
        assert state.status_code == 200
        assert state.json()["reason"] == "machine_not_registered"
        assert state.json()["required_capabilities"] == []


def test_machine_without_collector_is_not_registered(env):
    store, app = env
    oid, uid, viewer = _viewer(store)
    store.create_machine(oid, "no-collector", owner_user_id=uid)
    with TestClient(app) as c:
        _assert_blocked(c, _cookie(viewer), "machine_not_registered")


def test_never_seen_and_stale_heartbeat_are_offline(env):
    store, app = env
    oid, uid, viewer = _viewer(store)
    _mid, cid = connect_owned(store, oid, uid)
    ttl = Settings().conn_stale_after_seconds
    with TestClient(app) as c:
        _set_seen(store, cid, None)
        _assert_blocked(c, _cookie(viewer), "collector_offline")
        _set_seen(store, cid, _now() - timedelta(seconds=ttl + 5))
        _assert_blocked(c, _cookie(viewer), "collector_offline")
        _set_seen(store, cid, _now() - timedelta(seconds=ttl - 30))
        assert c.get("/api/v1/radar/access", headers=_cookie(viewer)).json()["allowed"] is True


def test_revoked_connector_is_expired_and_reregistration_recovers(env):
    store, app = env
    oid, uid, viewer = _viewer(store)
    mid, cid = connect_owned(store, oid, uid)
    store.revoke_connector(cid)
    with TestClient(app) as c:
        _assert_blocked(c, _cookie(viewer), "connection_expired")
        # Re-registration: a new connector row for the same machine supersedes the revoked one.
        new = store.create_connector(oid, mid, hash_token("new-" + secrets.token_hex(4)))
        _set_seen(store, str(new["id"]), _now())
        body = c.get("/api/v1/radar/access", headers=_cookie(viewer)).json()
        assert body["allowed"] and body["qualifying_machine_ids"] == [mid]


def test_old_fresh_connector_does_not_override_newer_revoked_one(env):
    store, app = env
    oid, uid, viewer = _viewer(store)
    mid, old = connect_owned(store, oid, uid)
    newer = store.create_connector(oid, mid, hash_token("n-" + secrets.token_hex(4)))
    with store.tx() as c:  # make the ordering unambiguous
        c.execute("UPDATE connectors SET created_at=? WHERE id=?", ("2000-01-01T00:00:00Z", old))
    store.revoke_connector(str(newer["id"]))
    with TestClient(app) as c:
        _assert_blocked(c, _cookie(viewer), "connection_expired")


def test_other_users_and_other_organizations_collectors_do_not_count(env):
    store, app = env
    oid, uid, viewer = _viewer(store)
    other = store.upsert_oidc_user("https://idp.test", "someone-else")
    store.ensure_membership(oid, other["id"], role="viewer")
    connect_owned(store, oid, other["id"], name="colleague-pc")
    foreign = store.create_organization("Foreign")
    connect_owned(store, foreign["id"], uid, name="foreign-pc")  # same user id, other org
    with TestClient(app) as c:
        _assert_blocked(c, _cookie(viewer), "machine_not_registered")


def test_api_key_and_connector_credentials_are_denied(env):
    store, app = env
    oid, uid, _viewer_token = _viewer(store)
    mid, _cid = connect_owned(store, oid, uid)
    cred = "conn-direct-" + secrets.token_hex(8)
    store.create_connector(oid, mid, hash_token(cred))
    with TestClient(app) as c:
        params = {"platform": "claude"}
        r = c.get(TRENDING, params=params, headers={"X-API-Key": "test-machine-key"})
        assert r.status_code == 403
        assert r.json()["error"]["details"]["access"]["reason"] == "permission_denied"
        r = c.get(TRENDING, params=params, headers={"Authorization": f"Bearer {cred}"})
        assert r.status_code == 403
        assert c.get(TRENDING).status_code == 401


def test_connected_with_and_without_items_are_distinct(env):
    store, app = env
    oid, uid, viewer = _viewer(store)
    connect_owned(store, oid, uid)
    with TestClient(app) as c:
        h = _cookie(viewer)
        listing = c.get("/api/v1/radar/skill-list", params={"repo": REPO}, headers=h)
        assert listing.status_code == 200
        assert listing.json()["items"] == []
        assert listing.json()["empty_reason"] == "no_published_items"
        assert listing.json()["access"]["reason"] == "connected"
        pub = c.get("/api/v1/radar/published-skills", params={"repos": REPO}, headers=h).json()
        assert pub["empty_reason"] == "no_published_items" and pub["access"]["allowed"] is True
        # Gate passes; remaining statuses come from the endpoints themselves (never the gate).
        for path, params in LIST_PATHS:
            r = c.get(path, params=params, headers=h)
            assert r.json().get("error", {}).get("code") != "radar_collector_required", path


def test_lookup_error_is_fail_closed(env, monkeypatch):
    store, app = env
    oid, uid, viewer = _viewer(store)
    connect_owned(store, oid, uid)

    def boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "list_owned_machine_connectors", boom)
    with TestClient(app) as c:
        _assert_blocked(c, _cookie(viewer), "lookup_failed", status=503)
        state = c.get("/api/v1/radar/access", headers=_cookie(viewer)).json()
        assert state["reason"] == "lookup_failed" and state["allowed"] is False


def test_disconnect_after_connect_blocks_direct_call_again(env):
    store, app = env
    oid, uid, viewer = _viewer(store)
    _mid, cid = connect_owned(store, oid, uid)
    with TestClient(app) as c:
        h = _cookie(viewer)
        assert c.get(TRENDING, params={"platform": "claude"}, headers=h).status_code == 200
        _set_seen(store, cid, _now() - timedelta(hours=1))
        assert c.get(TRENDING, params={"platform": "claude"}, headers=h).status_code == 403


def test_multiple_devices_any_connected_qualifies(env):
    store, app = env
    oid, uid, viewer = _viewer(store)
    _m1, c1 = connect_owned(store, oid, uid, name="a")
    m2, _c2 = connect_owned(store, oid, uid, name="b")
    _set_seen(store, c1, _now() - timedelta(hours=1))
    with TestClient(app) as c:
        body = c.get("/api/v1/radar/access", headers=_cookie(viewer)).json()
        assert body["allowed"] and body["qualifying_machine_ids"] == [m2]
        assert {m["state"] for m in body["machines"]} == {"offline", "connected"}


def test_reason_enum_matches_contract():
    assert set(radar_access.REASONS) == {
        "connected",
        "machine_not_registered",
        "collector_offline",
        "connection_expired",
        "permission_denied",
        "lookup_failed",
    }
