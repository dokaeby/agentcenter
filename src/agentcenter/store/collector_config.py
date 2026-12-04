# mypy: disable-error-code="attr-defined"
"""CollectorConfigStoreMixin — 조직 단위 로컬 수집기 설정 문서 저장소.

collector_configs 테이블은 spec 009의 org 단위 config 문서를 담는다 —
GET /connectors/self/config로 수집기가 주기 조회하고, 운영자 PUT이
version을 단조 증가시키며 갱신한다. 문서 스키마 검증·기본값 채우기는
services/collector_config.py 책임이고, 이 믹스인은 행 저장만 담당한다.
"""

from __future__ import annotations

from typing import Any

from .util import _iso, _now


class CollectorConfigStoreMixin:
    # ---- collector_configs ----

    def get_collector_config(self, organization_id: str) -> dict[str, Any] | None:
        """조직의 수집기 config 행 — 없으면 None(호출부가 기본 config 생성)."""
        r = self._conn.execute(
            "SELECT * FROM collector_configs WHERE organization_id=?",
            (organization_id,),
        ).fetchone()
        return dict(r) if r else None

    def upsert_collector_config(
        self,
        organization_id: str,
        config_json: str,
        *,
        version: int,
        updated_by: str | None = None,
    ) -> dict[str, Any]:
        """config 문서 upsert — (organization_id) PK 충돌 시 덮어쓴다.

        version은 호출부(서비스)가 발급하는 단조 증가 값이다 — 이 메서드는
        저장만 하고 증가 규칙은 강제하지 않는다. config_json은 이미
        직렬화된 JSON 문자열을 받는다(서비스 계층이 스키마 검증·정규화 후
        전달). 반환은 갱신된 행 dict."""
        now = _iso(_now())
        with self.tx(immediate=True) as c:
            c.execute(
                "INSERT INTO collector_configs("
                "organization_id,config_json,version,updated_by,updated_at)"
                " VALUES(?,?,?,?,?)"
                " ON CONFLICT(organization_id) DO UPDATE SET"
                " config_json=excluded.config_json,"
                " version=excluded.version,"
                " updated_by=excluded.updated_by,"
                " updated_at=excluded.updated_at",
                (organization_id, config_json, version, updated_by, now),
            )
        row = self._conn.execute(
            "SELECT * FROM collector_configs WHERE organization_id=?",
            (organization_id,),
        ).fetchone()
        assert row is not None
        return dict(row)
