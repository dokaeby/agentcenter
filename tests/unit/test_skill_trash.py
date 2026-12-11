"""Skill trash: listing, permanent delete, 30-day retention. Own fixtures only;
no network, Git, Skill execution or production data."""

import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from connector import skill_backup as recovery
from connector.skill_ops import SkillOpsEngine, SkillOpsRunner

from agentcenter.services import local_skills as svc


@pytest.fixture()
def world(tmp_path):
    root = tmp_path / "skills"
    skill = root / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: fixture description\n---\nbody", encoding="utf-8"
    )
    (skill / "empty").mkdir()
    return root, skill, SkillOpsEngine({"test": root})


def run(engine, op, *, op_id=None, **payload):
    return engine.run_op(
        {"id": op_id or uuid.uuid4().hex, "op": op, "payload": {"source_id": "test", **payload}}
    )


def _manifest(root, backup_id):
    return root / ".backups" / backup_id / "manifest.json"


def _set_created(root, backup_id, value):
    path = _manifest(root, backup_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    if value is None:
        data.pop("created_at", None)
    else:
        data["created_at"] = value
    path.write_text(json.dumps(data), encoding="utf-8")


def test_list_separates_trash_from_plain_backups_and_changes_nothing(world):
    root, skill, engine = world
    _, plain, _ = run(engine, "backup", name="demo")
    _, deleted, _ = run(engine, "uninstall", name="demo")
    before = sorted(p.as_posix() for p in root.rglob("*"))
    status, listing, _ = run(engine, "list_trash")
    assert status == "done"
    assert sorted(p.as_posix() for p in root.rglob("*")) == before
    assert [i["backup_id"] for i in listing["items"]] == [deleted["backup_id"]]
    item = listing["items"][0]
    assert plain["backup_id"] != item["backup_id"]
    assert item["source_id"] == "test" and item["name"] == "demo"
    assert item["description"] == "fixture description"
    assert item["description_state"] == "available"
    assert item["state"] == "ready" and item["file_count"] == 1
    assert item["restore_available"] is True and item["restore_enabled"] is False
    assert item["purge_available"] is True and item["purge_requires_confirmation"] is True
    assert listing["service_catalog_eligible"] is False


def test_deleted_and_expiry_times_use_recorded_utc_and_30_day_boundary(world):
    root, _skill, _engine = world
    _, deleted, _ = run(_engine, "uninstall", name="demo")
    stamp = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    _set_created(root, deleted["backup_id"], stamp.isoformat())
    boundary = stamp + timedelta(days=30)
    before = recovery.trash_items(root, now=boundary - timedelta(microseconds=1))["items"][0]
    at = recovery.trash_items(root, now=boundary)["items"][0]
    assert before["deleted_at"] == stamp.isoformat()
    assert before["expires_at"] == boundary.isoformat()
    assert before["expired"] is False and at["expired"] is True


@pytest.mark.parametrize("value", [None, "not-a-date", "2026-11-01T12:00:00"])
def test_legacy_item_without_trusted_time_is_never_auto_purged(world, value):
    root, _skill, engine = world
    _, deleted, _ = run(engine, "uninstall", name="demo")
    _set_created(root, deleted["backup_id"], value)
    far = datetime(2030, 1, 1, tzinfo=UTC)
    item = recovery.trash_items(root, now=far)["items"][0]
    assert item["deleted_at"] is None and item["expires_at"] is None
    assert item["deleted_at_state"] == "unavailable_legacy" and item["expired"] is False
    assert recovery.purge_expired_trash(root, now=far) == {"purged": 0, "failed": 0}
    assert (root / ".trash" / deleted["trashed"]).is_dir()


def test_purge_requires_confirmation_and_exact_name(world):
    root, _skill, engine = world
    _, deleted, _ = run(engine, "uninstall", name="demo")
    content = root / ".trash" / deleted["trashed"]
    assert run(engine, "purge_trash", backup_id=deleted["backup_id"], name="demo")[0] == "failed"
    status, _, error = run(
        engine, "purge_trash", backup_id=deleted["backup_id"], name="other", confirmed=True
    )
    assert status == "failed" and "mismatch" in error
    assert content.is_dir()


def test_purge_removes_only_trash_files_and_keeps_tombstone(world):
    root, skill, engine = world
    _, plain, _ = run(engine, "backup", name="demo")
    (root / "keep").mkdir()
    (root / "keep" / "SKILL.md").write_bytes(b"installed")
    _, deleted, _ = run(engine, "uninstall", name="demo")
    status, result, _ = run(
        engine, "purge_trash", backup_id=deleted["backup_id"], name="demo", confirmed=True
    )
    assert status == "done" and result["purged"] == "demo"
    assert not (root / ".trash" / deleted["trashed"]).exists()
    assert list((root / ".trash").iterdir()) == []
    tomb = json.loads(_manifest(root, deleted["backup_id"]).read_text(encoding="utf-8"))
    assert tomb["state"] == "purged" and tomb["purge_reason"] == "user_request"
    assert (root / ".backups" / plain["backup_id"] / "content" / "SKILL.md").is_file()
    assert (root / "keep" / "SKILL.md").read_bytes() == b"installed"
    assert run(engine, "list_trash")[1]["items"] == []
    status, _, error = run(engine, "restore", backup_id=deleted["backup_id"], confirmed=True)
    assert status == "failed" and "incomplete" in error


def test_plain_backup_cannot_be_purged(world):
    root, _skill, engine = world
    _, plain, _ = run(engine, "backup", name="demo")
    status, _, error = run(
        engine, "purge_trash", backup_id=plain["backup_id"], name="demo", confirmed=True
    )
    assert status == "failed" and "not a trash item" in error
    assert (root / ".backups" / plain["backup_id"] / "content" / "SKILL.md").is_file()


def test_repeat_purge_with_new_operation_reports_already_purged(world):
    root, _skill, engine = world
    _, deleted, _ = run(engine, "uninstall", name="demo")
    args = {"backup_id": deleted["backup_id"], "name": "demo", "confirmed": True}
    assert run(engine, "purge_trash", **args)[0] == "done"
    status, again, _ = run(engine, "purge_trash", **args)
    assert status == "done" and again["already_purged"] is True


def test_interrupted_purge_is_listed_and_resumes(world, monkeypatch):
    root, _skill, engine = world
    _, deleted, _ = run(engine, "uninstall", name="demo")

    def boom(_root, _tree):
        raise OSError("disk busy")

    monkeypatch.setattr(recovery, "_remove_tree", boom)
    args = {"backup_id": deleted["backup_id"], "name": "demo", "confirmed": True}
    status, result, _ = run(engine, "purge_trash", **args)
    assert status == "failed" and result["execution_receipt"]["state"] == "outcome_unknown"
    item = run(engine, "list_trash")[1]["items"][0]
    assert item["state"] == "purge_incomplete"
    assert item["restore_available"] is False and "purge_in_progress" in item[
        "restore_block_reasons"
    ]
    monkeypatch.undo()
    assert recovery.purge_trash(root, deleted["backup_id"], name="demo", confirmed=True)[
        "purged"
    ] == "demo"
    assert list((root / ".trash").iterdir()) == []


def test_restore_conflict_is_reported_in_listing(world):
    root, _skill, engine = world
    _, deleted, _ = run(engine, "uninstall", name="demo")
    assert run(engine, "restore", backup_id=deleted["backup_id"], confirmed=True)[0] == "done"
    item = run(engine, "list_trash")[1]["items"][0]
    assert item["restore_available"] is False
    assert item["restore_block_reasons"] == ["target_exists"]
    assert (root / ".disabled" / "demo" / "SKILL.md").is_file()


def test_tampered_trash_is_listed_unverified_and_not_restorable(world):
    root, _skill, engine = world
    _, deleted, _ = run(engine, "uninstall", name="demo")
    (root / ".trash" / deleted["trashed"] / "SKILL.md").write_bytes(b"tampered")
    item = run(engine, "list_trash")[1]["items"][0]
    assert item["state"] == "integrity_unverified"
    assert item["restore_available"] is False and item["description"] is None


def test_retention_cleanup_purges_only_expired_items(world):
    root, skill, engine = world
    _, old, _ = run(engine, "uninstall", name="demo")
    skill.mkdir()
    (skill / "SKILL.md").write_bytes(b"second")
    _, fresh, _ = run(engine, "uninstall", name="demo")
    now = datetime(2026, 12, 10, tzinfo=UTC)
    _set_created(root, old["backup_id"], (now - timedelta(days=30)).isoformat())
    _set_created(root, fresh["backup_id"], (now - timedelta(days=29)).isoformat())
    assert recovery.purge_expired_trash(root, now=now) == {"purged": 1, "failed": 0}
    assert not (root / ".trash" / old["trashed"]).exists()
    assert (root / ".trash" / fresh["trashed"] / "SKILL.md").read_bytes() == b"second"
    tomb = json.loads(_manifest(root, old["backup_id"]).read_text(encoding="utf-8"))
    assert tomb["purge_reason"] == "retention_expired"


def test_runner_cleanup_is_off_by_default(world, monkeypatch):
    root, _skill, engine = world
    _, deleted, _ = run(engine, "uninstall", name="demo")
    _set_created(root, deleted["backup_id"], "2000-01-01T00:00:00+00:00")
    monkeypatch.delenv("AGENTCENTER_SKILL_TRASH_AUTO_PURGE", raising=False)

    class HTTP:
        def get_json(self, path):
            return {"ops": []}

        def post_json(self, path, payload):
            return 200, {}

    runner = SkillOpsRunner(HTTP(), engine=engine)
    runner.poll_once()
    assert (root / ".trash" / deleted["trashed"]).is_dir()
    monkeypatch.setenv("AGENTCENTER_SKILL_TRASH_AUTO_PURGE", "1")
    runner.poll_once()
    assert not (root / ".trash" / deleted["trashed"]).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction fixture")
def test_purge_refuses_junction_inside_trash_item(world, tmp_path):
    import _winapi

    root, _skill, engine = world
    _, deleted, _ = run(engine, "uninstall", name="demo")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim.txt").write_bytes(b"keep")
    _winapi.CreateJunction(str(outside), str(root / ".trash" / deleted["trashed"] / "link"))
    status, _, _ = run(
        engine, "purge_trash", backup_id=deleted["backup_id"], name="demo", confirmed=True
    )
    assert status == "failed"
    assert (outside / "victim.txt").read_bytes() == b"keep"


def test_server_validation_for_trash_ops():
    assert "list_trash" in svc.READ_OPS and "purge_trash" in svc.WRITE_OPS
    assert svc.validate_op_payload("list_trash", {"source_id": "s"}) == {"source_id": "s"}
    good = {"source_id": "s", "backup_id": "a" * 32, "name": "demo", "confirmed": True}
    assert svc.validate_op_payload("purge_trash", good) == good
    for bad in (
        {**good, "confirmed": False},
        {**good, "backup_id": "../x"},
        {**good, "name": "../demo"},
        {k: v for k, v in good.items() if k != "name"},
    ):
        with pytest.raises(svc.SkillValidationError):
            svc.validate_op_payload("purge_trash", bad)
