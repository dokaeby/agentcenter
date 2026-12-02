"""ops.backup/restore/deletion_markers — 백업 집합·복원 검증 단위 테스트."""

from __future__ import annotations

import json

import pytest

from agentcenter.artifacts.base import create_ref
from agentcenter.artifacts.local import LocalArtifactStore
from agentcenter.config import Settings
from agentcenter.ops import backup as bk
from agentcenter.ops import deletion_markers as dm
from agentcenter.ops import restore as rs
from agentcenter.store.db import Store


@pytest.fixture()
def env(tmp_path):
    store = Store(tmp_path / "src.db")
    settings = Settings(
        mode="debug",
        db_path=tmp_path / "src.db",
        artifact_root=tmp_path / "artifacts",
    )
    yield store, settings, tmp_path
    store.close()


def _add_artifact(store: Store, settings: Settings, org_id: str, data: bytes = b"blob"):
    astore = LocalArtifactStore(settings.artifact_root)
    put = astore.put(org_id, data, media_type="application/octet-stream")
    return create_ref(store, org_id, put)


def test_backup_creates_manifest_and_copies_artifacts(env) -> None:
    store, settings, tmp_path = env
    org = store.create_organization("OrgB")
    org_id = str(org["id"])
    ref = _add_artifact(store, settings, org_id, b"hello-artifact")

    dest = tmp_path / "backup1"
    manifest = bk.create_backup(store, settings, dest, freeze_performed=True)

    assert manifest["backup_id"].startswith("bak-")
    assert manifest["consistent"] is True
    assert manifest["db"]["sha256"]
    entries = manifest["artifacts"]["entries"]
    assert len(entries) == 1
    assert entries[0]["status"] == "ok"
    assert entries[0]["artifact_id"] == str(ref["id"])
    # artifact 파일이 실제로 복사됐고 해시가 DB ref와 일치한다.
    copied = dest / entries[0]["backup_path"]
    assert copied.exists()
    assert manifest["artifacts"]["verification"]["missing"] == 0
    assert manifest["artifacts"]["verification"]["hash_mismatch"] == 0
    # manifest 파일 존재 + 비밀 키 미포함 확인
    mfile = dest / manifest["manifest_file"]
    assert mfile.exists()
    text = mfile.read_text()
    assert "encryption_key" not in text or "encryption_key_ref" in text


def test_backup_flags_missing_artifact(env) -> None:
    store, settings, tmp_path = env
    org = store.create_organization("OrgM")
    org_id = str(org["id"])
    ref = _add_artifact(store, settings, org_id, b"gone")
    # blob 파일을 지워 missing 상황을 만든다.
    astore = LocalArtifactStore(settings.artifact_root)
    (astore.path_for(org_id, str(ref["storage_key"]))).unlink()

    manifest = bk.create_backup(store, settings, tmp_path / "b2")
    v = manifest["artifacts"]["verification"]
    assert v["missing"] == 1
    assert manifest["artifacts"]["entries"][0]["status"] == "missing"


def test_verify_backup_set_and_db_refs(env) -> None:
    store, settings, tmp_path = env
    org = store.create_organization("OrgV")
    org_id = str(org["id"])
    _add_artifact(store, settings, org_id, b"verify-me")
    dest = tmp_path / "backupV"
    manifest = bk.create_backup(store, settings, dest)

    set_check = rs.verify_backup_set(dest)
    assert set_check["ok"] is True

    refs = rs.verify_db_refs(store, manifest)
    assert refs["ok"] is True
    assert refs["db_refs_total"] == 1

    # manifest에서 항목을 빼면 ref_only 불일치가 보고돼야 한다.
    bad = json.loads(json.dumps(manifest))
    bad["artifacts"]["entries"] = []
    refs2 = rs.verify_db_refs(store, bad)
    assert refs2["ok"] is False
    assert refs2["ref_only_count"] == 1


def test_deletion_markers_record_and_apply(env) -> None:
    store, settings, tmp_path = env
    marker_path = tmp_path / "markers.jsonl"
    org = store.create_organization("OrgD")
    org_id = str(org["id"])
    ref = _add_artifact(store, settings, org_id, b"to-delete")

    m = dm.record_marker(
        organization_id=org_id,
        target_kind="artifact",
        target_id=str(ref["id"]),
        path=marker_path,
    )
    assert m["target_id"] == str(ref["id"])

    markers = dm.list_markers(path=marker_path)
    assert len(markers) == 1
    stats = dm.apply_markers(store, markers)
    assert stats["artifact_marked"] == 1
    after = store.get_artifact_ref(str(ref["id"]))
    assert after is not None and after["deleted_at"]


