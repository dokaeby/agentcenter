# mypy: disable-error-code="attr-defined"
"""ObservabilityStoreMixin — 관제·이력 도메인 저장소 (spec 005, 07_DB §7).

agents / agent_sessions / runs / events / usage_records / domain_counters
테이블의 저수준 접근. 커넥터 인증·멱등·감사는 foundation 테이블
(connectors/idempotency_records/audit_logs)을 재사용한다.

식별자·시각은 identity.py와 같은 TEXT 관례(UUID hex 문자열, ISO8601 UTC).
"""

from __future__ import annotations

import uuid
from typing import Any

from .util import _clamp_limit, _iso, _now

# runs.status 9종 enum — services/run_projection.py의 RUN_STATUSES와 동일 값.
# 여기에도 두는 이유: store 계층의 terminal 가드 SQL이 독립적으로 enum을
# 알아야 하기 때문(서비스 계층 상수 변경이 DB 가드를 무력화하지 않도록
# 의도적 중복 — 변경 시 양쪽을 함께 갱신할 것).
TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")
RUN_STATUS_CHECK = (
    "unknown",
    "idle",
    "queued",
    "running",
    "waiting_input",
    "waiting_approval",
    "completed",
    "failed",
    "cancelled",
)

# PATCH/UPDATE에서 "변경하지 않음"과 "NULL로 설정"을 구분하기 위한 센티널.
_UNSET: Any = object()


def _new_id() -> str:
    return uuid.uuid4().hex


