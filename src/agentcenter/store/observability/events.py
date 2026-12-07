# mypy: disable-error-code="attr-defined"
"""EventsMixin — events 저장소 (spec 005, 07_DB §7).

observability 패키지 분할의 일부 — 이벤트 적재·커서 기반 목록·보존 purge."""
from __future__ import annotations

from typing import Any

from ..util import _clamp_limit, _iso, _now
from ._common import _new_id


class EventsMixin:
    # ---- events ----

    def insert_event(
        self,
        *,
        organization_id: str,
        connector_id: str,
        event_id: str,
        session_id: str = "",
        run_id: str = "",
        resolved_session_id: str = "",
        resolved_run_id: str = "",
        type: str = "",  # noqa: A002 — 계약 필드명
        occurred_at: str,
        received_at: str,
        source_epoch: str = "",
        source_sequence: int | None = None,
        payload: str = "{}",
        payload_hash: str = "",
        receive_cursor: int = 0,
    ) -> dict[str, Any]:
        eid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO events(id,organization_id,connector_id,event_id,"
                "session_id,run_id,resolved_session_id,resolved_run_id,type,"
                "occurred_at,received_at,source_epoch,source_sequence,payload,"
                "payload_hash,receive_cursor,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    eid,
                    organization_id,
                    connector_id,
                    event_id,
                    session_id,
                    run_id,
                    resolved_session_id,
                    resolved_run_id,
                    type,
                    occurred_at,
                    received_at,
                    source_epoch,
                    source_sequence,
                    payload,
                    payload_hash,
                    receive_cursor,
                    now,
                ),
            )
        row = self._conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_event_by_connector_event(
        self, connector_id: str, event_id: str
    ) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM events WHERE connector_id=? AND event_id=?",
            (connector_id, event_id),
        ).fetchone()
        return dict(r) if r else None

    def get_event_by_cursor(self, receive_cursor: int) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM events WHERE receive_cursor=?", (receive_cursor,)
        ).fetchone()
        return dict(r) if r else None

    @staticmethod
    def _event_filters(
        sql: str,
        params: list[Any],
        *,
        run_id: str = "",
        machine_id: str = "",
        type: str = "",  # noqa: A002
        session_id: str = "",
        resolved_run_id: str = "",
    ) -> str:
        if run_id:
            sql += " AND e.run_id=?"
            params.append(run_id)
        if session_id:
            sql += " AND e.session_id=?"
            params.append(session_id)
        if resolved_run_id:
            sql += " AND e.resolved_run_id=?"
            params.append(resolved_run_id)
        if type:
            sql += " AND e.type=?"
            params.append(type)
        if machine_id:
            sql += " AND c.machine_id=?"
            params.append(machine_id)
        return sql

    def list_events(
        self,
        organization_id: str,
        *,
        run_id: str = "",
        machine_id: str = "",
        type: str = "",
        session_id: str = "",
        resolved_run_id: str = "",
        before_cursor: int | None = None,
        after_cursor: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """이벤트 목록 — 기본 receive_cursor DESC(최신 먼저) keyset.

        before_cursor: 이 커서 미만만(다음 페이지). after_cursor: 이 커서
        초과만(SSE 재개·증분 폴링, ASC). machine_id 필터는 connectors 조인."""
        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = (
            "SELECT e.* FROM events e"
            # LEFT JOIN — connector 행이 없는 이벤트(테스트·정리 후)도 목록에
            # 남긴다. machine_id 필터가 있을 때만 c.machine_id 조건이 걸린다.
            " LEFT JOIN connectors c ON c.id = e.connector_id"
            " WHERE e.organization_id=?"
        )
        params: list[Any] = [organization_id]
        sql = self._event_filters(
            sql,
            params,
            run_id=run_id,
            machine_id=machine_id,
            type=type,
            session_id=session_id,
            resolved_run_id=resolved_run_id,
        )
        if after_cursor is not None:
            sql += " AND e.receive_cursor > ?"
            params.append(after_cursor)
            sql += " ORDER BY e.receive_cursor ASC LIMIT ?"
        else:
            if before_cursor is not None:
                sql += " AND e.receive_cursor < ?"
                params.append(before_cursor)
            sql += " ORDER BY e.receive_cursor DESC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    def event_stats(
        self,
        organization_id: str,
        *,
        run_id: str = "",
        machine_id: str = "",
        type: str = "",  # noqa: A002
        session_id: str = "",
        resolved_run_id: str = "",
    ) -> dict[str, Any]:
        """events 집계 메타 — 필터 조건 전체의 총 건수와 마지막 수신 시각.

        커서·limit과 무관 — 목록 API의 meta.total/last_received_at 용도."""
        sql = (
            "SELECT COUNT(*) AS total, MAX(e.received_at) AS last_received_at"
            " FROM events e"
            " LEFT JOIN connectors c ON c.id = e.connector_id"
            " WHERE e.organization_id=?"
        )
        params: list[Any] = [organization_id]
        sql = self._event_filters(
            sql,
            params,
            run_id=run_id,
            machine_id=machine_id,
            type=type,
            session_id=session_id,
            resolved_run_id=resolved_run_id,
        )
        row = self._conn.execute(sql, params).fetchone()
        r = dict(row) if row else {}
        return {
            "total": int(r.get("total") or 0),
            "last_received_at": r.get("last_received_at"),
        }

    def min_receive_cursor(self, organization_id: str) -> int | None:
        """조직의 보존 이벤트 최소 receive_cursor — SSE 410 판정 기준."""
        r = self._conn.execute(
            "SELECT MIN(receive_cursor) AS c FROM events WHERE organization_id=?",
            (organization_id,),
        ).fetchone()
        if r is None:
            return None
        v = r["c"] if isinstance(r, dict) else r[0]
        return int(v) if v is not None else None

    def max_receive_cursor(self, organization_id: str) -> int | None:
        r = self._conn.execute(
            "SELECT MAX(receive_cursor) AS c FROM events WHERE organization_id=?",
            (organization_id,),
        ).fetchone()
        if r is None:
            return None
        v = r["c"] if isinstance(r, dict) else r[0]
        return int(v) if v is not None else None

    def list_run_events(
        self,
        organization_id: str,
        run_id: str,
        *,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Run 상세 이력 — 최신 limit건을 receive_cursor ASC로 반환.

        오래된 순 ASC로 자르면 이벤트가 limit을 넘는 Run에서 최신 이력이
        잘린다 — DESC로 최신 N건을 가져와 ASC로 되돌려 시간순을 유지한다."""
        n = _clamp_limit(limit, default=200, maximum=1000)
        rows = self._conn.execute(
            "SELECT * FROM events WHERE organization_id=? AND resolved_run_id=?"
            " ORDER BY receive_cursor DESC LIMIT ?",
            (organization_id, run_id, n),
        ).fetchall()
        out = [dict(r) for r in rows]
        out.reverse()
        return out

    def purge_events_older_than(self, cutoff_iso: str) -> int:
        """received_at이 cutoff보다 오래된 events 행 삭제 — 보존 기간 purge.

        receive_cursor는 삭제 후에도 재사용되지 않는 서버 전역 단조
        카운터이므로 SSE Last-Event-ID 의미는 유지된다 — 삭제 구간의
        커서는 min_receive_cursor 전진으로 410 cursor_expired가 되어
        클라이언트가 GET /events 스냅샷으로 재동기화하는 정상 retention
        경로를 탄다. usage_records·runs·agent_sessions는 건드리지
        않는다(Run 이력·사용량 집계는 이벤트 원문보다 오래 보존)."""
        with self.tx() as c:
            cur = c.execute(
                "DELETE FROM events WHERE received_at<?", (cutoff_iso,)
            )
        return int(getattr(cur, "rowcount", 0) or 0)
