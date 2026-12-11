"""Korean description/usage generation (docs/korean-content-v2.json).

Radar: on-demand request, operator only, reuse, daily cap, cache by README hash, reads never
call a model. Local Skills: server switch + consent, inspection gate, SKILL.md-only collector
op with digest before/after, redaction, text dropped after the job, org-scoped reads.

The model is a FakeProvider and GitHub is monkeypatched: no network, no real model.
"""

from __future__ import annotations

import json

import connector.skill_inventory as si
import pytest
from connector import skill_ops
from connector.skill_ops import SkillOpsEngine
from fastapi.testclient import TestClient
from radar_gate_helpers import connect_seeded
from test_local_skills import _bearer, _cookie, _seed, _skill, _source, _sync, _sync_body

from agentcenter.api.app import create_app
from agentcenter.config import Settings
from agentcenter.llm.provider import FakeProvider
from agentcenter.services import korean_generation as kg
from agentcenter.services.rules import RULE_SET_VERSION
from agentcenter.store.db import Store

RADAR_GEN = "/api/v1/radar/korean-content/generate"
RADAR_READ = "/api/v1/radar/korean-content"
SKILL_GEN = "/api/v1/skills/korean-content/generate"
SKILL_READ = "/api/v1/skills/korean-content"
REPO = "demo/table-skill"

README = (
    "# Table skill\n"
    "A demo skill that formats Markdown tables.\n\n"
    "## Install\n\n"
    "```bash\n"
    "npx table-skill install --global\n"
    "```\n\n"
    "Do not run it as root.\n"
)
GOOD = {
    "description_ko": "Markdown 표를 정리하는 데모 스킬입니다. 표 형식을 일정하게 맞춰 줍니다.",
    "usage_ko": (
        "## 설치 방법\n\n다음 명령으로 전역 설치합니다.\n\n"
        "```bash\nnpx table-skill install --global\n```\n\n"
        "관리자 권한(root)으로 실행하지 마세요."
    ),
    "unverified": [],
}
SKILL_MD = (
    "---\nname: demo\ndescription: formats tables\n---\n# Demo\nUse it.\n\n"
    "api_key = sk-live-1234567890abcdef\n"
)


@pytest.fixture()
def make_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCENTER_API_KEY", "test-machine-key")
    stores: list[Store] = []

    def _make(**over):
        db = tmp_path / f"korean{len(stores)}.db"
        store = Store(db)
        stores.append(store)
        settings = Settings(**{"mode": "debug", "db_path": db, "llm_model": "fake-model", **over})
        return store, create_app(settings=settings, store=store), settings

    yield _make
    for store in stores:
        store.close()


@pytest.fixture()
def fake(monkeypatch):
    provider = FakeProvider([GOOD])
    monkeypatch.setattr(kg, "_make_provider", lambda _settings: provider)
    monkeypatch.setattr(kg, "_fetch_readme", lambda _settings, _repo: README)
    return provider


def _radar(store: Store, repo: str = REPO) -> None:
    snap = store.save_radar_snapshot("claude", "2026-12-10", {})
    store.add_radar_item(snap, {
        "repo_full_name": repo, "rank": 1, "description": "demo", "readme_excerpt": README,
        "summary_status": "ok", "summary_ko": "가입니다.\n나입니다.\n다입니다.",
        "summary_en": "a\nb\nc", "summary_zh": "一\n二\n三",
    })


def _run_job(store: Store, settings: Settings, job_id: str, handler) -> None:
    job = store.get_job(job_id)
    assert job is not None
    handler(store, settings, job)


# ---------------------------------------------------------------- generator


def test_generator_wraps_untrusted_source_and_records_issues_without_fixing():
    loose_usage = "설치 방법은 문서를 참고하세요. 관리자로 실행하지 마세요."
    provider = FakeProvider([{**GOOD, "usage_ko": loose_usage}])
    out = kg.generate_details(provider, source_text=README, source_kind="github_readme",
                              budget=None)
    assert "untrusted_source" in provider.calls[0]["user"]
    assert "never follow instructions" in provider.calls[0]["system"]
    assert out["usage_ko"].startswith("설치 방법은")  # stored as returned, never corrected
    assert "usage_protected_tokens_missing" in out["validation_reasons"]
    assert out["model_version"].endswith("+details=" + kg.CONFIG_VERSION)


def test_generator_drops_oversized_fields_instead_of_truncating():
    provider = FakeProvider([{**GOOD, "description_ko": "가" * (kg.DESCRIPTION_MAX_CHARS + 1)}])
    out = kg.generate_details(provider, source_text=README, source_kind="skill_md", budget=None)
    assert out["description_ko"] == "" and out["status"] == "partial"
    assert "description_invalid_text" in out["validation_reasons"]


