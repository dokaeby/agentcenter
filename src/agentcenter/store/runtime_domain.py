# mypy: disable-error-code="attr-defined"
"""RuntimeDomainStoreMixin — Agent Runtime 도메인 저장소 (spec 012).

agent_definitions / runtime_tools / runtime_sessions / runtime_messages /
corpus_documents / corpus_chunks 6종 테이블의 저수준 접근.

runs 연동: create_runtime_run은 관제 runs 행을 origin='runtime',
status='queued'로 만든다. runs 목록/통계 쿼리는 agent_sessions⋈agents
INNER JOIN이라, 런타임 전용 세션도 관제에 보이려면 관제 측 미러 행이
필요하다 — agent_definitions 1개당 agents 행 1개(client_name=
"runtime:{definition_id}", registration_mode='manual')를 지연 생성하고,
runtime_session 1개당 agent_sessions 행 1개(external_session_id=
"runtime:{runtime_session_id}")를 지연 생성한다. 'manual'을 쓰는 이유:
agents의 부분 UNIQUE 인덱스 idx_agents_connector_dedupe는
registration_mode='connector' 행만 대상이라, machine_id/client_name이
빈 런타임 행이 connector 모드면 첫 행 이후 UNIQUE 충돌이 난다.

메모리 진실 원천은 runtime_messages다 — agent_sessions/runs는 관제
투영용 미러일 뿐 대화 내용은 담지 않는다(plan.md 재사용 결정 4).
"""

from __future__ import annotations

import json
from typing import Any

from .observability._common import _new_id
from .util import _clamp_limit, _iso, _now


def _j(value: Any, default: str) -> str:
    """list/dict → JSON 문자열. 이미 문자열이면 그대로, None/기타는 default."""
    if isinstance(value, str):
        return value
    if value is None:
        return default
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return default


