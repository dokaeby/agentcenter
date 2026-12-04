# mypy: disable-error-code="attr-defined"
"""SkillActionsStoreMixin — SkillRadar 스킬 액션 큐 저장소.

skill_actions 테이블은 connector credential이 폴링하는 경량 명령 큐다 —
operations commands(UNIQUE(connector_id,operation_target_id)·fencing·
write_grant)와 달리 대상당 복수 행을 순서대로 처리할 수 있다.

상태 머신: queued →(claim CAS)→ running →(finish CAS)→ succeeded|failed.
취소(cancelled)는 큐에서 아직 claim되지 않은 행에만 허용한다.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from .util import _iso, _now

_ACTIVE_STATUSES = ("queued", "running")


class SkillActionsStoreMixin:
    # ---- skill_actions ----

    def create_skill_action(
        self,
        organization_id: str,
        *,
        connector_id: str,
        machine_id: str,
        repo_full_name: str,
        action: str,
        skills_dir: str = "",
        created_by: str = "",
    ) -> dict[str, Any]:
        """액션 큐잉 — status='queued'. (connector,repo,action) 활성 중복은
        호출부(라우터)가 선조회로 막는다."""
        aid = uuid.uuid4().hex
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO skill_actions("
                "id,organization_id,connector_id,machine_id,repo_full_name,"
                "action,skills_dir,status,result_json,error,created_by,"
                "created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,'queued','{}','',?,?,?)",
                (
                    aid,
                    organization_id,
                    connector_id,
                    machine_id,
                    repo_full_name,
                    action,
                    skills_dir,
                    created_by,
                    now,
                    now,
                ),
            )
        row = self._conn.execute("SELECT * FROM skill_actions WHERE id=?", (aid,)).fetchone()
        assert row is not None
        return dict(row)

    def get_skill_action(self, action_id: str) -> dict[str, Any] | None:
        r = self._conn.execute("SELECT * FROM skill_actions WHERE id=?", (action_id,)).fetchone()
        return dict(r) if r else None

    def list_skill_actions(
        self,
        organization_id: str,
        *,
        repo_full_name: str = "",
        machine_id: str = "",
        status: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """조직 액션 목록 — created_at DESC(최신 우선)."""
        from .util import _clamp_limit

        n = _clamp_limit(limit, default=50, maximum=500)
        sql = "SELECT * FROM skill_actions WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if repo_full_name:
            sql += " AND repo_full_name=?"
            params.append(repo_full_name)
        if machine_id:
            sql += " AND machine_id=?"
            params.append(machine_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(n)
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def list_pending_skill_actions(self, connector_id: str) -> list[dict[str, Any]]:
        """커넥터 폴링 대상 — queued만, 발행 순(ASC)."""
        rows = self._conn.execute(
            "SELECT * FROM skill_actions WHERE connector_id=? AND status='queued'"
            " ORDER BY created_at ASC, id ASC",
            (connector_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def requeue_stale_skill_actions(self, connector_id: str, *, older_than_seconds: float) -> int:
        """running 상태로 claimed_at이 임계보다 오래된 행을 queued로
        되돌린다 — 실행 머신 크래시/네트워크 단절로 result 보고를 못 한
        액션이 영구 running에 갇혀 중복 큐잉을 막는 것을 방지한다.
        반환값은 되돌린 행 수."""
        from datetime import timedelta

        cutoff = _iso(_now() - timedelta(seconds=older_than_seconds))
        with self.tx(immediate=True) as c:
            cur = c.execute(
                "UPDATE skill_actions SET status='queued', claimed_at=NULL,"
                " updated_at=? WHERE connector_id=? AND status='running'"
                " AND claimed_at IS NOT NULL AND claimed_at < ?",
                (_iso(_now()), connector_id, cutoff),
            )
            return int(getattr(cur, "rowcount", 0) or 0)

    def find_active_skill_action(
        self, connector_id: str, repo_full_name: str, action: str
    ) -> dict[str, Any] | None:
        """같은 (connector,repo,action)의 queued/running 행 — 중복 큐잉 방지."""
        marks = ",".join("?" for _ in _ACTIVE_STATUSES)
        r = self._conn.execute(
            f"SELECT * FROM skill_actions WHERE connector_id=? AND repo_full_name=?"  # noqa: S608 — IN 절은 '?' 플레이스홀더 나열만 보간
            f" AND action=? AND status IN ({marks})"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (connector_id, repo_full_name, action, *_ACTIVE_STATUSES),
        ).fetchone()
        return dict(r) if r else None

    def claim_skill_action(
        self, action_id: str, *, organization_id: str, connector_id: str
    ) -> dict[str, Any] | None:
        """queued → running 원자 CAS. 소유자(connector)·조직 불일치나
        이미 running/종료된 행은 None."""
        now = _iso(_now())
        with self.tx(immediate=True) as c:
            cur = c.execute(
                "UPDATE skill_actions SET status='running', claimed_at=?,"
                " updated_at=? WHERE id=? AND organization_id=?"
                " AND connector_id=? AND status='queued'",
                (now, now, action_id, organization_id, connector_id),
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                return None
        return self.get_skill_action(action_id)

    def finish_skill_action(
        self,
        action_id: str,
        *,
        organization_id: str,
        connector_id: str,
        status: str,
        result: dict[str, Any] | None = None,
        error: str = "",
    ) -> dict[str, Any] | None:
        """running → succeeded|failed 원자 CAS. result는 JSON으로 직렬화해
        result_json에 저장한다. 이미 종료된 행의 재보고는 None."""
        if status not in ("succeeded", "failed"):
            raise ValueError(f"invalid finish status: {status}")
        now = _iso(_now())
        result_json = json.dumps(result or {}, ensure_ascii=False)
        with self.tx(immediate=True) as c:
            cur = c.execute(
                "UPDATE skill_actions SET status=?, result_json=?, error=?,"
                " finished_at=?, updated_at=? WHERE id=? AND organization_id=?"
                " AND connector_id=? AND status='running'",
                (
                    status,
                    result_json,
                    error[:2000],
                    now,
                    now,
                    action_id,
                    organization_id,
                    connector_id,
                ),
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                return None
        return self.get_skill_action(action_id)

    def cancel_skill_action(self, action_id: str, *, organization_id: str) -> dict[str, Any] | None:
        """queued 행만 취소 — running 이후는 실행 중이라 거부(None)."""
        now = _iso(_now())
        with self.tx(immediate=True) as c:
            cur = c.execute(
                "UPDATE skill_actions SET status='cancelled', finished_at=?,"
                " updated_at=? WHERE id=? AND organization_id=? AND status='queued'",
                (now, now, action_id, organization_id),
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                return None
        return self.get_skill_action(action_id)

    # ---- connectors (스킬 액션 대상 조회용 조직 전체 목록) ----

    def list_active_connectors(self, organization_id: str) -> list[dict[str, Any]]:
        """조직의 유효(revoked_at IS NULL) 커넥터 — machine_id DESC 최신순.

        같은 머신에 재등록 이력이 있으면 최신 행만 남긴다(호출부는
        machine_id 기준으로 묶는다)."""
        rows = self._conn.execute(
            "SELECT * FROM connectors WHERE organization_id=? AND revoked_at IS NULL"
            " ORDER BY created_at DESC, id DESC",
            (organization_id,),
        ).fetchall()
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            mid = str(d.get("machine_id") or "")
            if mid and mid in seen:
                continue
            seen.add(mid)
            out.append(d)
        return out