def test_run_post_restore_invalidates_authority(env) -> None:
    """복원 후 단계 — 삭제표식 재적용 + epoch 발급 + 승인/operation 무효화."""
    store, settings, tmp_path = env
    org = store.create_organization("OrgR")
    org_id = str(org["id"])
    _add_artifact(store, settings, org_id, b"r1")

    # 백업 이후의 '최신' 삭제표식 — 별도 마커 저장소에 기록.
    marker_path = tmp_path / "live_markers.jsonl"
    refs = store._conn.execute("SELECT id FROM artifact_refs").fetchall()
    dm.record_marker(
        organization_id=org_id,
        target_kind="artifact",
        target_id=str(refs[0]["id"]),
        path=marker_path,
    )

    dest = tmp_path / "backupR"
    bk.create_backup(store, settings, dest)

    # 승인·operation을 직접 만든다 — pending 승인 1건 + planned op 1건.
    source = store.create_source(organization_id=org_id, source_url="https://x")
    asset = store.create_asset(
        organization_id=org_id, source_id=str(source["id"]), name="a", asset_type="skill"
    )
    version = store.create_asset_version(
        asset_id=str(asset["id"]), source_ref="v", content_hash="h"
    )
    op = store.create_change_operation(
        organization_id=org_id,
        action="install",
        asset_version_id=str(version["id"]),
        plan_hash="ph",
        created_by="u1",
    )
    approval = store.create_approval(
        organization_id=org_id,
        operation_id=str(op["id"]),
        purpose="apply",
        plan_hash="ph",
        expected_version=1,
        requested_by="u1",
    )

    # 최신 마커 경로를 env로 지정 — apply_deletion_markers_from_backup이
    # 백업본 + 최신 저장소 둘 다 읽는다.
    import os

    os.environ["AGENTCENTER_DELETION_MARKER_PATH"] = str(marker_path)
    try:
        report = rs.run_post_restore(
            store, settings, backup_dir=dest, actor="test", bump_epoch=True
        )
    finally:
        os.environ.pop("AGENTCENTER_DELETION_MARKER_PATH", None)

    assert report["backup_set"]["ok"] is True
    assert report["db_refs"]["ok"] is True
    assert report["read_only"] is False
    assert report["new_epoch"] == 2
    assert report["deletion_markers"]["artifact_marked"] >= 1
    # 삭제표식 재적용 — artifact_refs.deleted_at 설정됨.
    row = store.get_artifact_ref(str(refs[0]["id"]))
    assert row is not None and row["deleted_at"]

    if approval is not None:
        after = store.get_approval(str(approval["id"]))
        assert after is not None and after["decision"] == "invalidated"


def _make_pending_approval(store: Store, org_id: str):
    source = store.create_source(organization_id=org_id, source_url="https://x")
    asset = store.create_asset(
        organization_id=org_id, source_id=str(source["id"]), name="a", asset_type="skill"
    )
    version = store.create_asset_version(
        asset_id=str(asset["id"]), source_ref="v", content_hash="h"
    )
    op = store.create_change_operation(
        organization_id=org_id,
        action="install",
        asset_version_id=str(version["id"]),
        plan_hash="ph",
        created_by="u1",
    )
    approval = store.create_approval(
        organization_id=org_id,
        operation_id=str(op["id"]),
        purpose="apply",
        plan_hash="ph",
        expected_version=1,
        requested_by="u1",
    )
    return op, approval


