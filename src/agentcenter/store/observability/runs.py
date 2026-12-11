# mypy: disable-error-code="attr-defined"
"""RunsMixin — runs 저장소 (spec 005, 07_DB §7).

observability 패키지 분할의 일부 — 실행 투영·terminal 가드·목록/통계."""
from __future__ import annotations

from typing import Any

from ..util import _clamp_limit, _iso, _now
from ._common import _UNSET, _new_id


class RunsMixin:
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
        reasoning_effort: Any = _UNSET,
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
        if reasoning_effort is not _UNSET:
            sets.append("reasoning_effort=?")
            params.append(reasoning_effort)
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

    def cas_run_status(self, run_id: str, *, from_status: str, to_status: str) -> bool:
        """run status expected CAS — status=from_status일 때만 UPDATE, rowcount==1이면 성공.

        resume의 waiting_approval→queued 등 전이 레이스 방지에 사용: 전이에 성공한
        호출부만 진행한다. update_run_projection의 terminal 가드는 terminal 덮어를
        막을 뿐이라 queued→queued는 통과한다 — 이 메서드는 from 정확 일치다."""
        now = _iso(_now())
        with self.tx() as c:
            cur = c.execute(
                "UPDATE runs SET status=?, version=version+1, updated_at=?"
                " WHERE id=? AND status=?",
                (to_status, now, run_id, from_status),
            )
            return int(getattr(cur, "rowcount", 0) or 0) == 1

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
            " s.title AS session_title,"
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