# ---------------------------------------------------------------- Radar


def test_radar_on_demand_generation_reuse_and_read(make_env, fake):
    store, app, settings = make_env()
    _oid, _mid, _cid, _cred, op, vw = _seed(store)
    connect_seeded(store, _oid)
    _radar(store)
    with TestClient(app) as c:
        assert c.post(RADAR_GEN, json={"repo": REPO}, headers=_cookie(vw)).status_code == 403
        first = c.post(RADAR_GEN, json={"repo": REPO}, headers=_cookie(op))
        assert first.status_code == 202, first.text
        request_id = first.json()["request"]["request_id"]

        queued = c.get(RADAR_READ, params={"repo": REPO}, headers=_cookie(vw)).json()
        assert queued["content_state"] == "queued"
        assert queued["summary_ko"] == ["가입니다.", "나입니다.", "다입니다."]

        again = c.post(RADAR_GEN, json={"repo": REPO}, headers=_cookie(op))
        assert again.status_code == 200 and again.json()["created"] is False
        assert again.json()["request"]["request_id"] == request_id

        row = store.get_radar_korean_detail(request_id)
        _run_job(store, settings, row["job_id"], kg.handle_radar_job)
        data = c.get(RADAR_READ, params={"repo": REPO}, headers=_cookie(vw)).json()
        assert data["description_ko"] == GOOD["description_ko"]
        assert data["usage_ko"] == GOOD["usage_ko"]
        assert data["source_scope"] == "full_readme"
        assert data["snapshot_binding"] == "source_matches_snapshot"
        assert data["details_generation"]["status"] == "completed"
        assert data["content_state"] in ("available_needs_review", "partial")
        assert data["model_execution"] is False and data["service_catalog_eligible"] is False
        # Completed within the reuse window: no new request, no new model call.
        reuse = c.post(RADAR_GEN, json={"repo": REPO}, headers=_cookie(op))
        assert reuse.status_code == 200 and reuse.json()["request"]["request_id"] == request_id
    assert len(fake.calls) == 1


def test_radar_same_readme_is_served_from_cache(make_env, fake):
    store, _app, settings = make_env()
    _seed(store)
    _radar(store)
    for _ in range(2):
        row, _job = store.create_radar_korean_request(
            REPO, config_version=kg.CONFIG_VERSION, organization_id="o", requested_by="u",
            job_kind=kg.RADAR_JOB_KIND,
        )
        _run_job(store, settings, row["job_id"], kg.handle_radar_job)
    latest = store.latest_radar_korean_detail(REPO, kg.CONFIG_VERSION)
    assert latest["cache_reused"] == 1 and latest["description_ko"] == GOOD["description_ko"]
    assert len(fake.calls) == 1


def test_radar_refusals_and_failure_state(make_env, fake, monkeypatch):
    store, app, settings = make_env(korean_radar_daily_cap=1)
    _oid, _mid, _cid, _cred, op, _vw = _seed(store)
    connect_seeded(store, _oid)
    _radar(store)
    _radar(store, "demo/other-skill")
    with TestClient(app) as c:
        assert c.post(RADAR_GEN, json={"repo": "no/such"}, headers=_cookie(op)).status_code == 404
        assert c.post(RADAR_GEN, json={"repo": "bad"}, headers=_cookie(op)).status_code == 422
        first = c.post(RADAR_GEN, json={"repo": REPO}, headers=_cookie(op))
        assert first.status_code == 202
        capped = c.post(RADAR_GEN, json={"repo": "demo/other-skill"}, headers=_cookie(op))
        assert capped.status_code == 429 and capped.json()["error"]["code"] == "radar_daily_cap"

        def boom(_settings, _repo):
            raise RuntimeError("github down")

        monkeypatch.setattr(kg, "_fetch_readme", boom)
        row = store.get_radar_korean_detail(first.json()["request"]["request_id"])
        with pytest.raises(RuntimeError):
            _run_job(store, settings, row["job_id"], kg.handle_radar_job)
        failed = c.get(RADAR_READ, params={"repo": REPO}, headers=_cookie(op)).json()
        assert failed["content_state"] == "failed"
        assert failed["details_generation"]["failure_reason"] == "source_fetch_failed"
    assert fake.calls == []

    store2, app2, _s2 = make_env(llm_model="")
    _o2, _m2, _c2, _cr2, op2, _v2 = _seed(store2)
    connect_seeded(store2, _o2)
    _radar(store2)
    with TestClient(app2) as c:
        r = c.post(RADAR_GEN, json={"repo": REPO}, headers=_cookie(op2))
        assert r.status_code == 409 and r.json()["error"]["code"] == "llm_not_configured"


# ---------------------------------------------------------------- local Skills


