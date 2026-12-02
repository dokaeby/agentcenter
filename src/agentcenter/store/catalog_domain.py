# mypy: disable-error-code="attr-defined"
"""CatalogDomainStoreMixin — 자산 카탈로그·구성·분석·변경 원장 (07_DB §4~§6).

store/catalog.py가 artifact_refs+capability_records를 담당하므로 도메인
테이블은 이 모듈에 둔다(파일명 충돌 회피 — plan.md의 repos/ 대신 기존
mixin 관례를 따른다).

불변 규칙(07 §4, spec FR-002/FR-018):
- asset_versions는 INSERT 전용 — 원본·manifest 변경 시 새 행을 만들고
  기존 행은 절대 UPDATE하지 않는다. UNIQUE(asset_id,source_ref,content_hash)
  충돌은 호출부가 새 버전 분기를 판단한다(IntegrityError 전파).
- inventory_snapshots·readme_analyses·scan_reports는 결과 행 — 생성 후
  상태 컬럼만 갱신한다(분석/스캔 상태 전이). asset_version·content_hash·
  rule_version은 불변 입력으로 유지한다.
- change_operations는 version CAS(optimistic concurrency)로 상태 전이.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from .util import _iso, _now


def _new_id() -> str:
    return uuid.uuid4().hex


def _json_list(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value if value is not None else [], ensure_ascii=False)


def _json_obj(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def _like_escape(value: str) -> str:
    """LIKE 패턴용 와일드카드 이스케이프 — ESCAPE '\\' 절과 짝을 이룬다.

    사용자 query의 %/_가 와일드카드로 해석되지 않게 백슬래시를 먼저
    이스케이프한다(SQLite/PostgreSQL 공통 문법)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_LIKE_SQL = " LIKE ? ESCAPE '\\'"


