"""runtime sessions API 계약 테스트."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ._helpers import (  # noqa: F401
    SESSIONS_URL,
    _cookie,
    _create_agent,
    _idem,
    _seed,
)


def test_session_create_and_messages(api_env) -> None:
    store, app, svc = api_env
    _oid, op, vw = _seed(store)
    with TestClient(app) as c:
        agent = _create_agent(c, op)
        r = c.post(
            SESSIONS_URL,
            json={"agent_id": agent["id"], "title": "t1"},
            headers={**_cookie(op), **_idem()},
        )
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        # 존재하지 않는 agent → 404.
        r_bad = c.post(
            SESSIONS_URL,
            json={"agent_id": "nope"},
            headers={**_cookie(op), **_idem("k-s2")},
        )
        assert r_bad.status_code == 404
        # messages — 비어 있음.
        r = c.get(f"{SESSIONS_URL}/{sid}/messages", headers=_cookie(vw))
        assert r.status_code == 404
        assert c.get(f"{SESSIONS_URL}/{sid}/messages", headers=_cookie(op)).status_code == 200
        # 존재하지 않는 session → 404.
        assert c.get(f"{SESSIONS_URL}/nope/messages", headers=_cookie(vw)).status_code == 404
        # 세션 목록.
        r = c.get(SESSIONS_URL, headers=_cookie(vw))
        assert r.json()["items"] == []
        assert [i["id"] for i in c.get(SESSIONS_URL, headers=_cookie(op)).json()["items"]] == [sid]


def test_foreign_session_looks_like_missing_session(api_env) -> None:
    store, app, _svc = api_env
    _oid, op, viewer = _seed(store)
    with TestClient(app) as client:
        agent = _create_agent(client, op)
        created = client.post(
            SESSIONS_URL,
            json={"agent_id": agent["id"]},
            headers={**_cookie(op), **_idem()},
        )
        sid = created.json()["id"]
        foreign = client.get(f"{SESSIONS_URL}/{sid}/messages", headers=_cookie(viewer))
        missing = client.get(f"{SESSIONS_URL}/missing/messages", headers=_cookie(viewer))
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json()["error"]["code"] == missing.json()["error"]["code"]
        assert foreign.json()["error"]["message"] == missing.json()["error"]["message"]
