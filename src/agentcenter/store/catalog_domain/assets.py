# mypy: disable-error-code="attr-defined"
"""CatalogAssetsStoreMixin — assets·asset_versions 도메인 (07_DB §4).

catalog_domain 패키지 분할의 일부 — CatalogDomainStoreMixin의 assets 섹션.
asset_versions는 INSERT 전용 불변 행(UPDATE 메서드 없음)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..util import _dt, _iso, _now
from ._common import _LIKE_SQL, _json_list, _json_obj, _like_escape, _new_id


class CatalogAssetsStoreMixin:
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
        from ..util import _clamp_limit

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
        from ..util import _clamp_limit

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
        vid = _new_id()
        with self.tx(immediate=True) as c:
            # 같은 자산의 버전 생성을 직렬화한다. PG는 이 UPDATE의 행 잠금,
            # SQLite는 쓰기 잠금으로 SELECT~INSERT 사이의 경쟁을 막는다.
            c.execute("UPDATE assets SET updated_at=updated_at WHERE id=?", (asset_id,))
            previous = c.execute(
                "SELECT created_at FROM asset_versions WHERE asset_id=?"
                " ORDER BY created_at DESC, id DESC LIMIT 1",
                (asset_id,),
            ).fetchone()
            now_dt = _now()
            if previous is not None:
                previous_dt = _dt(previous["created_at"])
                if previous_dt is not None and now_dt <= previous_dt:
                    now_dt = previous_dt + timedelta(microseconds=1)
            # 시계 해상도 동률/역행에도 새 버전이 항상 뒤에 온다.
            # 기존 행·created_at,id 커서 규약은 유지한다.
            now = _iso(now_dt)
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

    def set_asset_version_embedding(self, version_id: str, embedding: str) -> None:
        """파생 임베딩 캐시 갱신 — manifest·content_hash 등 원본 컬럼은
        건드리지 않는다(불변 계약 유지). embedding은 {"model","vector"}
        JSON 문자열 — similarity.embedding_model_of가 모델 불일치를 감지한다."""
        with self.tx() as c:
            c.execute(
                "UPDATE asset_versions SET embedding=? WHERE id=?",
                (embedding, version_id),
            )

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
        from ..util import _clamp_limit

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