class CatalogDomainStoreMixin:
    # ---- sources ----

    def create_source(
        self,
        *,
        organization_id: str = "",
        source_url: str,
        allowed: bool = False,
        source_type: str = "",
        policy_version: str = "",
    ) -> dict[str, Any]:
        """승인 출처 등록 — organization_id=''는 공개 카탈로그."""
        now = _iso(_now())
        sid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO sources(id,organization_id,source_url,allowed,"
                "source_type,policy_version,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    sid,
                    organization_id,
                    source_url,
                    1 if allowed else 0,
                    source_type,
                    policy_version,
                    now,
                    now,
                ),
            )
        row = self._conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_source(self, source_id: str) -> dict[str, Any] | None:
        r = self._conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        return dict(r) if r else None

    def list_sources(
        self,
        organization_id: str,
        *,
        include_public: bool = True,
        allowed_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """조직 출처 + (include_public이면) 공개 카탈로그 출처."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=200, maximum=1000)
        sql = "SELECT * FROM sources WHERE 1=1"
        params: list[Any] = []
        if include_public and organization_id:
            sql += " AND (organization_id=? OR organization_id='')"
            params.append(organization_id)
        elif organization_id:
            sql += " AND organization_id=?"
            params.append(organization_id)
        else:
            sql += " AND organization_id=''"
        if allowed_only:
            sql += " AND allowed=1"
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(n)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def find_source_by_url(self, organization_id: str, source_url: str) -> dict[str, Any] | None:
        """org 또는 공개 카탈로그의 출처를 URL로 조회 — org 소유 행을 우선."""
        rows = self._conn.execute(
            "SELECT * FROM sources WHERE source_url=?"
            " AND (organization_id=? OR organization_id='')",
            (source_url, organization_id),
        ).fetchall()
        if not rows:
            return None
        org_rows = [r for r in rows if str(r["organization_id"] or "") == organization_id]
        pick = org_rows[0] if org_rows else rows[0]
        return dict(pick)

    # ---- assets ----

    def create_asset(
        self,
        *,
        organization_id: str,
        source_id: str = "",
        asset_type: str = "",
        upstream_id: str = "",
        name: str,
        provider: str = "",
        license: str = "",
    ) -> dict[str, Any]:
        """자산 등록 — name에 UNIQUE를 두지 않는다(07 §4)."""
        now = _iso(_now())
        aid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO assets(id,organization_id,source_id,asset_type,"
                "upstream_id,name,provider,license,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    aid,
                    organization_id,
                    source_id,
                    asset_type,
                    upstream_id,
                    name,
                    provider,
                    license,
                    now,
                    now,
                ),
            )
        row = self._conn.execute("SELECT * FROM assets WHERE id=?", (aid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        r = self._conn.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
        return dict(r) if r else None

    def list_assets(
        self,
        organization_id: str,
        *,
        query: str = "",
        asset_type: str = "",
        provider: str = "",
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """자산 목록 — created_at,id ASC keyset 페이지(list_projects와 동일 규약).

        query는 name/upstream_id 부분 일치(대소문자 무시) — query의
        %/_는 이스케이프해 리터럴로만 매칭한다."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = "SELECT * FROM assets WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if asset_type:
            sql += " AND asset_type=?"
            params.append(asset_type)
        if provider:
            sql += " AND provider=?"
            params.append(provider)
        if query:
            like = f"%{_like_escape(query)}%"
            sql += f" AND (name{_LIKE_SQL} OR upstream_id{_LIKE_SQL})"
            params += [like, like]
        if cursor is not None:
            ts, aid = cursor
            sql += " AND (created_at > ? OR (created_at = ? AND id > ?))"
            params += [ts, ts, aid]
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    def find_asset(
        self,
        organization_id: str,
        *,
        source_id: str,
        name: str,
        provider: str = "",
    ) -> dict[str, Any] | None:
        """import dedup — (org, source_id, name[, provider]) 정확 일치 자산 1건.

        이름만으로는 UNIQUE가 아니므로(07 §4) 출처까지 묶어 조회한다.
        source_id가 비어 있는 공개 소스 import는 provider(보통 다운로드
        호스트)까지 묶어 서로 다른 호스트의 동명 자산이 합쳐지지 않게 한다.
        공개 카탈로그(org='') 자산은 조직 import가 채택하지 않는다 —
        조직 자산으로 별도 생성해 테넌트 소유권을 유지한다."""
        sql = "SELECT * FROM assets WHERE organization_id=? AND source_id=? AND name=?"
        params: list[Any] = [organization_id, source_id, name]
        if provider:
            sql += " AND provider=?"
            params.append(provider)
        r = self._conn.execute(sql, params).fetchone()
        return dict(r) if r else None

    def search_assets(
        self,
        organization_id: str,
        *,
        query: str = "",
        asset_type: str = "",
        provider: str = "",
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """GET /assets용 목록 — 조직 자산 + 공개 카탈로그(org='') 자산.

        list_assets와 정렬·커서 규약은 동일(created_at,id ASC keyset)하되
        공개 카탈로그 행을 포함한다. n+1 피크는 호출부(라우터) 책임.
        query는 name/upstream_id와 완료된 readme_analyses.summary를 함께
        매칭한다(한국어 README 요약 검색) — %/_는 리터럴로 이스케이프."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = "SELECT * FROM assets WHERE (organization_id=? OR organization_id='')"
        params: list[Any] = [organization_id]
        if asset_type:
            sql += " AND asset_type=?"
            params.append(asset_type)
        if provider:
            sql += " AND provider=?"
            params.append(provider)
        if query:
            like = f"%{_like_escape(query)}%"
            sql += (
                f" AND (name{_LIKE_SQL} OR upstream_id{_LIKE_SQL}"  # noqa: S608 — _LIKE_SQL은 고정 절
                " OR EXISTS (SELECT 1 FROM readme_analyses ra"
                " JOIN asset_versions av ON av.id = ra.asset_version_id"
                " WHERE av.asset_id = assets.id"
                " AND ra.status = 'completed'"
                f" AND ra.summary{_LIKE_SQL}))"
            )
            params += [like, like, like]
        if cursor is not None:
            ts, aid = cursor
            sql += " AND (created_at > ? OR (created_at = ? AND id > ?))"
            params += [ts, ts, aid]
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    # ---- asset_versions (불변 INSERT 전용 — UPDATE 메서드 없음) ----

    def create_asset_version(
        self,
        *,
        asset_id: str,
        source_ref: str,
        content_hash: str,
        manifest: Any = None,
        permissions: Any = None,
        dependencies: Any = None,
        artifact_ref_id: str = "",
    ) -> dict[str, Any]:
        """불변 버전 행 생성 — (asset_id,source_ref,content_hash) 충돌 시
        store._integrity_errors 예외가 그대로 전파된다(호출부가 기존 버전
        조회로 분기)."""
        now = _iso(_now())
        vid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO asset_versions(id,asset_id,source_ref,content_hash,"
                "manifest,permissions,dependencies,artifact_ref_id,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    vid,
                    asset_id,
                    source_ref,
                    content_hash,
                    _json_obj(manifest),
                    _json_list(permissions),
                    _json_list(dependencies),
                    artifact_ref_id,
                    now,
                ),
            )
        row = self._conn.execute("SELECT * FROM asset_versions WHERE id=?", (vid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_asset_version(self, version_id: str) -> dict[str, Any] | None:
        r = self._conn.execute("SELECT * FROM asset_versions WHERE id=?", (version_id,)).fetchone()
        return dict(r) if r else None

    def get_asset_version_by_key(
        self, asset_id: str, source_ref: str, content_hash: str
    ) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM asset_versions WHERE asset_id=? AND source_ref=? AND content_hash=?",
            (asset_id, source_ref, content_hash),
        ).fetchone()
        return dict(r) if r else None

    def list_asset_versions(
        self,
        asset_id: str,
        *,
        limit: int = 100,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """자산의 버전 목록 — created_at,id ASC keyset."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=100, maximum=1000)
        sql = "SELECT * FROM asset_versions WHERE asset_id=?"
        params: list[Any] = [asset_id]
        if cursor is not None:
            ts, vid = cursor
            sql += " AND (created_at > ? OR (created_at = ? AND id > ?))"
            params += [ts, ts, vid]
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    def latest_asset_versions(self, asset_ids: list[str]) -> dict[str, dict[str, Any]]:
        """자산 id 목록 → 각 자산의 최신 버전 행 (GET /assets 목록 조인용).

        created_at,id ASC 정렬의 마지막 행이 최신 — 동률은 id 큰 쪽.
        버전이 없는 자산은 키가 없다."""
        ids = [str(a) for a in asset_ids if a]
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        rows = self._conn.execute(
            f"SELECT * FROM asset_versions WHERE asset_id IN ({marks})"  # noqa: S608 — marks는 '?' 플레이스홀더 반복
            " ORDER BY created_at ASC, id ASC",
            ids,
        ).fetchall()
        latest: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            latest[str(d["asset_id"])] = d
        return latest

    # ---- inventory_snapshots / installed_assets ----

    def create_inventory_snapshot(
        self,
        *,
        organization_id: str,
        machine_id: str,
        client_id: str = "",
        project_id: str = "",
        scope: str = "",
        configuration_hash: str = "",
        observed_at: str | None = None,
        entries: Any = None,
    ) -> dict[str, Any]:
        """불변 스냅샷 생성 — received_at은 서버 수신 시각(UTC ISO)."""
        now = _iso(_now())
        sid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO inventory_snapshots(id,organization_id,machine_id,"
                "client_id,project_id,scope,configuration_hash,observed_at,"
                "received_at,entries) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    sid,
                    organization_id,
                    machine_id,
                    client_id,
                    project_id,
                    scope,
                    configuration_hash,
                    observed_at,
                    now,
                    _json_list(entries),
                ),
            )
        row = self._conn.execute("SELECT * FROM inventory_snapshots WHERE id=?", (sid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_inventory_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM inventory_snapshots WHERE id=?", (snapshot_id,)
        ).fetchone()
        return dict(r) if r else None

    def list_inventory_snapshots(
        self,
        organization_id: str,
        *,
        machine_id: str = "",
        client_id: str = "",
        project_id: str = "",
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """스냅샷 목록 — received_at,id DESC keyset(최신 우선)."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = "SELECT * FROM inventory_snapshots WHERE organization_id=?"
        params: list[Any] = [organization_id]
        for col, val in (
            ("machine_id", machine_id),
            ("client_id", client_id),
            ("project_id", project_id),
        ):
            if val:
                sql += f" AND {col}=?"
                params.append(val)
        if cursor is not None:
            ts, sid = cursor
            sql += " AND (received_at < ? OR (received_at = ? AND id < ?))"
            params += [ts, ts, sid]
        sql += " ORDER BY received_at DESC, id DESC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    def create_installed_assets(
        self,
        snapshot_id: str,
        entries: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """스냅샷의 설치 자산 일괄 투영 — snapshot의 organization_id를 상속.

        entries 각 행 키: asset_version_id?, native_id, enabled?,
        auth_binding_ref?, scope?, evidence?. 한 tx로 삽입한다."""
        snap = self.get_inventory_snapshot(snapshot_id)
        if snap is None:
            raise ValueError(f"inventory snapshot not found: {snapshot_id}")
        org_id = str(snap["organization_id"])
        now = _iso(_now())
        created: list[dict[str, Any]] = []
        ids = [_new_id() for _ in entries]
        with self.tx() as c:
            for iid, entry in zip(ids, entries, strict=True):
                c.execute(
                    "INSERT INTO installed_assets(id,organization_id,snapshot_id,"
                    "asset_version_id,native_id,enabled,auth_binding_ref,scope,"
                    "evidence,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        iid,
                        org_id,
                        snapshot_id,
                        str(entry.get("asset_version_id") or ""),
                        str(entry.get("native_id") or ""),
                        1 if entry.get("enabled", True) else 0,
                        str(entry.get("auth_binding_ref") or ""),
                        str(entry.get("scope") or ""),
                        _json_obj(entry.get("evidence")),
                        now,
                    ),
                )
        for iid in ids:
            row = self._conn.execute("SELECT * FROM installed_assets WHERE id=?", (iid,)).fetchone()
            if row is not None:
                created.append(dict(row))
        return created

    def list_installed_assets(
        self,
        organization_id: str,
        *,
        snapshot_id: str = "",
        machine_id: str = "",
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """설치 자산 조회 — snapshot_id 또는 machine_id(스냅샷 조인)로 필터.

        machine_id 필터는 해당 머신의 최신 스냅샷이 아니라 조직 내 모든
        스냅샷의 행을 반환한다 — '현재 설치' 해석은 서비스 계층 책임."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=1000, maximum=10000)
        sql = (
            "SELECT ia.* FROM installed_assets ia"
            " JOIN inventory_snapshots s ON s.id = ia.snapshot_id"
            " WHERE ia.organization_id=?"
        )
        params: list[Any] = [organization_id]
        if snapshot_id:
            sql += " AND ia.snapshot_id=?"
            params.append(snapshot_id)
        if machine_id:
            sql += " AND s.machine_id=?"
            params.append(machine_id)
        sql += " ORDER BY ia.created_at ASC, ia.id ASC LIMIT ?"
        params.append(n)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # ---- inventory 조회 보조 (US2 — GET /inventory·검색 추천 조인용) ----

    def list_inventory_items(
        self,
        organization_id: str,
        *,
        machine_id: str = "",
        project_id: str = "",
        limit: int = 10000,
    ) -> list[dict[str, Any]]:
        """설치 자산 + 소속 스냅샷 메타데이터 조인 목록 (GET /inventory 원천).

        '현재 설치' 해석(머신별 최신 스냅샷 선택)·페이지네이션은 서비스
        계층 책임 — 여기서는 필터된 전체 후보를 received_at DESC,
        ia.id DESC 정렬로 반환한다. 스냅샷 컬럼은 snapshot_* 접두사로
        구분해 installed_assets의 동명 컬럼(scope 등)과 충돌하지 않게 한다."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=10000, maximum=50000)
        sql = (
            "SELECT ia.*, s.machine_id AS snapshot_machine_id,"
            " s.client_id AS snapshot_client_id,"
            " s.project_id AS snapshot_project_id,"
            " s.scope AS snapshot_scope, s.configuration_hash,"
            " s.observed_at, s.received_at"
            " FROM installed_assets ia"
            " JOIN inventory_snapshots s ON s.id = ia.snapshot_id"
            " WHERE ia.organization_id=?"
        )
        params: list[Any] = [organization_id]
        if machine_id:
            sql += " AND s.machine_id=?"
            params.append(machine_id)
        if project_id:
            sql += " AND s.project_id=?"
            params.append(project_id)
        sql += " ORDER BY s.received_at DESC, ia.id DESC LIMIT ?"
        params.append(n)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def find_asset_version_by_hash(
        self,
        organization_id: str,
        content_hash: str,
        *,
        name: str = "",
    ) -> dict[str, Any] | None:
        """스냅샷 entry의 content_hash → 등록 asset_version (T027 매핑).

        조직 자산 + 공개 카탈로그만 대상 — 다른 조직 버전으로의 연결은
        테넌트 경계를 넘으므로 허용하지 않는다. 같은 hash가 여러 자산에
        있으면 entry name과 일치하는 자산을 우선하고, 그래도 복수면
        최신 버전을 고른다(모호성은 evidence에 원본 값을 보존해 추적)."""
        if not content_hash:
            return None
        sql = (
            "SELECT av.* FROM asset_versions av"
            " JOIN assets a ON a.id = av.asset_id"
            " WHERE av.content_hash=? AND (a.organization_id=? OR a.organization_id='')"
        )
        params: list[Any] = [content_hash, organization_id]
        if name:
            sql += (
                " ORDER BY CASE WHEN lower(a.name)=lower(?) THEN 0 ELSE 1 END,"
                " av.created_at DESC, av.id DESC LIMIT 1"
            )
            params.append(name)
        else:
            sql += " ORDER BY av.created_at DESC, av.id DESC LIMIT 1"
        r = self._conn.execute(sql, params).fetchone()
        return dict(r) if r else None

    def installed_asset_version_ids(
        self,
        organization_id: str,
        asset_version_ids: list[str],
    ) -> set[str]:
        """조직의 installed_assets에 존재하는 asset_version_id 집합.

        GET /assets 추천의 'already_installed' 근거용 배치 조회 —
        IN 절 플레이스홀더만 사용(값은 전부 바인딩)."""
        ids = [str(v) for v in asset_version_ids if v]
        if not ids:
            return set()
        marks = ",".join("?" for _ in ids)
        rows = self._conn.execute(
            "SELECT DISTINCT asset_version_id FROM installed_assets"  # noqa: S608 — marks는 '?' 플레이스홀더 반복
            f" WHERE organization_id=? AND asset_version_id IN ({marks})",
            [organization_id, *ids],
        ).fetchall()
        return {str(r["asset_version_id"]) for r in rows}

    # ---- readme_analyses ----

    def create_readme_analysis(
        self,
        *,
        organization_id: str,
        asset_version_id: str,
        language: str = "",
        source_hash: str = "",
        source_link: str = "",
        covered_ranges: Any = None,
        summary: str = "",
        translation: str = "",
        model_version: str = "",
        job_id: str = "",
        status: str = "queued",
    ) -> dict[str, Any]:
        now = _iso(_now())
        aid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO readme_analyses(id,organization_id,asset_version_id,"
                "language,source_hash,source_link,covered_ranges,summary,"
                "translation,model_version,job_id,status,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    aid,
                    organization_id,
                    asset_version_id,
                    language,
                    source_hash,
                    source_link,
                    _json_list(covered_ranges),
                    summary,
                    translation,
                    model_version,
                    job_id,
                    status,
                    now,
                ),
            )
        row = self._conn.execute("SELECT * FROM readme_analyses WHERE id=?", (aid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_readme_analysis(self, analysis_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM readme_analyses WHERE id=?", (analysis_id,)
        ).fetchone()
        return dict(r) if r else None

    def list_readme_analyses(
        self,
        organization_id: str,
        *,
        asset_version_id: str = "",
        status: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=100, maximum=1000)
        sql = "SELECT * FROM readme_analyses WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if asset_version_id:
            sql += " AND asset_version_id=?"
            params.append(asset_version_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(n)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def update_readme_analysis(
        self,
        analysis_id: str,
        *,
        status: str | None = None,
        covered_ranges: Any = None,
        summary: str | None = None,
        translation: str | None = None,
        model_version: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any] | None:
        """분석 상태/결과 갱신 — asset_version_id·source_hash 등 입력 결합
        필드는 갱신 대상이 아니다(불변 입력 보존)."""
        sets: list[str] = []
        params: list[Any] = []
        if status is not None:
            sets.append("status=?")
            params.append(status)
        if covered_ranges is not None:
            sets.append("covered_ranges=?")
            params.append(_json_list(covered_ranges))
        if summary is not None:
            sets.append("summary=?")
            params.append(summary)
        if translation is not None:
            sets.append("translation=?")
            params.append(translation)
        if model_version is not None:
            sets.append("model_version=?")
            params.append(model_version)
        if job_id is not None:
            sets.append("job_id=?")
            params.append(job_id)
        if not sets:
            return self.get_readme_analysis(analysis_id)
        with self.tx() as c:
            c.execute(
                f"UPDATE readme_analyses SET {', '.join(sets)} WHERE id=?",  # noqa: S608 — sets는 고정 컬럼명
                [*params, analysis_id],
            )
        return self.get_readme_analysis(analysis_id)

    # ---- scan_reports ----

    def create_scan_report(
        self,
        *,
        organization_id: str,
        asset_version_id: str,
        content_hash: str = "",
        rule_version: str = "",
        status: str = "queued",
        risk: str = "unknown",
        completeness: str = "unknown",
        findings: Any = None,
        uninspected: Any = None,
        job_id: str = "",
    ) -> dict[str, Any]:
        """스캔 결과 행 — content_hash·rule_version은 검사 대상 결합 키로
        갱신하지 않는다(해시/규칙 변경 시 새 행 = 재검사, UT-014)."""
        now = _iso(_now())
        sid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO scan_reports(id,organization_id,asset_version_id,"
                "content_hash,rule_version,status,risk,completeness,findings,"
                "uninspected,job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sid,
                    organization_id,
                    asset_version_id,
                    content_hash,
                    rule_version,
                    status,
                    risk,
                    completeness,
                    _json_list(findings),
                    _json_list(uninspected),
                    job_id,
                    now,
                ),
            )
        row = self._conn.execute("SELECT * FROM scan_reports WHERE id=?", (sid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_scan_report(self, scan_id: str) -> dict[str, Any] | None:
        r = self._conn.execute("SELECT * FROM scan_reports WHERE id=?", (scan_id,)).fetchone()
        return dict(r) if r else None

    def get_scan_report_by_job(
        self, organization_id: str, job_id: str
    ) -> dict[str, Any] | None:
        """job_id로 스캔 보고서 직접 조회 — job.resource_id가 자산 버전 id인
        구버전 잡과 scan_id인 신버전 잡 모두 커버한다(스캐너 폴백용)."""
        r = self._conn.execute(
            "SELECT * FROM scan_reports WHERE organization_id=? AND job_id=?"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (organization_id, job_id),
        ).fetchone()
        return dict(r) if r else None

    def list_scan_reports(
        self,
        organization_id: str,
        *,
        asset_version_id: str = "",
        status: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=100, maximum=1000)
        sql = "SELECT * FROM scan_reports WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if asset_version_id:
            sql += " AND asset_version_id=?"
            params.append(asset_version_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(n)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def update_scan_report(
        self,
        scan_id: str,
        *,
        status: str | None = None,
        risk: str | None = None,
        completeness: str | None = None,
        findings: Any = None,
        uninspected: Any = None,
    ) -> dict[str, Any] | None:
        """스캔 상태/결과 갱신 — content_hash·rule_version·asset_version_id는
        불변 입력이므로 갱신 대상에서 제외한다."""
        sets: list[str] = []
        params: list[Any] = []
        if status is not None:
            sets.append("status=?")
            params.append(status)
        if risk is not None:
            sets.append("risk=?")
            params.append(risk)
        if completeness is not None:
            sets.append("completeness=?")
            params.append(completeness)
        if findings is not None:
            sets.append("findings=?")
            params.append(_json_list(findings))
        if uninspected is not None:
            sets.append("uninspected=?")
            params.append(_json_list(uninspected))
        if not sets:
            return self.get_scan_report(scan_id)
        with self.tx() as c:
            c.execute(
                f"UPDATE scan_reports SET {', '.join(sets)} WHERE id=?",  # noqa: S608 — sets는 고정 컬럼명
                [*params, scan_id],
            )
        return self.get_scan_report(scan_id)

    # ---- change_operations / operation_targets ----

    def create_change_operation(
        self,
        *,
        organization_id: str,
        action: str,
        asset_version_id: str = "",
        merge_proposal_id: str = "",
        parent_operation_id: str = "",
        plan_hash: str = "",
        created_by: str = "",
    ) -> dict[str, Any]:
        """planned 계획 생성 — status='planned', version=1 고정.
        action enum 검증·plan_hash 계산은 서비스 계층(operations.py) 책임."""
        now = _iso(_now())
        oid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO change_operations(id,organization_id,action,"
                "asset_version_id,merge_proposal_id,parent_operation_id,"
                "plan_hash,status,version,created_by,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    oid,
                    organization_id,
                    action,
                    asset_version_id,
                    merge_proposal_id,
                    parent_operation_id,
                    plan_hash,
                    "planned",
                    1,
                    created_by,
                    now,
                    now,
                ),
            )
        row = self._conn.execute("SELECT * FROM change_operations WHERE id=?", (oid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_change_operation(self, operation_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM change_operations WHERE id=?", (operation_id,)
        ).fetchone()
        return dict(r) if r else None

    def get_change_operation_for_update(
        self, operation_id: str
    ) -> dict[str, Any] | None:
        """tx 내 operation 행 잠금 조회 — 반드시 store.tx() 안에서 호출.

        PG는 SELECT ... FOR UPDATE로 행 락을 잡아 같은 operation의
        check-then-act(rollback prepare/execute의 승인·복원 target
        재사용 판독)를 다중 인스턴스에서 직렬화한다 — 잠금을 기다리는
        후행 트랜잭션은 커밋된 최신 행을 다시 읽는다(read committed의
        문장 단위 스냅샷). UPDATE/DELETE도 같은 행 락에 걸리므로 다른
        쓰기 경로와도 직렬화된다. SQLite는 FOR UPDATE를 지원하지 않으므로
        tx(immediate=True)의 쓰기 잠금이 같은 역할을 한다 — 일반 SELECT로
        충분하다(같은 커넥션·같은 트랜잭션이라 자기 쓰기도 보인다)."""
        sql = "SELECT * FROM change_operations WHERE id=?"
        if getattr(self, "_pg", False):
            sql += " FOR UPDATE"
        r = self._conn.execute(sql, (operation_id,)).fetchone()
        return dict(r) if r else None

    def list_change_operations(
        self,
        organization_id: str,
        *,
        status: str = "",
        action: str = "",
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """변경 계획 목록 — created_at,id DESC keyset(최신 우선)."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = "SELECT * FROM change_operations WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if status:
            sql += " AND status=?"
            params.append(status)
        if action:
            sql += " AND action=?"
            params.append(action)
        if cursor is not None:
            ts, oid = cursor
            sql += " AND (created_at < ? OR (created_at = ? AND id < ?))"
            params += [ts, ts, oid]
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    def update_change_operation_status(
        self,
        operation_id: str,
        *,
        expected_version: int,
        status: str,
    ) -> dict[str, Any] | None:
        """상태 전이 CAS — version이 expected_version과 다르면 None(충돌).

        성공 시 version+1, updated_at 갱신. 허용 상태 enum 검증은 서비스
        계층(operations.py) 책임 — 원장 전이 규칙은 04 §3."""
        now = _iso(_now())
        with self.tx() as c:
            cur = c.execute(
                "UPDATE change_operations SET status=?, version=version+1,"
                " updated_at=? WHERE id=? AND version=?",
                (status, now, operation_id, int(expected_version)),
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                return None
        return self.get_change_operation(operation_id)

    def create_operation_targets(
        self,
        operation_id: str,
        targets: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """대상별 행 일괄 생성 — operation의 organization_id를 상속.

        targets 각 행 키: machine_id, client_id?, project_id?, scope?,
        expected_snapshot_id?, expected_configuration_hash?, status?,
        before_ref?, after_ref?. 한 tx로 삽입한다."""
        op = self.get_change_operation(operation_id)
        if op is None:
            raise ValueError(f"change operation not found: {operation_id}")
        org_id = str(op["organization_id"])
        now = _iso(_now())
        ids = [_new_id() for _ in targets]
        with self.tx() as c:
            for tid, entry in zip(ids, targets, strict=True):
                c.execute(
                    "INSERT INTO operation_targets(id,organization_id,operation_id,"
                    "machine_id,client_id,project_id,scope,expected_snapshot_id,"
                    "expected_configuration_hash,status,before_ref,after_ref,"
                    "result,rollback_source_target_id,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        tid,
                        org_id,
                        operation_id,
                        str(entry.get("machine_id") or ""),
                        str(entry.get("client_id") or ""),
                        str(entry.get("project_id") or ""),
                        str(entry.get("scope") or ""),
                        str(entry.get("expected_snapshot_id") or ""),
                        str(entry.get("expected_configuration_hash") or ""),
                        str(entry.get("status") or "pending"),
                        str(entry.get("before_ref") or ""),
                        str(entry.get("after_ref") or ""),
                        _json_obj(entry.get("result")),
                        # spec 003 fix-diff R1 — 복원 target의 원본 target
                        # 결합. 비어 있지 않으면 부분 UNIQUE가 같은
                        # (operation_id, source)의 중복 생성을 차단한다.
                        str(entry.get("rollback_source_target_id") or ""),
                        now,
                    ),
                )
        created: list[dict[str, Any]] = []
        for tid in ids:
            row = self._conn.execute(
                "SELECT * FROM operation_targets WHERE id=?", (tid,)
            ).fetchone()
            if row is not None:
                created.append(dict(row))
        return created

    def list_operation_targets(
        self,
        organization_id: str,
        *,
        operation_id: str = "",
        machine_id: str = "",
        status: str = "",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=500, maximum=5000)
        sql = "SELECT * FROM operation_targets WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if operation_id:
            sql += " AND operation_id=?"
            params.append(operation_id)
        if machine_id:
            sql += " AND machine_id=?"
            params.append(machine_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(n)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_operation_target(self, target_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM operation_targets WHERE id=?", (target_id,)
        ).fetchone()
        return dict(r) if r else None

    def update_operation_target_status(
        self,
        target_id: str,
        *,
        status: str | None = None,
        before_ref: str | None = None,
        after_ref: str | None = None,
        result: Any = None,
    ) -> dict[str, Any] | None:
        """대상 상태/결과 갱신 — expected_* 해시·scope는 불변 입력 유지."""
        sets: list[str] = []
        params: list[Any] = []
        if status is not None:
            sets.append("status=?")
            params.append(status)
        if before_ref is not None:
            sets.append("before_ref=?")
            params.append(before_ref)
        if after_ref is not None:
            sets.append("after_ref=?")
            params.append(after_ref)
        if result is not None:
            sets.append("result=?")
            params.append(_json_obj(result))
        if not sets:
            return self.get_operation_target(target_id)
        with self.tx() as c:
            c.execute(
                f"UPDATE operation_targets SET {', '.join(sets)} WHERE id=?",  # noqa: S608 — sets는 고정 컬럼명
                [*params, target_id],
            )
        return self.get_operation_target(target_id)

    # ---- jobs 보조 (도메인 핸들러의 결과 ID 기록) ----

    def set_job_resource_id(self, job_id: str, resource_id: str) -> bool:
        """job의 resource_id 갱신 — 도메인 결과 ID 확정 시 호출.

        asset_import처럼 enqueue 시점에 결과 ID가 없는 kind가 완료 후
        asset_version_id 등을 기록하기 위한 최소 갱신 경로. 종료 상태
        전이는 dispatcher의 fencing 계약이 담당하므로 여기서는
        resource_id 컬럼만 바꾼다."""
        now = _iso(_now())
        with self.tx() as c:
            cur = c.execute(
                "UPDATE jobs SET resource_id=?, updated_at=? WHERE id=?",
                (resource_id, now, job_id),
            )
        return int(getattr(cur, "rowcount", 0) or 0) > 0

    # ---- US5 보조 — operations 라우터의 대상 필터·클라이언트 검증 ----

    def get_client_installation(self, client_id: str) -> dict[str, Any] | None:
        """client_installations 단건 조회 — operation target의 client_id
        존재·조직 검증용(identity 도메인 행이지만 읽기 전용 접근)."""
        r = self._conn.execute(
            "SELECT * FROM client_installations WHERE id=?", (client_id,)
        ).fetchone()
        return dict(r) if r else None

    def list_change_operations_by_target(
        self,
        organization_id: str,
        *,
        machine_id: str = "",
        project_id: str = "",
        status: str = "",
        action: str = "",
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """대상(machine_id/project_id) 필터가 있는 변경 계획 목록 —
        06_API §4.1 "조직·대상·상태 필터". operation_targets 조인 대신
        IN 서브쿼리로 dialect 공통하게 구현한다. 정렬·커서는
        list_change_operations와 동일(created_at,id DESC keyset)."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = "SELECT * FROM change_operations WHERE organization_id=?"
        params: list[Any] = [organization_id]
        target_clauses: list[str] = []
        target_params: list[Any] = [organization_id]
        if machine_id:
            target_clauses.append("machine_id=?")
            target_params.append(machine_id)
        if project_id:
            target_clauses.append("project_id=?")
            target_params.append(project_id)
        if target_clauses:
            # target_clauses는 "machine_id=?"/"project_id=?" 고정 문자열만
            # 포함하고 값은 전부 바인딩 파라미터다.
            subquery = (
                " AND id IN (SELECT operation_id FROM operation_targets"  # noqa: S608 — 고정 절+바인딩만
                " WHERE organization_id=? AND " + " AND ".join(target_clauses) + ")"
            )
            sql += subquery
            params.extend(target_params)
        if status:
            sql += " AND status=?"
            params.append(status)
        if action:
            sql += " AND action=?"
            params.append(action)
        if cursor is not None:
            ts, oid = cursor
            sql += " AND (created_at < ? OR (created_at = ? AND id < ?))"
            params += [ts, ts, oid]
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    def list_operation_targets_for_operations(
        self,
        organization_id: str,
        operation_ids: list[str],
    ) -> list[dict[str, Any]]:
        """여러 operation의 targets 일괄 조회 — 목록 페이지의
        expected_snapshot_id·target_count 파생용 N+1 방지."""
        ids = [str(i) for i in operation_ids if i]
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        stmt = (
            "SELECT * FROM operation_targets WHERE organization_id=?"  # noqa: S608 — marks는 '?' 플레이스홀더 반복
            f" AND operation_id IN ({marks})"
            " ORDER BY created_at ASC, id ASC"
        )
        rows = self._conn.execute(stmt, [organization_id, *ids]).fetchall()
        return [dict(r) for r in rows]