def test_invalidate_restored_authority_revokes_global_authority(env) -> None:
    """복원 무효화는 조직 스코프 외에 세션·커넥터·등록 토큰·outbox·
    jobs·멱등 기록까지 전역 폐기한다 — 과거 세대 자격이 살아나지 않게."""
    store, settings, tmp_path = env
    org = store.create_organization("OrgG")
    org_id = str(org["id"])
    user = store.create_user("iss-g", "sub-g")
    assert user is not None
    store.create_session(str(user["id"]), "sess-hash-1")
    store.create_connector(org_id, "mach-g", "cred-hash-g")
    store.create_connector_enrollment(org_id, "mach-g", "enroll-hash-g")
    store.enqueue_outbox("agg-g", "evt.g", org_id)
    job = store.create_job("sync", org_id)
    with store.tx() as c:
        c.execute(
            "UPDATE jobs SET state='running', lease_owner='w1', lease_until='x' WHERE id=?",
            (str(job["id"]),),
        )
    claim = store.idempotency_claim("p1", "/r", "kh", "bh")
    assert claim["state"] == "claimed"

    stats = rs.invalidate_restored_authority(store, actor="t")
    assert stats["sessions_revoked"] == 1
    assert stats["connectors_revoked"] == 1
    assert stats["enrollments_discarded"] == 1
    assert stats["outbox_discarded"] == 1
    assert stats["jobs_requeued"] == 1
    assert stats["idempotency_purged"] == 1

    row = store._conn.execute(
        "SELECT revoked_at FROM auth_sessions WHERE id='sess-hash-1'"
    ).fetchone()
    assert row is not None and row["revoked_at"]
    conn = store._conn.execute(
        "SELECT revoked_at FROM connectors WHERE machine_id='mach-g'"
    ).fetchone()
    assert conn is not None and conn["revoked_at"]
    enr = store._conn.execute(
        "SELECT consumed_at FROM connector_enrollments WHERE machine_id='mach-g'"
    ).fetchone()
    assert enr is not None and enr["consumed_at"]
    ob = store._conn.execute("SELECT published_at FROM outbox").fetchone()
    assert ob is not None and ob["published_at"]
    jb = store._conn.execute("SELECT state, lease_owner FROM jobs").fetchone()
    assert jb is not None and jb["state"] == "queued" and jb["lease_owner"] is None
    assert (
        store._conn.execute("SELECT COUNT(*) c FROM idempotency_records").fetchone()["c"]
        == 0
    )


def test_run_post_restore_read_only_skips_destructive(env) -> None:
    """검증 불일치(read_only) 시 삭제표식·epoch·권한 무효화를 수행하지
    않는다 — 부분 적용이 복원 상태를 더 나쁘게 만들기 때문."""
    store, settings, tmp_path = env
    org = store.create_organization("OrgRO")
    org_id = str(org["id"])
    ref = _add_artifact(store, settings, org_id, b"ro-blob")
    _op, approval = _make_pending_approval(store, org_id)

    dest = tmp_path / "backupRO"
    bk.create_backup(store, settings, dest)

    # 복원 "대상"의 blob을 손상 — verify_restored_blobs 실패를 유도한다.
    astore = LocalArtifactStore(settings.artifact_root)
    (astore.path_for(org_id, str(ref["storage_key"]))).unlink()

    report = rs.run_post_restore(
        store, settings, backup_dir=dest, actor="t", bump_epoch=True
    )
    assert report["backup_set"]["ok"] is True
    assert report["db_refs"]["ok"] is True
    assert report["restored_blobs"]["ok"] is False
    assert report["read_only"] is True
    assert report["deletion_markers"] == {"skipped": "read_only"}
    assert report["authority"] == {"skipped": "read_only"}
    # epoch·승인 무효화는 실행되지 않는다.
    assert report["new_epoch"] == 1
    assert settings.recovery_epoch == 1
    pa = store.get_approval(str(approval["id"]))
    assert pa is not None and pa["decision"] == "pending"


def test_run_post_restore_force_destructive_overrides_read_only(env) -> None:
    """--force-destructive는 불일치를 알고 진행할 때만 — 명시 플래그로만."""
    store, settings, tmp_path = env
    org = store.create_organization("OrgFD")
    org_id = str(org["id"])
    ref = _add_artifact(store, settings, org_id, b"fd-blob")
    _op, approval = _make_pending_approval(store, org_id)
    dest = tmp_path / "backupFD"
    bk.create_backup(store, settings, dest)
    astore = LocalArtifactStore(settings.artifact_root)
    (astore.path_for(org_id, str(ref["storage_key"]))).unlink()

    report = rs.run_post_restore(
        store,
        settings,
        backup_dir=dest,
        actor="t",
        bump_epoch=True,
        force_destructive=True,
    )
    assert report["read_only"] is True
    assert report["destructive_allowed"] is True
    assert report["authority"]["pending_invalidated"] >= 1
    pa = store.get_approval(str(approval["id"]))
    assert pa is not None and pa["decision"] == "invalidated"


