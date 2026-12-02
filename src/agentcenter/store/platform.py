# mypy: disable-error-code="attr-defined"
"""PlatformStoreMixin — 감사·큐·outbox·멱등성 foundation 헬퍼.

07_DB_설계서 §7(audit_logs)·§8(jobs/outbox/idempotency_records) 테이블의
저수준 접근만 제공한다. 도메인별 호출부는 기능 구현 단계에서 추가한다.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta
from typing import Any

from .util import _iso, _now


def _new_id() -> str:
    return uuid.uuid4().hex


class PlatformStoreMixin:
    # ---- audit_logs (append-only) ----

    def audit(
        self,
        organization_id: str,
        actor_type: str,
        actor_id: str,
        action: str,
        details: dict[str, Any] | None = None,
        *,
        decision: str = "",
        reason: str = "",
        operation_id: str | None = None,
        request_id: str = "",
    ) -> str:
        """감사 행 추가 — append-only. 비밀 원문은 호출부가 마스킹해 넘긴다.

        반환: 생성된 audit row id."""
        aid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO audit_logs(id,organization_id,actor_type,actor_id,"
                "operation_id,action,decision,reason,request_id,redacted_details,"
                "recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    aid,
                    organization_id or "",
                    actor_type or "",
                    actor_id or "",
                    operation_id,
                    action,
                    decision,
                    reason,
                    request_id,
                    json.dumps(details or {}, ensure_ascii=False),
                    _iso(_now()),
                ),
            )
        return aid

    def list_audit_logs(
        self,
        organization_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> list[dict[str, Any]]:
        """조직 감사 로그 조회 — recorded_at,id 내림차순 keyset 페이지."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=50, maximum=200)
        sql = "SELECT * FROM audit_logs WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if cursor:
            # cursor = "<recorded_at>|<id>" — keyset (recorded_at,id) DESC
            try:
                ts, rid = cursor.rsplit("|", 1)
                sql += " AND (recorded_at < ? OR (recorded_at = ? AND id < ?))"
                params += [ts, ts, rid]
            except ValueError:
                pass
        sql += " ORDER BY recorded_at DESC, id DESC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    # ---- jobs (lease 큐 — SKIP LOCKED는 PG 전용, SQLite는 직렬화에 의존) ----

    def create_job(
        self,
        kind: str,
        organization_id: str = "",
        resource_id: str = "",
        available_at: str | None = None,
    ) -> dict[str, Any]:
        jid = _new_id()
        now = _iso(_now())
        avail = available_at or now
        with self.tx() as c:
            c.execute(
                "INSERT INTO jobs(id,organization_id,kind,resource_id,state,attempts,"
                "available_at,fencing_token,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (jid, organization_id, kind, resource_id, "queued", 0, avail, 0, now, now),
            )
        row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        assert row is not None
        return dict(row)

    # ---- outbox ----

    def enqueue_outbox(
        self,
        aggregate_id: str,
        event_type: str,
        organization_id: str = "",
        payload_ref: str = "",
    ) -> str:
        """원장 변경과 같은 tx에서 호출 — dispatcher가 재전달한다."""
        oid = _new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO outbox(id,organization_id,aggregate_id,event_type,"
                "payload_ref,attempts,created_at) VALUES(?,?,?,?,?,?,?)",
                (oid, organization_id, aggregate_id, event_type, payload_ref, 0, _iso(_now())),
            )
        return oid

    # ---- idempotency_records ----

    @staticmethod
    def hash_request_body(body: str) -> str:
        """멱등성 body hash — 정규화된 요청 본문의 SHA-256."""
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def idempotency_lookup(
        self, principal_id: str, route: str, key_hash: str
    ) -> dict[str, Any] | None:
        """유효(미만료) 멱등 레코드 조회."""
        r = self._conn.execute(
            "SELECT * FROM idempotency_records"
            " WHERE principal_id=? AND route=? AND key_hash=? AND expires_at>?",
            (principal_id, route, key_hash, _iso(_now())),
        ).fetchone()
        return dict(r) if r else None

    def idempotency_store(
        self,
        principal_id: str,
        route: str,
        key_hash: str,
        body_hash: str,
        *,
        resource_id: str = "",
        response_status: int | None = None,
        redacted_response: str = "",
        ttl_hours: int = 24,
    ) -> str:
        """멱등 레코드 저장 — credential·일회 등록 응답 원문은 넣지 않는다
        (07 §8: 응답 원문 대신 검증 참조/요약만 redacted_response에 둔다)."""
        iid = _new_id()
        now = _now()
        exp = now + timedelta(hours=ttl_hours)
        try:
            with self.tx() as c:
                c.execute(
                    "INSERT INTO idempotency_records(id,principal_id,route,key_hash,"
                    "body_hash,resource_id,response_status,redacted_response,"
                    "expires_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        iid,
                        principal_id,
                        route,
                        key_hash,
                        body_hash,
                        resource_id,
                        response_status,
                        redacted_response,
                        _iso(exp),
                        _iso(now),
                    ),
                )
        except self._integrity_errors:
            # UNIQUE(principal,route,key_hash) 충돌 — 호출부가 lookup으로
            # 기존 레코드를 확인하고 body_hash를 비교해 409/재생을 결정한다.
            pass
        return iid

    def purge_expired_idempotency(self) -> int:
        """만료 멱등 레코드 정리 — 주기적 정리 잡에서 호출."""
        with self.tx() as c:
            cur = c.execute("DELETE FROM idempotency_records WHERE expires_at<?", (_iso(_now()),))
        return int(getattr(cur, "rowcount", 0) or 0)