class ObservabilityStoreMixin:
    # ---- domain_counters (전역 단조 카운터 — receive_cursor용) ----

    _EVENTS_CURSOR_COUNTER = "events.receive_cursor"

    def next_domain_counter(self, name: str) -> int:
        """단조 증가 카운터의 다음 값 — UPDATE 행 잠금으로 직렬화.

        INSERT OR IGNORE로 행을 보장한 뒤 value=value+1 ... RETURNING으로
        새 값을 읽는다. SQLite/PostgreSQL 모두 RETURNING을 지원하며,
        동시 호출은 행 잠금에서 직렬화돼 중복 값을 반환하지 않는다."""
        now_iso = _iso(_now())
        with self.tx(immediate=True) as c:
            c.execute(
                "INSERT OR IGNORE INTO domain_counters(name,value,updated_at)"
                " VALUES(?,?,?)",
                (name, 0, now_iso),
            )
            row = c.execute(
                "UPDATE domain_counters SET value=value+1, updated_at=?"
                " WHERE name=? RETURNING value",
                (now_iso, name),
            ).fetchone()
            assert row is not None
            return int(row["value"] if isinstance(row, dict) else row[0])

    # ---- connectors (foundation 테이블 — 관제 조회용 읽기) ----

    def list_connectors_for_machine(
        self, organization_id: str, machine_id: str
    ) -> list[dict[str, Any]]:
        """머신의 connector 행들 — 재등록 이력이 있을 수 있어 복수 반환.

        호출부는 revoked_at 없는 최신 행을 우선 선택한다."""
        rows = self._conn.execute(
            "SELECT * FROM connectors WHERE organization_id=? AND machine_id=?"
            " ORDER BY created_at DESC, id DESC",
            (organization_id, machine_id),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- agents ----

    @staticmethod
    def _agent_json(r: Any) -> dict[str, Any]:
        return dict(r)

    def create_agent(
        self,
        organization_id: str,
        *,
        machine_id: str = "",
        client_id: str = "",
        client_name: str = "",
        provider_family: str = "",
        surface: str = "",
        display_name: str = "",
        registration_mode: str = "connector",
        model_label: str | None = None,
        reported_work_status: str | None = None,
        evidence: str = "unknown",
        confirmed_by: str | None = None,
        last_confirmed_at: str | None = None,
        response_model: str | None = None,
        connection_state: str | None = None,
        last_seen_at: str | None = None,
    ) -> dict[str, Any]:
        aid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO agents(id,organization_id,machine_id,client_id,"
                "client_name,provider_family,surface,display_name,"
                "registration_mode,model_label,reported_work_status,evidence,"
                "confirmed_by,last_confirmed_at,response_model,connection_state,"
                "last_seen_at,version,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    aid,
                    organization_id,
                    machine_id,
                    client_id,
                    client_name,
                    provider_family,
                    surface,
                    display_name or client_name,
                    registration_mode,
                    model_label,
                    reported_work_status,
                    evidence,
                    confirmed_by,
                    last_confirmed_at,
                    response_model,
                    connection_state,
                    last_seen_at,
                    1,
                    now,
                    now,
                ),
            )
        row = self.get_agent(aid)
        assert row is not None
        return row

    def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        r = self._conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
        return self._agent_json(r) if r else None

    def get_connector_agent(
        self, organization_id: str, machine_id: str, client_name: str
    ) -> dict[str, Any] | None:
        """커넥터 실측 agent dedupe 조회 — (org,machine,client_name,connector)."""
        r = self._conn.execute(
            "SELECT * FROM agents WHERE organization_id=? AND machine_id=?"
            " AND client_name=? AND registration_mode='connector'"
            " ORDER BY created_at ASC, id ASC LIMIT 1",
            (organization_id, machine_id, client_name),
        ).fetchone()
        return self._agent_json(r) if r else None

    def list_agents(
        self,
        organization_id: str,
        *,
        machine_id: str = "",
        client_name: str = "",
        provider_family: str = "",
        registration_mode: str = "",
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """에이전트 목록 — created_at,id ASC keyset 페이지.

        connection_state 필터는 저장 컬럼이 아니라 라우터가 계산값으로
        후처리한다(저장값은 heartbeat 시점의 캐시 — 읽기 경로는 항상
        connectors.last_seen_at 기준으로 재계산한다)."""
        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = "SELECT * FROM agents WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if machine_id:
            sql += " AND machine_id=?"
            params.append(machine_id)
        if client_name:
            sql += " AND client_name=?"
            params.append(client_name)
        if provider_family:
            sql += " AND provider_family=?"
            params.append(provider_family)
        if registration_mode:
            sql += " AND registration_mode=?"
            params.append(registration_mode)
        if cursor is not None:
            ts, aid = cursor
            sql += " AND (created_at > ? OR (created_at = ? AND id > ?))"
            params += [ts, ts, aid]
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [self._agent_json(r) for r in rows[:n]]

    def update_agent_cas(
        self,
        agent_id: str,
        *,
        expected_version: int,
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        """agent 갱신 — version CAS. 충돌·미존재 시 None.

        fields는 화이트리스트 컬럼만 받는다(서비스 계층이 검증).
        version은 항상 +1, updated_at은 서버 시각."""
        allowed = {
            "machine_id",
            "client_id",
            "client_name",
            "provider_family",
            "surface",
            "display_name",
            "model_label",
            "reported_work_status",
            "evidence",
            "confirmed_by",
            "last_confirmed_at",
            "response_model",
            "connection_state",
            "last_seen_at",
        }
        sets = ["version=version+1", "updated_at=?"]
        params: list[Any] = [_iso(_now())]
        for col, val in fields.items():
            if col not in allowed:
                raise ValueError(f"agent field not updatable: {col}")
            sets.append(f"{col}=?")
            params.append(val)
        params += [agent_id, expected_version]
        with self.tx() as c:
            cur = c.execute(
                f"UPDATE agents SET {', '.join(sets)} WHERE id=? AND version=?",  # noqa: S608 — sets는 고정 컬럼명만 포함, 값은 전부 바인딩
                params,
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                return None
        return self.get_agent(agent_id)

    def touch_machine_agents_seen(
        self,
        organization_id: str,
        machine_id: str,
        *,
        last_seen_at: str,
        connection_state: str,
    ) -> int:
        """heartbeat 수신 시각 전파 — 해당 머신의 connector-mode agent만
        last_seen_at·connection_state를 갱신한다(manual agent는 연결 상태를
        갖지 않으므로 건드리지 않는다)."""
        now = _iso(_now())
        with self.tx() as c:
            cur = c.execute(
                "UPDATE agents SET last_seen_at=?, connection_state=?,"
                " updated_at=? WHERE organization_id=? AND machine_id=?"
                " AND registration_mode='connector'",
                (last_seen_at, connection_state, now, organization_id, machine_id),
            )
        return int(getattr(cur, "rowcount", 0) or 0)

    # ---- client_installations (수동 등록이 생성) ----

    def find_client_installation(
        self, organization_id: str, machine_id: str, client_name: str
    ) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM client_installations WHERE organization_id=?"
            " AND machine_id=? AND client_name=?"
            " ORDER BY created_at ASC, id ASC LIMIT 1",
            (organization_id, machine_id, client_name),
        ).fetchone()
        return dict(r) if r else None

    def create_client_installation(
        self,
        organization_id: str,
        *,
        machine_id: str,
        client_name: str,
        client_version: str = "",
        provider_family: str = "",
        surface: str = "",
        scope: str = "",
    ) -> dict[str, Any]:
        cid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO client_installations(id,organization_id,machine_id,"
                "provider_family,client_name,client_version,surface,scope,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    cid,
                    organization_id,
                    machine_id,
                    provider_family,
                    client_name,
                    client_version,
                    surface,
                    scope,
                    now,
                    now,
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM client_installations WHERE id=?", (cid,)
        ).fetchone()
        assert row is not None
        return dict(row)

    def update_client_installation_version(
        self, installation_id: str, *, client_version: str
    ) -> None:
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "UPDATE client_installations SET client_version=?, updated_at=?"
                " WHERE id=?",
                (client_version, now, installation_id),
            )

    # ---- agent_sessions ----

    def get_agent_session(
        self, agent_id: str, external_session_id: str
    ) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM agent_sessions WHERE agent_id=? AND external_session_id=?",
            (agent_id, external_session_id),
        ).fetchone()
        return dict(r) if r else None

    def create_agent_session(
        self,
        organization_id: str,
        *,
        agent_id: str,
        external_session_id: str,
        project_id: str = "",
        started_at: str | None = None,
    ) -> dict[str, Any]:
        sid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO agent_sessions(id,organization_id,agent_id,project_id,"
                "external_session_id,started_at,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    sid,
                    organization_id,
                    agent_id,
                    project_id,
                    external_session_id,
                    started_at or now,
                    now,
                    now,
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM agent_sessions WHERE id=?", (sid,)
        ).fetchone()
        assert row is not None
        return dict(row)

    def touch_agent_session(
        self,
        session_id: str,
        *,
        started_at: str | None = None,
        ended_at: str | None = _UNSET,
        project_id: str | None = None,
    ) -> dict[str, Any] | None:
        """세션 수명주기 갱신 — session_started/ended 이벤트 투영용.

        project_id는 비어 있지 않은 값만 설정한다 — 이미 바인딩된
        project_id를 이후 이벤트가 덮어쓰지 않는다(호출부가 빈 값일
        때만 넘긴다)."""
        now = _iso(_now())
        sets = ["updated_at=?"]
        params: list[Any] = [now]
        if started_at is not None:
            sets.append("started_at=?")
            params.append(started_at)
        if ended_at is not _UNSET:
            sets.append("ended_at=?")
            params.append(ended_at)
        if project_id:
            # 최초 바인딩만 유지 — 이미 값이 있으면 COALESCE가 기존 값을
            # 보존한다(UPDATE 전체의 WHERE 가드가 아니므로 started_at 등
            # 다른 필드 갱신은 항상 적용된다). 동시 이벤트의 TOCTOU 덮어쓰기
            # 방지 — 판정이 아니라 같은 UPDATE 식 안에서 원자적으로 결정.
            sets.append("project_id=COALESCE(NULLIF(project_id,''),?)")
            params.append(project_id)
        params.append(session_id)
        with self.tx() as c:
            c.execute(
                f"UPDATE agent_sessions SET {', '.join(sets)} WHERE id=?",  # noqa: S608 — sets는 고정 컬럼명만 포함
                params,
            )
        return self.get_agent_session_by_id(session_id)

    def get_agent_session_by_id(self, session_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM agent_sessions WHERE id=?", (session_id,)
        ).fetchone()
        return dict(r) if r else None

    def find_agent_session_by_external(
        self, organization_id: str, external_session_id: str
    ) -> dict[str, Any] | None:
        """외부 session id로 조직 내 세션 조회 — id 또는 external_session_id."""
        r = self._conn.execute(
            "SELECT * FROM agent_sessions WHERE organization_id=?"
            " AND (id=? OR external_session_id=?)"
            " ORDER BY created_at ASC, id ASC LIMIT 1",
            (organization_id, external_session_id, external_session_id),
        ).fetchone()
        return dict(r) if r else None

    def list_agent_sessions(
        self,
        organization_id: str,
        *,
        agent_id: str = "",
        project_id: str = "",
        client_name: str = "",
        status: str = "",
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """세션 목록 — updated_at,id DESC keyset 페이지(최근 활동 순).

        agents를 조인해 client_name/display_name/machine_id를 붙이고
        runs 개수를 서브쿼리로 계산한다 — run_count는 페이지·필터와
        무관하게 해당 세션의 전체 실행 수다. status는 저장 컬럼이
        아니라 ended_at 유무로 필터한다("active"/"ended")."""
        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = (
            "SELECT s.*, a.client_name AS agent_client_name,"
            " a.display_name AS agent_display_name,"
            " a.machine_id AS agent_machine_id,"
            " (SELECT COUNT(*) FROM runs r WHERE r.organization_id=s.organization_id"
            " AND r.session_id=s.id) AS run_count"
            " FROM agent_sessions s"
            " JOIN agents a ON a.id=s.agent_id"
            " WHERE s.organization_id=?"
        )
        params: list[Any] = [organization_id]
        if agent_id:
            sql += " AND s.agent_id=?"
            params.append(agent_id)
        if project_id:
            sql += " AND s.project_id=?"
            params.append(project_id)
        if client_name:
            sql += " AND a.client_name=?"
            params.append(client_name)
        if status == "active":
            sql += " AND s.ended_at IS NULL"
        elif status == "ended":
            sql += " AND s.ended_at IS NOT NULL"
        if cursor is not None:
            ts, sid = cursor
            sql += " AND (s.updated_at < ? OR (s.updated_at = ? AND s.id < ?))"
            params += [ts, ts, sid]
        sql += " ORDER BY s.updated_at DESC, s.id DESC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    # ---- runs ----

    @staticmethod
    def _run_filters(
        sql: str,
        params: list[Any],
        *,
        session_id: str = "",
        project_id: str = "",
        machine_id: str = "",
        status: str = "",
        model: str = "",
        observed_from: str = "",
        observed_to: str = "",
        statuses: tuple[str, ...] = (),
        observed_before: str = "",
        exclude_session_ended: bool = False,
    ) -> str:
        """runs 목록/통계 공통 필터 — list_runs와 run_stats가 공유한다."""
        if session_id:
            sql += " AND r.session_id=?"
            params.append(session_id)
        if project_id:
            sql += " AND s.project_id=?"
            params.append(project_id)
        if machine_id:
            sql += " AND a.machine_id=?"
            params.append(machine_id)
        if status:
            sql += " AND r.status=?"
            params.append(status)
        if model:
            sql += " AND (r.requested_model LIKE ? OR r.response_model LIKE ?)"
            like = f"%{model}%"
            params += [like, like]
        if observed_from:
            sql += " AND r.last_observed_at >= ?"
            params.append(observed_from)
        if observed_to:
            sql += " AND r.last_observed_at <= ?"
            params.append(observed_to)
        if statuses:
            sql += f" AND r.status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        if observed_before:
            # 마지막 활동 = last_observed_at(이벤트 투영마다 갱신), 미기록
            # 행은 updated_at으로 폴백 — 빈 문자열은 어떤 cutoff보다 작아
            # COALESCE로 반드시 폴백하게 한다.
            sql += (
                " AND COALESCE(NULLIF(r.last_observed_at,''), r.updated_at) < ?"
            )
            params.append(observed_before)
        if exclude_session_ended:
            # 세션이 종료된 run은 "정체"가 아니라 수명 종료된 것이다.
            # (session_ended는 run 상태를 바꾸지 않으므로 status만으로는 제외 불가)
            sql += " AND (s.ended_at IS NULL OR s.ended_at = '')"
        return sql

    _RUN_JOINS = (
        " FROM runs r"
        " JOIN agent_sessions s ON s.id = r.session_id"
        " JOIN agents a ON a.id = s.agent_id"
    )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        r = self._conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return dict(r) if r else None

    def get_run_by_external(
        self, organization_id: str, session_id: str, external_run_id: str
    ) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM runs WHERE organization_id=? AND session_id=?"
            " AND external_run_id=?",
            (organization_id, session_id, external_run_id),
        ).fetchone()
        return dict(r) if r else None

    def create_run(
        self,
        organization_id: str,
        *,
        session_id: str,
        external_run_id: str,
        snapshot_id: str = "",
        requested_model: str | None = None,
        response_model: str | None = None,
        model_evidence: str = "unknown",
        status: str = "unknown",
        last_source_epoch: str = "",
        last_source_sequence: int | None = None,
        last_observed_at: str = "",
    ) -> dict[str, Any]:
        rid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO runs(id,organization_id,session_id,external_run_id,"
                "snapshot_id,requested_model,response_model,model_evidence,status,"
                "last_source_epoch,last_source_sequence,last_observed_at,version,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    organization_id,
                    session_id,
                    external_run_id,
                    snapshot_id,
                    requested_model,
                    response_model,
                    model_evidence,
                    status,
                    last_source_epoch,
                    last_source_sequence,
                    last_observed_at,
                    1,
                    now,
                    now,
                ),
            )
        row = self.get_run(rid)
        assert row is not None
        return row

    def update_run_projection(
        self,
        run_id: str,
        *,
        status: str | None = None,
        last_source_epoch: str | None = None,
        last_source_sequence: int | None = _UNSET,
        last_observed_at: str | None = None,
        requested_model: Any = _UNSET,
        response_model: Any = _UNSET,
        model_evidence: str | None = None,
        snapshot_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Run 투영 갱신 — terminal 불변은 호출부(서비스) 판정 + 이 UPDATE의
        CAS 가드가 이중으로 강제한다.

        status를 설정하는 경우 WHERE에 `status NOT IN (terminal) OR
        status=<신규값>`을 추가한다 — 이미 terminal인 행의 status 변경은
        rowcount=0으로 차단되고 현재 행을 그대로 반환한다(동시 이벤트가
        terminal 상태를 덮어쓰지 못한다). 동일 status 재기록은 멱등
        재투영으로 허용한다.

        last_source_sequence/requested_model/response_model은 _UNSET이면
        변경하지 않고, 명시 값(None 포함)이면 덮어쓴다 — response_model의
        명시 NULL은 "미수집" 보존에 필요하다."""
        now = _iso(_now())
        sets = ["version=version+1", "updated_at=?"]
        params: list[Any] = [now]
        if status is not None:
            sets.append("status=?")
            params.append(status)
        if last_source_epoch is not None:
            sets.append("last_source_epoch=?")
            params.append(last_source_epoch)
        if last_source_sequence is not _UNSET:
            sets.append("last_source_sequence=?")
            params.append(last_source_sequence)
        if last_observed_at is not None:
            sets.append("last_observed_at=?")
            params.append(last_observed_at)
        if requested_model is not _UNSET:
            sets.append("requested_model=?")
            params.append(requested_model)
        if response_model is not _UNSET:
            sets.append("response_model=?")
            params.append(response_model)
        if model_evidence is not None:
            sets.append("model_evidence=?")
            params.append(model_evidence)
        if snapshot_id is not None:
            sets.append("snapshot_id=?")
            params.append(snapshot_id)
        params.append(run_id)
        where = "id=?"
        if status is not None:
            where += (
                " AND (status NOT IN ('completed','failed','cancelled')"
                " OR status=?)"
            )
            params.append(status)
        with self.tx() as c:
            cur = c.execute(
                f"UPDATE runs SET {', '.join(sets)} WHERE {where}",  # noqa: S608 — sets/where는 고정 컬럼명·SQL만 포함, 값은 전부 바인딩
                params,
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                # CAS 실패 — terminal 전이 차단 또는 행 소실. 현재 행을
                # 그대로 반환해 호출부가 실제 상태를 보게 한다.
                return self.get_run(run_id)
        return self.get_run(run_id)

    def list_runs(
        self,
        organization_id: str,
        *,
        session_id: str = "",
        project_id: str = "",
        machine_id: str = "",
        status: str = "",
        model: str = "",
        observed_from: str = "",
        observed_to: str = "",
        statuses: tuple[str, ...] = (),
        observed_before: str = "",
        exclude_session_ended: bool = False,
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Run 목록 — last_observed_at,id DESC keyset 페이지.

        cursor는 라우터가 (last_observed_at,id) 2파트로 디코드해 넘긴다.
        machine_id/project_id 필터는 agent_sessions·agents 조인으로 적용.
        statuses는 status 단일값 필터와 별개의 IN 목록(정체 큐 등 복수 상태
        선택용), observed_before는 마지막 활동 시각 상한(ISO 문자열 비교)이다."""
        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = (
            "SELECT r.*, s.external_session_id AS session_external_id,"
            " s.project_id AS session_project_id,"
            " s.ended_at AS session_ended_at,"
            " a.id AS agent_id, a.machine_id AS agent_machine_id,"
            " a.client_name AS agent_client_name"
            + self._RUN_JOINS
            + " WHERE r.organization_id=?"
        )
        params: list[Any] = [organization_id]
        sql = self._run_filters(
            sql,
            params,
            session_id=session_id,
            project_id=project_id,
            machine_id=machine_id,
            status=status,
            model=model,
            observed_from=observed_from,
            observed_to=observed_to,
            statuses=statuses,
            observed_before=observed_before,
            exclude_session_ended=exclude_session_ended,
        )
        if cursor is not None:
            ts, rid = cursor
            sql += " AND (r.last_observed_at < ? OR (r.last_observed_at = ? AND r.id < ?))"
            params += [ts, ts, rid]
        sql += " ORDER BY r.last_observed_at DESC, r.id DESC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    def run_stats(
        self,
        organization_id: str,
        *,
        session_id: str = "",
        project_id: str = "",
        machine_id: str = "",
        status: str = "",
        model: str = "",
        observed_from: str = "",
        observed_to: str = "",
        statuses: tuple[str, ...] = (),
        observed_before: str = "",
        exclude_session_ended: bool = False,
    ) -> dict[str, Any]:
        """runs 집계 메타 — 필터 조건 전체의 총 건수와 마지막 관측 시각.

        커서·limit과 무관하게 같은 필터의 전체 규모를 돌려준다 —
        목록 API의 meta.total/last_observed_at 용도."""
        sql = (
            "SELECT COUNT(*) AS total, MAX(r.last_observed_at) AS last_observed_at"
            + self._RUN_JOINS
            + " WHERE r.organization_id=?"
        )
        params: list[Any] = [organization_id]
        sql = self._run_filters(
            sql,
            params,
            session_id=session_id,
            project_id=project_id,
            machine_id=machine_id,
            status=status,
            model=model,
            observed_from=observed_from,
            observed_to=observed_to,
            statuses=statuses,
            observed_before=observed_before,
            exclude_session_ended=exclude_session_ended,
        )
        row = self._conn.execute(sql, params).fetchone()
        r = dict(row) if row else {}
        return {
            "total": int(r.get("total") or 0),
            "last_observed_at": r.get("last_observed_at"),
        }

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

    # ---- usage_records ----

    def insert_usage_record(
        self,
        *,
        organization_id: str,
        run_id: str,
        event_id: str,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_tokens: int | None = None,
        estimated_cost: str | None = None,
        currency: str = "",
        pricing_version: str = "",
        evidence: str = "unknown",
    ) -> dict[str, Any] | None:
        """사용량 기록 — UNIQUE(run_id,event_id)로 재투영 중복을 차단.

        미수집 토큰은 None 그대로 저장한다(0으로 변환 금지 — null≠0)."""
        uid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO usage_records(id,organization_id,run_id,"
                "event_id,input_tokens,output_tokens,cached_tokens,"
                "estimated_cost,currency,pricing_version,evidence,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uid,
                    organization_id,
                    run_id,
                    event_id,
                    input_tokens,
                    output_tokens,
                    cached_tokens,
                    estimated_cost,
                    currency,
                    pricing_version,
                    evidence,
                    now,
                ),
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                return None
        row = self._conn.execute(
            "SELECT * FROM usage_records WHERE id=?", (uid,)
        ).fetchone()
        return dict(row) if row else None

    def list_usage_for_run(
        self, organization_id: str, run_id: str
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM usage_records WHERE organization_id=? AND run_id=?"
            " ORDER BY created_at ASC, id ASC",
            (organization_id, run_id),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_usage_since(
        self, organization_id: str, since_iso: str
    ) -> list[dict[str, Any]]:
        """since_iso(UTC ISO) 이후 사용량 레코드 + AI/모델 차원.

        usage_records.run_id는 내부 runs.id — LEFT JOIN으로
        agents.client_name/provider_family와 runs의 모델을 붙인다.
        run이 해석되지 않은 레코드도 행이 유지되고 차원은 ''가 된다.
        usage_records는 org 범위가 넓어 행 수가 커질 수 있으므로
        호출부가 기간을 제한한다(기본 90일)."""
        rows = self._conn.execute(
            "SELECT u.run_id,u.event_id,u.input_tokens,u.output_tokens,"
            "u.cached_tokens,u.estimated_cost,u.currency,u.evidence,"
            "u.created_at,"
            "COALESCE(NULLIF(a.client_name,''),NULLIF(a.provider_family,''),'')"
            " AS provider_key,"
            "COALESCE(NULLIF(a.display_name,''),NULLIF(a.client_name,''),"
            "NULLIF(a.provider_family,''),'') AS provider_label,"
            "COALESCE(a.provider_family,'') AS provider_family,"
            "COALESCE(NULLIF(r.response_model,''),NULLIF(r.requested_model,''),"
            "NULLIF(a.model_label,''),'') AS model_key"
            " FROM usage_records u"
            " LEFT JOIN runs r ON r.id=u.run_id"
            "  AND r.organization_id=u.organization_id"
            " LEFT JOIN agent_sessions s ON s.id=r.session_id"
            "  AND s.organization_id=u.organization_id"
            " LEFT JOIN agents a ON a.id=s.agent_id"
            "  AND a.organization_id=u.organization_id"
            " WHERE u.organization_id=? AND u.created_at>=?"
            " ORDER BY u.created_at ASC",
            (organization_id, since_iso),
        ).fetchall()
        return [dict(r) for r in rows]