def test_restore_artifacts_from_backup_roundtrip(env) -> None:
    """manifest backup_path→storage_key 재배치 — 해시 검증·멱등·경로 이탈 차단."""
    store, settings, tmp_path = env
    org = store.create_organization("OrgRA")
    org_id = str(org["id"])
    ref = _add_artifact(store, settings, org_id, b"restore-me")
    dest = tmp_path / "backupRA"
    manifest = bk.create_backup(store, settings, dest)

    astore = LocalArtifactStore(settings.artifact_root)
    target = astore.path_for(org_id, str(ref["storage_key"]))
    target.unlink()
    assert not target.exists()

    stats = rs.restore_artifacts_from_backup(settings, dest, manifest)
    assert stats["ok"] is True
    assert stats["restored"] == 1
    assert target.exists()

    # 멱등 — 재실행은 기존 파일을 해시 대조 후 건너뛴다.
    stats2 = rs.restore_artifacts_from_backup(settings, dest, manifest)
    assert stats2["restored"] == 0
    assert stats2["skipped_existing"] == 1

    # 조작된 manifest의 경로 이탈은 거부된다.
    bad = json.loads(json.dumps(manifest))
    bad["artifacts"]["entries"][0]["backup_path"] = "../escape"
    stats3 = rs.restore_artifacts_from_backup(settings, dest, bad)
    assert stats3["ok"] is False
    assert stats3["problems"][0]["problem"] == "path_escape"


def test_verify_restored_blobs_detects_missing(env) -> None:
    store, settings, tmp_path = env
    org = store.create_organization("OrgVB")
    org_id = str(org["id"])
    ref = _add_artifact(store, settings, org_id, b"blob-check")
    assert rs.verify_restored_blobs(store, settings)["ok"] is True
    astore = LocalArtifactStore(settings.artifact_root)
    (astore.path_for(org_id, str(ref["storage_key"]))).unlink()
    blobs = rs.verify_restored_blobs(store, settings)
    assert blobs["ok"] is False
    assert blobs["missing"] == 1


def test_backup_encryption_key_resolution(tmp_path) -> None:
    assert bk.backup_encryption_key({}) == ("", "")
    keyfile = tmp_path / "k"
    keyfile.write_text("key-material\n")
    k, ref = bk.backup_encryption_key(
        {"AGENTCENTER_BACKUP_ENCRYPTION_KEY_FILE": str(keyfile)}
    )
    assert k == "key-material"
    assert ref.startswith("file:")
    k2, ref2 = bk.backup_encryption_key(
        {
            "AGENTCENTER_BACKUP_ENCRYPTION_KEY": "raw-pass",
            "AGENTCENTER_BACKUP_ENCRYPTION_KEY_REF": "vault://backup/1",
        }
    )
    assert k2 == "raw-pass"
    assert ref2 == "vault://backup/1"


def test_backup_encryption_roundtrip(env) -> None:
    """openssl+tar가 있으면 암호화→복호화→verify_backup_set 전수 대조."""
    import shutil

    if shutil.which("openssl") is None or shutil.which("tar") is None:
        pytest.skip("openssl/tar not available")
    store, settings, tmp_path = env
    org = store.create_organization("OrgEnc")
    org_id = str(org["id"])
    _add_artifact(store, settings, org_id, b"enc-blob")
    dest = tmp_path / "backupEnc"
    bk.create_backup(store, settings, dest)

    meta = bk.encrypt_backup_set(
        dest, key="test-passphrase-0123456789abcdef", key_ref="test:ref"
    )
    archive = tmp_path / meta["archive"]
    assert archive.exists() and archive.stat().st_size > 0
    sidecar = tmp_path / f"{meta['archive']}.meta.json"
    # 사이드카에는 키 원문이 아니라 참조만 있어야 한다.
    sidecar_text = sidecar.read_text()
    assert "test-passphrase" not in sidecar_text
    assert meta["key_ref"] == "test:ref"

    report = bk.verify_encrypted_backup(archive, key="test-passphrase-0123456789abcdef")
    assert report["ok"] is True

    # 잘못된 키는 복호화 단계에서 실패한다.
    with pytest.raises(bk.BackupError):
        bk.decrypt_backup_set(
            archive, tmp_path / "dec-wrong", key="wrong-passphrase"
        )