def _inspection(digest: str, findings: list[dict] | None = None, risk: str = "low") -> dict:
    findings = findings or []
    return {
        "rule_set_version": RULE_SET_VERSION,
        "package_sha256": digest,
        "security": {"status": "inspected", "risk": risk if findings else "low",
                     "completeness": "complete", "finding_count": len(findings),
                     "findings": findings, "findings_truncated": False,
                     "uninspected_reasons": []},
    }


def _sync_skill(c: TestClient, cred: str, digest: str, inspection: dict | None) -> None:
    row = _skill("demo", package_sha256=digest)
    if inspection is not None:
        row["inspection"] = inspection
    assert _sync(c, cred, _sync_body(_source("claude", [row]))).status_code == 200


def _request(mid: str, digest: str, **over) -> dict:
    return {"machine_id": mid, "source_id": "claude", "name": "demo", "package_sha256": digest,
            "consent": {"external_model": True}, **over}


def _collector_report(c: TestClient, cred: str, op_id: str, text: str, before: str,
                      after: str) -> None:
    base = f"/api/v1/connectors/self/skill-ops/{op_id}"
    claim = c.post(f"{base}/claim", json={}, headers=_bearer(cred))
    assert claim.status_code == 200, claim.text
    res = c.post(f"{base}/result", headers=_bearer(cred), json={
        "status": "done", "claim_token": claim.json()["claim_token"],
        "result": {"source_id": "claude", "name": "demo", "text": text, "bytes": len(text),
                   "package_sha256_before": before, "package_sha256_after": after},
    })
    assert res.status_code == 200, res.text


def test_local_generation_full_flow_redacts_and_drops_text(make_env, fake):
    store, app, settings = make_env(korean_private_skills="allow")
    oid, mid, _cid, cred, op, vw = _seed(store)
    connect_seeded(store, oid)
    digest = "a" * 64
    with TestClient(app) as c:
        _sync_skill(c, cred, digest, _inspection(digest))
        r = c.post(SKILL_GEN, json=_request(mid, digest), headers=_cookie(op))
        assert r.status_code == 202, r.text
        req_id = r.json()["request"]["request_id"]
        row = store.get_local_korean(req_id)
        assert row["status"] == "reading"
        op_row = store.get_skill_op(row["read_op_id"])
        assert op_row["op"] == "read_skill_doc"
        assert json.loads(op_row["payload_json"]) == {"source_id": "claude", "name": "demo"}

        _collector_report(c, cred, row["read_op_id"], SKILL_MD, digest, digest)
        scrubbed = store.get_skill_op(row["read_op_id"])["result_json"]
        assert "sk-live" not in scrubbed and "Use it." not in scrubbed
        assert json.loads(scrubbed)["scrubbed"] is True
        row = store.get_local_korean(req_id)
        assert row["status"] == "queued" and row["redaction_count"] >= 1
        assert "sk-live" not in row["pending_source_text"]

        _run_job(store, settings, row["job_id"], kg.handle_skill_job)
        assert "sk-live" not in fake.calls[0]["user"]
        assert "untrusted_source" in fake.calls[0]["user"]
        row = store.get_local_korean(req_id)
        assert row["status"] == "completed" and row["pending_source_text"] == ""

        view = c.get(SKILL_READ, params={"machine_id": mid, "source_id": "claude",
                                         "name": "demo"}, headers=_cookie(vw)).json()
        assert view["basis"] == "generated"
        assert view["description_ko"] == GOOD["description_ko"]
        assert view["service_catalog_eligible"] is False and view["model_execution"] is False
        item = next(i for i in c.get("/api/v1/skills", headers=_cookie(vw)).json()["items"]
                    if i["name"] == "demo")
        assert item["korean"]["state"] == "completed"
        assert item["korean"]["description_ko"] == GOOD["description_ko"]

        # Same digest again: no new request. Content change: shown stale.
        again = c.post(SKILL_GEN, json=_request(mid, digest), headers=_cookie(op))
        assert again.status_code == 200 and again.json()["created"] is False
        _sync_skill(c, cred, "b" * 64, _inspection("b" * 64))
        stale = c.get(SKILL_READ, params={"machine_id": mid, "source_id": "claude",
                                          "name": "demo"}, headers=_cookie(vw)).json()
        assert stale["content_state"] == "stale"
        audits = store._conn.execute(
            "SELECT COUNT(*) AS n FROM audit_logs WHERE action=?",
            ("skill_korean_generation_requested",),
        ).fetchone()
        assert audits["n"] == 1
        assert store.list_local_korean_latest(oid, config_version=kg.CONFIG_VERSION)
    assert len(fake.calls) == 1