class RuntimeDomainStoreMixin:
    # ---- agent_definitions ----

    _AGENT_DEFINITION_FIELDS = {
        "name",
        "description",
        "system_prompt",
        "model",
        "tools",
        "step_budget",
        "memory_policy",
        "graph",
        "enabled",
    }

    def create_agent_definition(
        self,
        organization_id: str,
        *,
        name: str,
        system_prompt: str,
        model: str,
        description: str = "",
        tools: Any = None,
        step_budget: int = 10,
        memory_policy: str = "session",
        graph: Any = "",
        enabled: bool = True,
    ) -> dict[str, Any]:
        aid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO agent_definitions(id,organization_id,name,"
                "description,system_prompt,model,tools,step_budget,"
                "memory_policy,graph,enabled,version,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    aid,
                    organization_id,
                    name,
                    description,
                    system_prompt,
                    model,
                    _j(tools, "[]") if tools is not None else "[]",
                    int(step_budget),
                    memory_policy,
                    _j(graph, ""),
                    1 if enabled else 0,
                    1,
                    now,
                    now,
                ),
            )
        row = self.get_agent_definition(aid)
        assert row is not None
        return row

    def get_agent_definition(self, definition_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM agent_definitions WHERE id=?", (definition_id,)
        ).fetchone()
        return dict(r) if r else None

    def list_agent_definitions(
        self,
        organization_id: str,
        *,
        enabled_only: bool = False,
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """정의 목록 — created_at,id ASC keyset 페이지."""
        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = "SELECT * FROM agent_definitions WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if enabled_only:
            sql += " AND enabled=1"
        if cursor is not None:
            ts, did = cursor
            sql += " AND (created_at > ? OR (created_at = ? AND id > ?))"
            params += [ts, ts, did]
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(n + 1)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows[:n]]

    def update_agent_definition(
        self,
        definition_id: str,
        *,
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        """정의 갱신 — version=version+1·updated_at=서버 시각.

        정의 변경은 run이 참조하는 스냅샷 버전을 바꾸므로 enabled 토글을
        포함한 모든 변경이 version을 올린다. fields는 화이트리스트 컬럼만
        받는다. JSON 컬럼(tools/graph)은 list/dict/str 모두 허용."""
        sets = ["version=version+1", "updated_at=?"]
        params: list[Any] = [_iso(_now())]
        for col, val in fields.items():
            if col not in self._AGENT_DEFINITION_FIELDS:
                raise ValueError(f"agent_definition field not updatable: {col}")
            if col in ("tools", "graph"):
                val = _j(val, "[]" if col == "tools" else "")
            elif col == "enabled":
                val = 1 if val else 0
            sets.append(f"{col}=?")
            params.append(val)
        params += [definition_id]
        with self.tx() as c:
            cur = c.execute(
                f"UPDATE agent_definitions SET {', '.join(sets)} WHERE id=?",  # noqa: S608 — sets는 고정 컬럼명만 포함, 값은 전부 바인딩
                params,
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                return None
        return self.get_agent_definition(definition_id)

    def set_agent_definition_enabled(
        self, definition_id: str, enabled: bool
    ) -> dict[str, Any] | None:
        """활성화 토글 — update_agent_definition과 동일하게 version +1."""
        return self.update_agent_definition(
            definition_id, fields={"enabled": enabled}
        )

    # ---- runtime_tools ----

    _RUNTIME_TOOL_FIELDS = {
        "name",
        "description",
        "input_schema",
        "executor",
        "executor_config",
        "permission_scope",
        "requires_approval",
        "side_effect",
        "enabled",
    }

    def create_runtime_tool(
        self,
        organization_id: str,
        *,
        name: str,
        description: str,
        input_schema: Any,
        executor: str,
        executor_config: Any = None,
        permission_scope: str,
        requires_approval: bool = False,
        side_effect: str = "read",
        enabled: bool = True,
    ) -> dict[str, Any]:
        """도구 등록 — (organization_id,name) UNIQUE 위반 시 IntegrityError."""
        tid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO runtime_tools(id,organization_id,name,description,"
                "input_schema,executor,executor_config,permission_scope,"
                "requires_approval,side_effect,enabled,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    tid,
                    organization_id,
                    name,
                    description,
                    _j(input_schema, "{}"),
                    executor,
                    _j(executor_config, "{}") if executor_config is not None else "{}",
                    permission_scope,
                    1 if requires_approval else 0,
                    side_effect,
                    1 if enabled else 0,
                    now,
                    now,
                ),
            )
        row = self.get_runtime_tool(tid)
        assert row is not None
        return row

    def get_runtime_tool(self, tool_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM runtime_tools WHERE id=?", (tool_id,)
        ).fetchone()
        return dict(r) if r else None

    def list_runtime_tools(
        self,
        organization_id: str,
        *,
        enabled_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        n = _clamp_limit(limit, default=200, maximum=1000)
        sql = "SELECT * FROM runtime_tools WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if enabled_only:
            sql += " AND enabled=1"
        sql += " ORDER BY name ASC, id ASC LIMIT ?"
        params.append(n)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def update_runtime_tool(
        self,
        tool_id: str,
        *,
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        """도구 갱신 — 화이트리스트 컬럼만, updated_at=서버 시각."""
        sets = ["updated_at=?"]
        params: list[Any] = [_iso(_now())]
        for col, val in fields.items():
            if col not in self._RUNTIME_TOOL_FIELDS:
                raise ValueError(f"runtime_tool field not updatable: {col}")
            if col in ("input_schema", "executor_config"):
                val = _j(val, "{}")
            elif col in ("requires_approval", "enabled"):
                val = 1 if val else 0
            sets.append(f"{col}=?")
            params.append(val)
        params.append(tool_id)
        with self.tx() as c:
            cur = c.execute(
                f"UPDATE runtime_tools SET {', '.join(sets)} WHERE id=?",  # noqa: S608 — sets는 고정 컬럼명만 포함, 값은 전부 바인딩
                params,
            )
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                return None
        return self.get_runtime_tool(tool_id)

    def delete_runtime_tool(self, tool_id: str) -> bool:
        with self.tx() as c:
            cur = c.execute("DELETE FROM runtime_tools WHERE id=?", (tool_id,))
        return int(getattr(cur, "rowcount", 0) or 0) > 0

    # ---- runtime_sessions / runtime_messages ----

    def create_runtime_session(
        self,
        organization_id: str,
        *,
        agent_id: str,
        title: str = "",
    ) -> dict[str, Any]:
        sid = _new_id()
        now = _iso(_now())
        with self.tx() as c:
            c.execute(
                "INSERT INTO runtime_sessions(id,organization_id,agent_id,"
                "title,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (sid, organization_id, agent_id, title, now, now),
            )
        row = self.get_runtime_session(sid)
        assert row is not None
        return row

    def get_runtime_session(self, session_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM runtime_sessions WHERE id=?", (session_id,)
        ).fetchone()
        return dict(r) if r else None

    def list_runtime_sessions(
        self,
        organization_id: str,
        *,
        agent_id: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """세션 목록 — updated_at DESC(최근 활동 순)."""
        n = _clamp_limit(limit, default=50, maximum=1000)
        sql = "SELECT * FROM runtime_sessions WHERE organization_id=?"
        params: list[Any] = [organization_id]
        if agent_id:
            sql += " AND agent_id=?"
            params.append(agent_id)
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(n)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def append_runtime_message(
        self,
        organization_id: str,
        session_id: str,
        *,
        role: str,
        content: str = "",
        run_id: str = "",
        tool_calls: Any = None,
        tool_call_id: str = "",
    ) -> dict[str, Any]:
        """메시지 추가 — seq는 세션 내 MAX(seq)+1 자동 부여.

        tx(immediate=True)로 SQLite 쓰기 잠금을 즉시 잡아 check-then-act
        경합을 직렬화한다(PG는 단일 연결 tx가 행 잠금 수준에서 직렬화 —
        동시 append의 seq 중복 가능성은 UNIQUE 제약이 없어 허용한다).
        세션이 organization_id 소유가 아니면 ValueError."""
        sess = self.get_runtime_session(session_id)
        if sess is None or sess["organization_id"] != organization_id:
            raise ValueError("runtime session not found in organization")
        mid = _new_id()
        now = _iso(_now())
        with self.tx(immediate=True) as c:
            row = c.execute(
                "SELECT COALESCE(MAX(seq),0)+1 AS next_seq"
                " FROM runtime_messages WHERE session_id=?",
                (session_id,),
            ).fetchone()
            seq = int(row["next_seq"] if isinstance(row, dict) else row[0])
            c.execute(
                "INSERT INTO runtime_messages(id,session_id,run_id,seq,role,"
                "content,tool_calls,tool_call_id,compacted,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,0,?)",
                (
                    mid,
                    session_id,
                    run_id,
                    seq,
                    role,
                    content,
                    _j(tool_calls, "[]") if tool_calls is not None else "[]",
                    tool_call_id,
                    now,
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM runtime_messages WHERE id=?", (mid,)
        ).fetchone()
        assert row is not None
        return dict(row)

    def list_runtime_messages(
        self,
        organization_id: str,
        session_id: str,
        *,
        after_seq: int = 0,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """메시지 목록 — seq ASC 순(대화 재생 순서). after_seq 이후만."""
        n = _clamp_limit(limit, default=500, maximum=1000)
        sess = self.get_runtime_session(session_id)
        if sess is None or sess["organization_id"] != organization_id:
            return []
        rows = self._conn.execute(
            "SELECT * FROM runtime_messages WHERE session_id=? AND seq>?"
            " ORDER BY seq ASC LIMIT ?",
            (session_id, int(after_seq), n),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_runtime_messages_compacted(
        self, organization_id: str, session_id: str, *, before_seq: int
    ) -> int:
        """seq < before_seq인 메시지를 compacted=1로 표시 — compaction이
        이전 턴을 요약으로 대체했음을 기록한다. 표시된 행 수를 반환."""
        sess = self.get_runtime_session(session_id)
        if sess is None or sess["organization_id"] != organization_id:
            raise ValueError("runtime session not found in organization")
        with self.tx() as c:
            cur = c.execute(
                "UPDATE runtime_messages SET compacted=1"
                " WHERE session_id=? AND seq<? AND compacted=0",
                (session_id, int(before_seq)),
            )
        return int(getattr(cur, "rowcount", 0) or 0)

    # ---- corpus_documents / corpus_chunks ----

    def upsert_corpus_document(
        self,
        organization_id: str,
        *,
        title: str,
        content_hash: str,
        source_ref: str = "",
    ) -> dict[str, Any]:
        """문서 upsert — source_ref가 있으면 (org,source_ref)로 dedupe한다.

        - 같은 source_ref + 같은 content_hash → 제목만 갱신하고 기존
          청크를 보존한다(재임베딩 불필요).
        - 같은 source_ref + 다른 content_hash → content_hash·chunk_count=0
          갱신 + 기존 청크 삭제(드리프트 재수집 — 호출부가 insert_corpus_
          chunks로 새 청크를 넣는다).
        - source_ref='' → 매번 새 문서(UNIQUE 대상 아님).
        """
        now = _iso(_now())
        existing: dict[str, Any] | None = None
        if source_ref:
            r = self._conn.execute(
                "SELECT * FROM corpus_documents WHERE organization_id=?"
                " AND source_ref=?",
                (organization_id, source_ref),
            ).fetchone()
            existing = dict(r) if r else None
        with self.tx() as c:
            if existing is not None:
                if existing["content_hash"] == content_hash:
                    c.execute(
                        "UPDATE corpus_documents SET title=?, updated_at=?"
                        " WHERE id=?",
                        (title, now, existing["id"]),
                    )
                else:
                    c.execute(
                        "UPDATE corpus_documents SET title=?, content_hash=?,"
                        " chunk_count=0, updated_at=? WHERE id=?",
                        (title, content_hash, now, existing["id"]),
                    )
                    c.execute(
                        "DELETE FROM corpus_chunks WHERE document_id=?",
                        (existing["id"],),
                    )
                doc_id = str(existing["id"])
            else:
                doc_id = _new_id()
                c.execute(
                    "INSERT INTO corpus_documents(id,organization_id,title,"
                    "source_ref,content_hash,chunk_count,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,0,?,?)",
                    (
                        doc_id,
                        organization_id,
                        title,
                        source_ref,
                        content_hash,
                        now,
                        now,
                    ),
                )
        row = self._conn.execute(
            "SELECT * FROM corpus_documents WHERE id=?", (doc_id,)
        ).fetchone()
        assert row is not None
        return dict(row)

    def list_corpus_documents(
        self,
        organization_id: str,
        *,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """문서 목록 — created_at,id ASC (서비스 계층 keyset 커서와 정합)."""
        n = _clamp_limit(limit, default=200, maximum=1000)
        rows = self._conn.execute(
            "SELECT * FROM corpus_documents WHERE organization_id=?"
            " ORDER BY created_at ASC, id ASC LIMIT ?",
            (organization_id, n),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_corpus_document(self, document_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM corpus_documents WHERE id=?", (document_id,)
        ).fetchone()
        return dict(r) if r else None

    def find_corpus_document_by_source(
        self, organization_id: str, source_ref: str
    ) -> dict[str, Any] | None:
        if not source_ref:
            return None
        r = self._conn.execute(
            "SELECT * FROM corpus_documents WHERE organization_id=?"
            " AND source_ref=?",
            (organization_id, source_ref),
        ).fetchone()
        return dict(r) if r else None

    def delete_corpus_document(self, document_id: str) -> bool:
        """문서 삭제 — FK가 없으므로 청크를 같은 tx에서 수동 cascade한다."""
        with self.tx() as c:
            c.execute("DELETE FROM corpus_chunks WHERE document_id=?", (document_id,))
            cur = c.execute(
                "DELETE FROM corpus_documents WHERE id=?", (document_id,)
            )
        return int(getattr(cur, "rowcount", 0) or 0) > 0

    def insert_corpus_chunks(
        self,
        document_id: str,
        organization_id: str,
        chunks: list[dict[str, Any]],
    ) -> int:
        """청크 일괄 삽입 — 각 항목 {chunk_index, content, embedding?}.
        삽입 후 문서의 chunk_count를 실제 행 수로 맞춘다. 삽입 행 수 반환."""
        now = _iso(_now())
        with self.tx() as c:
            for ch in chunks:
                c.execute(
                    "INSERT INTO corpus_chunks(id,document_id,organization_id,"
                    "chunk_index,content,embedding,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (
                        _new_id(),
                        document_id,
                        organization_id,
                        int(ch.get("chunk_index", 0)),
                        str(ch.get("content") or ""),
                        _j(ch.get("embedding"), "") if ch.get("embedding") else "",
                        now,
                    ),
                )
            c.execute(
                "UPDATE corpus_documents SET chunk_count="
                "(SELECT COUNT(*) FROM corpus_chunks WHERE document_id=?)"
                ", updated_at=? WHERE id=?",
                (document_id, now, document_id),
            )
        return len(chunks)

    def list_corpus_chunks(
        self, document_id: str, *, organization_id: str = ""
    ) -> list[dict[str, Any]]:
        """문서의 청크 — chunk_index ASC 순."""
        sql = "SELECT * FROM corpus_chunks WHERE document_id=?"
        params: list[Any] = [document_id]
        if organization_id:
            sql += " AND organization_id=?"
            params.append(organization_id)
        sql += " ORDER BY chunk_index ASC, id ASC"
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def list_corpus_chunks_with_embeddings(
        self, organization_id: str, *, limit: int = 1000
    ) -> list[dict[str, Any]]:
        """임베딩이 있는 청크 전체 — retrieval 스캔용(org 범위)."""
        n = _clamp_limit(limit, default=1000, maximum=10000)
        rows = self._conn.execute(
            "SELECT * FROM corpus_chunks WHERE organization_id=?"
            " AND embedding<>'' ORDER BY document_id, chunk_index LIMIT ?",
            (organization_id, n),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- runs 연동 (spec 012 — 관제 runs에 origin='runtime'으로 투영) ----

    def _ensure_runtime_agent_row(
        self, c: Any, organization_id: str, definition: dict[str, Any]
    ) -> dict[str, Any]:
        """agent_definitions 행에 대응하는 관제 agents 행을 찾거나 만든다.

        client_name='runtime:{definition_id}'로 결정적 dedupe — 같은 정의의
        run은 같은 agents 행을 공유한다. registration_mode='manual'은
        connector dedupe 부분 UNIQUE 인덱스 대상이 아니므로 machine_id
        공백에서도 충돌하지 않는다(모듈 docstring 참조)."""
        client_name = f"runtime:{definition['id']}"
        row = c.execute(
            "SELECT * FROM agents WHERE organization_id=?"
            " AND registration_mode='manual' AND client_name=?"
            " ORDER BY created_at ASC, id ASC LIMIT 1",
            (organization_id, client_name),
        ).fetchone()
        if row is not None:
            return dict(row)
        # create_agent는 자체 tx를 열지만 호출부 tx 안에서는 savepoint로
        # 중첩돼 원자성을 유지한다.
        return self.create_agent(
            organization_id,
            client_name=client_name,
            display_name=str(definition.get("name") or client_name),
            provider_family="runtime",
            surface="runtime",
            registration_mode="manual",
            model_label=str(definition.get("model") or "") or None,
        )

    def _ensure_runtime_agent_session(
        self, c: Any, organization_id: str, agent_row: dict[str, Any],
        runtime_session_id: str,
    ) -> dict[str, Any]:
        """runtime_session에 대응하는 관제 agent_sessions 미러 행."""
        ext = f"runtime:{runtime_session_id}"
        row = c.execute(
            "SELECT * FROM agent_sessions WHERE agent_id=?"
            " AND external_session_id=?",
            (agent_row["id"], ext),
        ).fetchone()
        if row is not None:
            return dict(row)
        return self.create_agent_session(
            organization_id,
            agent_id=str(agent_row["id"]),
            external_session_id=ext,
            started_at=_iso(_now()),
        )

    def create_runtime_run(
        self,
        organization_id: str,
        *,
        runtime_session_id: str,
        external_run_id: str = "",
        requested_model: str | None = None,
    ) -> dict[str, Any]:
        """런타임 run 생성 — runs 행(origin='runtime', status='queued').

        관제 runs는 agent_sessions⋈agents JOIN으로만 목록에 노출되므로
        런타임 세션마다 agents(정의당 1행)·agent_sessions(세션당 1행)
        미러를 지연 생성한다 — 모두 find-or-create라 재시도해도 중복
        행이 생기지 않는다. 반환 행은 runs 행 그대로; 런타임 세션과의
        대응은 agent_sessions.external_session_id='runtime:{id}'로 추적한다.
        """
        sess = self.get_runtime_session(runtime_session_id)
        if sess is None or sess["organization_id"] != organization_id:
            raise ValueError("runtime session not found in organization")
        definition = self.get_agent_definition(str(sess["agent_id"]))
        if definition is None or definition["organization_id"] != organization_id:
            raise ValueError("agent definition not found in organization")
        with self.tx(immediate=True) as c:
            agent_row = self._ensure_runtime_agent_row(
                c, organization_id, definition
            )
            obs_session = self._ensure_runtime_agent_session(
                c, organization_id, agent_row, runtime_session_id
            )
            run = self.create_run(
                organization_id,
                session_id=str(obs_session["id"]),
                external_run_id=external_run_id or _new_id(),
                requested_model=(
                    requested_model
                    if requested_model is not None
                    else str(definition.get("model") or "") or None
                ),
                status="queued",
                last_observed_at=_iso(_now()) or "",
            )
            # create_run은 origin 컬럼을 모르므로(공용 INSERT) 여기서
            # 마킹한다 — spec 012 runs.origin='runtime'.
            c.execute(
                "UPDATE runs SET origin='runtime' WHERE id=?",
                (run["id"],),
            )
        row = self.get_run(str(run["id"]))
        assert row is not None
        return row