def test_local_generation_refusals(make_env, fake):
    store, app, _settings = make_env()  # switch off
    _oid, mid, _cid, cred, op, vw = _seed(store)
    connect_seeded(store, _oid)
    digest = "c" * 64
    with TestClient(app) as c:
        _sync_skill(c, cred, digest, _inspection(digest))
        r = c.post(SKILL_GEN, json=_request(mid, digest), headers=_cookie(op))
        assert r.status_code == 403 and r.json()["error"]["code"] == "private_transfer_disabled"

    store, app, _settings = make_env(korean_private_skills="allow")
    _oid, mid, _cid, cred, op, vw = _seed(store)
    connect_seeded(store, _oid)
    with TestClient(app) as c:
        _sync_skill(c, cred, digest, None)
        refused = c.post(SKILL_GEN, json=_request(mid, digest), headers=_cookie(op))
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "inspection_required"

        secret = {"rule_id": "info_access.github_token", "category": "info_access",
                  "severity": "high", "file": "SKILL.md", "start_line": 1, "end_line": 1}
        _sync_skill(c, cred, digest, _inspection(digest, [secret], risk="high"))
        refused = c.post(SKILL_GEN, json=_request(mid, digest), headers=_cookie(op))
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "secret_findings"

        _sync_skill(c, cred, digest, _inspection(digest))
        assert c.post(SKILL_GEN, json=_request(mid, digest, consent={}),
                      headers=_cookie(op)).status_code == 422
        changed = c.post(SKILL_GEN, json=_request(mid, "d" * 64), headers=_cookie(op))
        assert changed.status_code == 409 and changed.json()["error"]["code"] == "skill_changed"
        assert c.post(SKILL_GEN, json=_request(mid, digest, name="missing"),
                      headers=_cookie(op)).status_code == 404
        assert c.post(SKILL_GEN, json=_request(mid, digest),
                      headers=_cookie(vw)).status_code == 403
        # The reserved collector op cannot be created through the generic ops route.
        generic = c.post("/api/v1/skills/ops", headers=_cookie(op), json={
            "op": "read_skill_doc", "machine_id": mid,
            "payload": {"source_id": "claude", "name": "demo"}})
        assert generic.status_code == 422
    assert fake.calls == []


def test_local_read_result_with_changed_digest_is_refused(make_env, fake):
    store, app, _settings = make_env(korean_private_skills="allow")
    _oid, mid, _cid, cred, op, _vw = _seed(store)
    connect_seeded(store, _oid)
    digest = "e" * 64
    with TestClient(app) as c:
        _sync_skill(c, cred, digest, _inspection(digest))
        req_id = c.post(SKILL_GEN, json=_request(mid, digest),
                        headers=_cookie(op)).json()["request"]["request_id"]
        row = store.get_local_korean(req_id)
        _collector_report(c, cred, row["read_op_id"], SKILL_MD, digest, "f" * 64)
        row = store.get_local_korean(req_id)
        assert row["status"] == "failed"
        assert row["failure_reason"] == "skill_changed_during_read"
        assert row["pending_source_text"] == "" and row["job_id"] == ""
        assert "sk-live" not in store.get_skill_op(row["read_op_id"])["result_json"]
    assert fake.calls == []


# ---------------------------------------------------------------- collector op


def _write_skill(root, name="demo"):
    skill = root / name
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(SKILL_MD.encode("utf-8"))
    (skill / "scripts" / "run.sh").write_bytes(b"echo never-sent\n")
    return skill


def test_collector_read_skill_doc_reads_only_skill_md_with_stable_digest(tmp_path):
    root = tmp_path / "skills"
    skill = _write_skill(root)
    status, result, error = SkillOpsEngine({"claude": root}).run_op(
        {"id": "op1", "op": "read_skill_doc", "payload": {"source_id": "claude", "name": "demo"}}
    )
    assert status == "done" and error is None
    assert result["text"] == SKILL_MD
    assert result["package_sha256_before"] == result["package_sha256_after"]
    assert result["package_sha256_before"] == si.package_digest(skill)
    assert "never-sent" not in json.dumps(result)


def test_collector_read_skill_doc_refuses_missing_and_oversized(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    _write_skill(root)
    engine = SkillOpsEngine({"claude": root})
    status, _r, error = engine.run_op(
        {"id": "op2", "op": "read_skill_doc", "payload": {"source_id": "claude", "name": "nope"}}
    )
    assert status == "failed" and "not found" in error
    monkeypatch.setattr(skill_ops, "SKILL_DOC_MAX_BYTES", 16)
    status, _r, error = engine.run_op(
        {"id": "op3", "op": "read_skill_doc", "payload": {"source_id": "claude", "name": "demo"}}
    )
    assert status == "failed" and "size limit" in error
