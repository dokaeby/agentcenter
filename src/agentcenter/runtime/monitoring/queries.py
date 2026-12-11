"""관제 데이터 조회 (SV09-M1) — 세션·실행·사용량 메타데이터.

- 범위는 대화 도구와 같은 방식으로 도구가 정한다(D1): `own`은 로그인 사용자 본인 소유
  머신(`machines.owner_user_id`)의 기록만, `admin`은 조직 전체(대시보드 API와 같은 범위).
  대화 내용(턴 원문)은 어느 범위에서도 내보내지 않는다.
- 실행 시점 재검사: `own`은 로그인 사용자·활성 멤버십, `admin`은 로그인 사용자면 operator
  (대화 관리자 도구와 같은 `authorize_user`). API 키 run은 시작 시점 검사(`may_start`)를 따른다.
- 챗봇 자신의 실행(`runs.origin='runtime'`, 관측 미러 `client_name='runtime:*'`)은 제외한다.
- 대시보드 화면과 같은 행만 센다: 세션·실행 모두 호스트 수집기 행(`client_name='local-agent'`,
  `host:` 세션)을 빼고, 실행은 Codex 내부 자동 리뷰(`codex-auto-review`)도 뺀다. 사용량은
  실제 비용이므로 빼지 않는다.
- 실행 상태는 대시보드 '작업 중·대기·종료'와 같은 기준(`state`)과 정체 큐 기준(`stale`)을
  함께 준다. 수집기가 기록한 원래 상태(`status`)는 세션이 끝나도 running으로 남을 수 있다.
- 결과는 건수를 제한하고(최대 20행) 제목을 자른다. 엔진이 도구 결과를 비신뢰 데이터로
  감싸므로 세션 제목에 든 지시문은 모델에게 자료로만 전달된다.
- 기간은 서버 현지 시간대 기준: `day_offset`(0=오늘, 1=어제 …) 또는 `last_days`(최근 N일).
- 사용자 구분은 조직 안의 내부 사용자 아이디(`users.id`, OIDC issuer+subject와 1:1)로 한다
  (2026-12-11 사용자 확정). `own`은 질문한 사용자 본인 아이디로 고정되고, `admin`은 조직 전체이되
  `owner`(아이디)로 한 사용자만 볼 수 있으며 결과 행마다 소유자(아이디·표시 이름)를 붙인다.
  이름·이메일은 표시용이라 필터로 받지 않는다 — 구성원 조회(`list_members`)로 아이디를 찾는다.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal, InvalidOperation
from typing import Any

from ...services.run_projection import (
    RUN_STATUSES,
    STALE_RUN_INACTIVE_MINUTES,
    STALE_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    WORKING_RUN_STATUSES,
)

MAX_ROWS = 20
MAX_DAYS = 30
MAX_USAGE_DAYS = 90
TITLE_LIMIT = 120
_RUNTIME_CLIENT_LIKE = "runtime:%"
# 대시보드(App.tsx 작업 표·SessionsPage)가 숨기는 행 — 호스트 수집기와 Codex 내부 자동 리뷰.
_HOST_CLIENT = "local-agent"
_HOST_SESSION_LIKE = "host:%"
_REVIEW_MODEL = "codex-auto-review"
RUN_STATES = ("working", "waiting", "ended", "stale")
_UNOWNED = {"user_id": "", "name": "(소유자 미지정)"}


# ---- 공통 ----


SCOPES = ("own", "admin")


def authorize(store: Any, organization_id: str, actor: str, scope: str) -> str | None:
    """실행 시점 재검사. `own`이면 본인 user_id를, `admin`이면 None을 돌려준다."""
    from ..conversation.queries import authorize_user

    if scope == "own":
        return authorize_user(store, organization_id, actor, admin=False)
    if scope != "admin":
        raise ValueError("unknown scope")
    if actor.startswith("user:"):
        authorize_user(store, organization_id, actor, admin=True)
    return None


def _owned_machines(store: Any, organization_id: str, user_id: str) -> int:
    rows = _rows(
        store,
        "SELECT COUNT(*) AS n FROM machines WHERE organization_id=? AND owner_user_id=?",
        [organization_id, user_id],
    )
    return int(rows[0]["n"] or 0)


def _scope_info(
    store: Any, organization_id: str, owner: str | None, *, admin: bool = False
) -> dict[str, Any]:
    """모델이 범위를 밝힐 수 있게 결과에 붙인다(본인 소유 머신이 없으면 0).

    관리자 범위에서 한 사용자만 본 경우 그 사용자(아이디·표시 이름)와 소유 머신 수를 붙인다."""
    if admin:
        info: dict[str, Any] = {"scope": "organization"}
        if owner is not None:
            info["filtered_owner"] = {
                **_owner_label(store, owner),
                "owned_machines": _owned_machines(store, organization_id, owner),
            }
        return info
    if owner is None:
        return {"scope": "organization"}
    return {"scope": "own", "owned_machines": _owned_machines(store, organization_id, owner)}


def _owner_name(name: Any, email: Any, user_id: Any) -> str:
    """D21: 로그인 표시 이름, 비면 이메일, 그것도 없으면 아이디. 소유자가 없으면 미지정."""
    if not user_id:
        return "(소유자 미지정)"
    return str(name or "").strip() or str(email or "").strip() or str(user_id)


def _owner_label(store: Any, user_id: str) -> dict[str, str]:
    user = store.get_user_by_id(user_id) or {}
    name = _owner_name(user.get("display_name"), user.get("email"), user_id)
    return {"user_id": user_id, "name": name}


def _row_owner(r: dict[str, Any]) -> dict[str, str]:
    uid = str(r.get("owner_user_id") or "")
    return {"user_id": uid, "name": _owner_name(r.get("owner_name"), r.get("owner_email"), uid)}


def resolve_scope(
    store: Any, organization_id: str, actor: str, args: dict[str, Any], scope: str
) -> tuple[str | None, bool]:
    """(조회를 제한할 사용자 아이디, 관리자 범위 여부).

    `own`은 질문한 사용자 본인 아이디로 고정한다(인자로 바꿀 수 없음). `admin`은 조직 전체이며
    `owner`가 오면 이 조직 구성원의 아이디인지 확인한 뒤 그 사용자로 제한한다."""
    owner = authorize(store, organization_id, actor, scope)
    if scope != "admin":
        return owner, False
    wanted = str(args.get("owner") or "").strip()
    if not wanted:
        return None, True
    if not store.get_membership(organization_id, wanted):
        raise ValueError("owner is not a member of this organization")
    return wanted, True


def _int_arg(args: dict[str, Any], key: str, lo: int, hi: int) -> int | None:
    value = args.get(key)
    if value is None or value == "":
        return None
    try:
        n = int(value)
    except (TypeError, ValueError) as e:
        raise ValueError(f"{key} must be an integer") from e
    if not lo <= n <= hi:
        raise ValueError(f"{key} must be between {lo} and {hi}")
    return n


def period(
    args: dict[str, Any],
    *,
    default_days: int,
    max_days: int = MAX_DAYS,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> dict[str, str]:
    """조회 기간 [from, to)를 UTC ISO로 만든다. tz=None이면 서버 현지 시간대."""
    now = now or datetime.now(UTC)
    local_now = now.astimezone(tz)
    offset = _int_arg(args, "day_offset", 0, max_days)
    if offset is not None:
        start = (local_now - timedelta(days=offset)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end = start + timedelta(days=1)
        label = start.strftime("%Y-%m-%d")
    else:
        days = _int_arg(args, "last_days", 1, max_days) or default_days
        start, end = local_now - timedelta(days=days), local_now
        label = f"최근 {days}일"
    return {
        "from": start.astimezone(UTC).isoformat(),
        "to": end.astimezone(UTC).isoformat(),
        "label": label,
        "now_local": local_now.isoformat(timespec="minutes"),
    }


def _upper(args: dict[str, Any]) -> str:
    """기간 끝 비교 연산자. 하루 단위는 다음 날 0시 미포함, '최근 N일'은 지금 포함.

    지금까지의 기간을 미포함으로 자르면 조회 직전에 기록된 행(시계 해상도상 같은 시각)이
    빠질 수 있다."""
    return "<" if _int_arg(args, "day_offset", 0, MAX_USAGE_DAYS) is not None else "<="


def _limit(args: dict[str, Any], default: int = 10) -> int:
    return _int_arg(args, "limit", 1, MAX_ROWS) or default


def _client_like(args: dict[str, Any]) -> str:
    """수집 도구 이름 앞부분 필터(예: claude → claude-code·claude-desktop)."""
    raw = str(args.get("client") or "").strip().lower()
    if not raw:
        return ""
    safe = "".join(ch for ch in raw if ch.isalnum() or ch in "-_")[:40]
    return f"{safe}%" if safe else ""


def _title(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= TITLE_LIMIT else text[: TITLE_LIMIT - 1] + "…"


def _rows(store: Any, sql: str, params: list[Any]) -> list[dict[str, Any]]:
    with store.tx() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


# ---- 세션 ----

# 챗봇 자신과 호스트 수집기 행 제외(세션·실행 공통, s·a 별칭 기준).
_HOST_WHERE = (
    "a.client_name NOT LIKE ?",
    "a.client_name<>?",
    "COALESCE(s.external_session_id, '') NOT LIKE ?",
)
_HOST_PARAMS = (_RUNTIME_CLIENT_LIKE, _HOST_CLIENT, _HOST_SESSION_LIKE)

_SESSION_FROM = (
    " FROM agent_sessions s"
    " JOIN agents a ON a.id=s.agent_id AND a.organization_id=s.organization_id"
    " LEFT JOIN machines m ON m.id=a.machine_id AND m.organization_id=s.organization_id"
    " LEFT JOIN users u ON u.id=m.owner_user_id"
)


def list_sessions(
    store: Any, organization_id: str, actor: str, args: dict[str, Any], *, scope: str
) -> dict[str, Any]:
    """기간 동안 활동한 에이전트 세션 — 제목·수집 도구·머신·시작/종료·실행 수(관리자는 소유자도)."""
    owner, admin = resolve_scope(store, organization_id, actor, args, scope)
    win = period(args, default_days=7)
    where = [
        "s.organization_id=?",
        *_HOST_WHERE,
        f"COALESCE(s.started_at, s.created_at) {_upper(args)} ?",
        "COALESCE(s.ended_at, s.updated_at) >= ?",
    ]
    params: list[Any] = [organization_id, *_HOST_PARAMS, win["to"], win["from"]]
    if owner is not None:
        where.append("m.owner_user_id=?")
        params.append(owner)
    client = _client_like(args)
    if client:
        where.append("LOWER(a.client_name) LIKE ?")
        params.append(client)
    status = str(args.get("status") or "").strip()
    if status == "active":
        where.append("s.ended_at IS NULL")
    elif status == "ended":
        where.append("s.ended_at IS NOT NULL")
    keyword = str(args.get("title_contains") or "").strip()[:100]
    if keyword:
        where.append("LOWER(s.title) LIKE ?")
        params.append("%" + keyword.lower().replace("%", "").replace("_", "") + "%")
    cond = " WHERE " + " AND ".join(where)
    limit = _limit(args)
    total = _rows(store, "SELECT COUNT(*) AS n" + _SESSION_FROM + cond, params)[0]["n"]
    rows = _rows(
        store,
        # 조건절은 고정 SQL 조각만 이어 붙이고 값은 전부 바인딩한다.
        "SELECT s.id, s.title, s.started_at, s.ended_at, s.updated_at,"  # noqa: S608
        " a.client_name, m.name AS machine_name,"
        " m.owner_user_id, u.display_name AS owner_name, u.email AS owner_email,"
        " (SELECT COUNT(*) FROM runs r WHERE r.organization_id=s.organization_id"
        " AND r.session_id=s.id) AS run_count"
        + _SESSION_FROM
        + cond
        + " ORDER BY COALESCE(s.ended_at, s.updated_at) DESC, s.id DESC LIMIT ?",
        [*params, limit],
    )
    return {
        "period": win,
        **_scope_info(store, organization_id, owner, admin=admin),
        "total": int(total or 0),
        "shown": len(rows),
        "sessions": [
            {
                "session_id": r["id"],
                "title": _title(r.get("title")) or "(제목 없음)",
                "client": r.get("client_name") or "",
                "machine": r.get("machine_name") or "",
                "status": "ended" if r.get("ended_at") else "active",
                "started_at": r.get("started_at"),
                "ended_at": r.get("ended_at"),
                "last_activity_at": r.get("updated_at"),
                "run_count": int(r.get("run_count") or 0),
                **({"owner": _row_owner(r)} if admin else {}),
            }
            for r in rows
        ],
    }


# ---- 실행 ----

_RUN_FROM = (
    " FROM runs r"
    " JOIN agent_sessions s ON s.id=r.session_id AND s.organization_id=r.organization_id"
    " JOIN agents a ON a.id=s.agent_id AND a.organization_id=r.organization_id"
    " LEFT JOIN machines m ON m.id=a.machine_id AND m.organization_id=r.organization_id"
    " LEFT JOIN users u ON u.id=m.owner_user_id"
)
_RUN_TIME = "COALESCE(r.last_observed_at, r.updated_at, r.created_at)"


def _sql_in(values: tuple[str, ...]) -> str:
    """코드 상수(상태 이름)만 SQL 목록 리터럴로 만든다. 사용자 입력은 넣지 않는다."""
    if not all(v.replace("_", "").isalnum() for v in values):
        raise ValueError("status constants must be identifiers")
    return ",".join(f"'{v}'" for v in values)


# 대시보드 작업 표(WorkTable.toWorkRow)와 정체 큐(GET /runs?stale=1)와 같은 판정.
_ENDED = (
    f"(r.status IN ({_sql_in(TERMINAL_RUN_STATUSES)})"
    " OR (s.ended_at IS NOT NULL AND s.ended_at<>''))"
)
_WORKING = f"r.status IN ({_sql_in(WORKING_RUN_STATUSES)})"
_STALE = (  # 바인딩 1개: 무활동 기준 시각
    f"(NOT {_ENDED} AND r.status IN ({_sql_in(STALE_RUN_STATUSES)})"
    " AND COALESCE(NULLIF(r.last_observed_at,''), r.updated_at) < ?)"
)
_STATE_WHERE = {
    "ended": _ENDED,
    "working": f"(NOT {_ENDED} AND {_WORKING})",
    "waiting": f"(NOT {_ENDED} AND NOT {_WORKING})",
    "stale": _STALE,
}


def _run_state(status: str, ended: bool) -> str:
    if ended:
        return "ended"
    return "working" if status in WORKING_RUN_STATUSES else "waiting"


def list_runs(
    store: Any,
    organization_id: str,
    actor: str,
    args: dict[str, Any],
    *,
    scope: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """실행 상태 건수(대시보드 기준)와 최근 실행 목록(모델·세션 제목·머신).

    기간은 마지막 관측 시각 기준이다. `state`가 working·waiting·stale이고 기간을 주지 않으면
    현재 상태를 묻는 것으로 보고 기간을 적용하지 않는다(대시보드 '작업 중'과 같은 범위)."""
    owner, admin = resolve_scope(store, organization_id, actor, args, scope)
    now = now or datetime.now(UTC)
    state = str(args.get("state") or "").strip()
    if state and state not in RUN_STATES:
        raise ValueError("unknown state")
    status = str(args.get("status") or "").strip()
    if status and status not in RUN_STATUSES:
        raise ValueError("unknown status")
    current = state in ("working", "waiting", "stale") and all(
        args.get(k) in (None, "") for k in ("day_offset", "last_days")
    )
    win = period(args, default_days=1, now=now)
    if current:
        win = {"label": "현재 상태(기간 미적용)", "now_local": win["now_local"]}
    stale_before = (now - timedelta(minutes=STALE_RUN_INACTIVE_MINUTES)).isoformat()

    where = [
        "r.organization_id=?",
        "COALESCE(r.origin, '')<>'runtime'",
        *_HOST_WHERE,
        "COALESCE(r.response_model, '')<>?",
        "COALESCE(r.requested_model, '')<>?",
    ]
    params: list[Any] = [organization_id, *_HOST_PARAMS, _REVIEW_MODEL, _REVIEW_MODEL]
    if not current:
        where += [f"{_RUN_TIME} >= ?", f"{_RUN_TIME} {_upper(args)} ?"]
        params += [win["from"], win["to"]]
    if owner is not None:
        where.append("m.owner_user_id=?")
        params.append(owner)
    client = _client_like(args)
    if client:
        where.append("LOWER(a.client_name) LIKE ?")
        params.append(client)
    cond = " WHERE " + " AND ".join(where)

    status_counts: dict[str, int] = {}
    state_counts = {"working": 0, "waiting": 0, "ended": 0}
    stale_count = 0
    flag_cols = (
        f" CASE WHEN {_ENDED} THEN 1 ELSE 0 END AS ended,"
        f" CASE WHEN {_STALE} THEN 1 ELSE 0 END AS stale"
    )
    # GROUP BY는 열 순번으로 — 바인딩이 든 식을 다시 쓰면 PostgreSQL이 다른 식으로 본다.
    for r in _rows(
        store,
        "SELECT r.status AS status," + flag_cols + ", COUNT(*) AS n"
        + _RUN_FROM + cond + " GROUP BY 1, 2, 3",
        [stale_before, *params],
    ):  # fmt: skip
        n, raw = int(r["n"]), str(r["status"])
        status_counts[raw] = status_counts.get(raw, 0) + n
        state_counts[_run_state(raw, bool(r["ended"]))] += n
        stale_count += n if r["stale"] else 0

    list_cond, list_params = cond, list(params)
    if state:
        list_cond += " AND " + _STATE_WHERE[state]
        list_params += [stale_before] if state == "stale" else []
    if status:
        list_cond += " AND r.status=?"
        list_params.append(status)
    rows = _rows(
        store,
        "SELECT r.id, r.status, r.requested_model, r.response_model,"
        f" {_RUN_TIME} AS observed_at, s.title AS session_title,"
        f" CASE WHEN {_ENDED} THEN 1 ELSE 0 END AS ended,"
        f" CASE WHEN {_STALE} THEN 1 ELSE 0 END AS stale,"
        " a.client_name, m.name AS machine_name,"
        " m.owner_user_id, u.display_name AS owner_name, u.email AS owner_email"
        + _RUN_FROM
        + list_cond
        + f" ORDER BY {_RUN_TIME} DESC, r.id DESC LIMIT ?",
        [stale_before, *list_params, _limit(args)],
    )
    return {
        "period": win,
        **_scope_info(store, organization_id, owner, admin=admin),
        "state_counts": state_counts,
        "stale_count": stale_count,
        "status_counts": status_counts,
        "total": sum(status_counts.values()),
        "filtered_state": state or None,
        "filtered_status": status or None,
        "shown": len(rows),
        "runs": [
            {
                "run_id": r["id"],
                "state": _run_state(str(r.get("status") or ""), bool(r.get("ended"))),
                "stale": bool(r.get("stale")),
                "status": r.get("status"),
                "model": r.get("response_model") or r.get("requested_model") or "",
                "session_title": _title(r.get("session_title")) or "(제목 없음)",
                "client": r.get("client_name") or "",
                "machine": r.get("machine_name") or "",
                "observed_at": r.get("observed_at"),
                **({"owner": _row_owner(r)} if admin else {}),
            }
            for r in rows
        ],
        "note": "state_counts는 대시보드 '작업 중(working)·대기(waiting)·종료(ended)'와 같은 "
        "기준이다. status는 수집기가 기록한 원래 값이라 세션이 끝난 실행도 running으로 남을 "
        f"수 있다. stale은 작업 중·대기 가운데 {STALE_RUN_INACTIVE_MINUTES}분 넘게 활동이 "
        "없는 실행(정체)이다.",
    }


# ---- 사용량 ----


def _decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _tokens(bucket: dict[str, Any]) -> int | None:
    """입력+출력. cached는 입력의 부분집합이라 더하지 않는다(대시보드와 같은 규칙)."""
    parts = [bucket[k] for k in ("input_tokens", "output_tokens") if bucket[k] is not None]
    return sum(parts) if parts else bucket["cached_tokens"]


def usage_summary(
    store: Any, organization_id: str, actor: str, args: dict[str, Any], *, scope: str
) -> dict[str, Any]:
    """기간 토큰 사용량·예상 비용 — 합계와 모델·수집 도구별(관리자는 사용자별도) 상위 5개.

    대시보드 `/usage/summary`와 같은 규칙: 미수집 토큰은 0이 아니라 제외, 비용은 기록값이
    없으면 가격표로 추정(USD). 실제 청구액과 다를 수 있다."""
    owner, admin = resolve_scope(store, organization_id, actor, args, scope)
    win = period(args, default_days=1, max_days=MAX_USAGE_DAYS)
    rows = [
        r
        for r in store.list_usage_since(organization_id, win["from"])
        if (
            str(r.get("created_at") or "") < win["to"]
            if _upper(args) == "<"
            else str(r.get("created_at") or "") <= win["to"]
        )
    ]
    run_owner: dict[str, dict[str, str]] = {}
    if admin:  # 사용자별 집계 — run을 관측한 머신의 소유자 기준
        run_owner = {
            str(r["id"]): _row_owner(r)
            for r in _rows(
                store,
                "SELECT r.id, m.owner_user_id, u.display_name AS owner_name, u.email AS owner_email"
                + _RUN_FROM
                + " WHERE r.organization_id=?",
                [organization_id],
            )
        }
    if owner is not None:  # 해당 사용자 소유 머신에서 관측된 run의 사용량만
        owned = {
            str(r["id"])
            for r in _rows(
                store,
                "SELECT r.id" + _RUN_FROM + " WHERE r.organization_id=? AND m.owner_user_id=?",
                [organization_id, owner],
            )
        }
        rows = [r for r in rows if str(r.get("run_id") or "") in owned]
    try:
        from ...services.usage_hud.models import TokenUsage as _TokenUsage
        from ...services.usage_hud.pricing import load_price_table

        prices: Any = load_price_table(store)
        token_usage: Any = _TokenUsage
    except Exception:
        prices, token_usage = None, None  # 가격표가 없으면 기록값만 합산

    def bucket() -> dict[str, Any]:
        return {"records": 0, "input_tokens": None, "output_tokens": None, "cached_tokens": None,
                "cost": {}}  # fmt: skip

    total = bucket()
    by_model: dict[str, dict[str, Any]] = {}
    by_client: dict[str, dict[str, Any]] = {}
    by_owner: dict[str, dict[str, Any]] = {}
    owner_names: dict[str, str] = {}
    missing_cost = 0
    for r in rows:
        model = str(r.get("model_key") or "") or "(미확인)"
        client = str(r.get("provider_key") or "") or "(미확인)"
        cost = _decimal(r.get("estimated_cost"))
        currency = str(r.get("currency") or "")
        if cost is None and prices is not None and token_usage is not None and r.get("model_key"):
            cached = int(r.get("cached_tokens") or 0)
            est = prices.cost(
                token_usage(
                    input=max(0, int(r.get("input_tokens") or 0) - cached),
                    output=int(r.get("output_tokens") or 0),
                    cache_read=cached,
                ),
                str(r.get("model_key")),
            )
            if est is not None:
                cost, currency = Decimal(str(est)), "USD"
        if cost is None:
            missing_cost += 1
        groups = [by_model.setdefault(model, bucket()), by_client.setdefault(client, bucket())]
        if admin:
            who = run_owner.get(str(r.get("run_id") or ""), _UNOWNED)
            owner_names[who["user_id"]] = who["name"]
            groups.append(by_owner.setdefault(who["user_id"], bucket()))
        for b in (total, *groups):
            b["records"] += 1
            for k in ("input_tokens", "output_tokens", "cached_tokens"):
                if r.get(k) is not None:
                    b[k] = (b[k] or 0) + int(r[k])
            if cost is not None:
                b["cost"][currency] = b["cost"].get(currency, Decimal(0)) + cost

    def out(name: str, b: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": name,
            "records": b["records"],
            "total_tokens": _tokens(b),
            "input_tokens": b["input_tokens"],
            "output_tokens": b["output_tokens"],
            "cached_tokens": b["cached_tokens"],
            "estimated_cost": {k: f"{v:.4f}" for k, v in b["cost"].items()},
        }

    def top(groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        ranked = sorted(groups.items(), key=lambda kv: -(_tokens(kv[1]) or 0))
        return [out(k, v) for k, v in ranked[:5]]

    owners_out = [
        {**out(owner_names.get(uid, uid), b), "user_id": uid}
        for uid, b in sorted(by_owner.items(), key=lambda kv: -(_tokens(kv[1]) or 0))[:5]
    ]
    return {
        "period": win,
        **_scope_info(store, organization_id, owner, admin=admin),
        "totals": out("total", total),
        "by_model": top(by_model),
        "by_client": top(by_client),
        **({"by_owner": owners_out} if admin else {}),
        "records_without_cost": missing_cost,
        "note": "비용은 기록값과 가격표 추정값의 합이며 실제 청구액과 다를 수 있다.",
    }


# ---- 조직 구성원(관리자) ----


def list_members(
    store: Any, organization_id: str, actor: str, args: dict[str, Any], *, scope: str
) -> dict[str, Any]:
    """조직 구성원 — 사용자 아이디·표시 이름·이메일·역할·상태·소유 머신 수(operator 전용).

    관리자가 이름이나 이메일로 사람을 물으면 이 결과에서 아이디를 찾아 다른 관리자 도구의
    `owner`로 넘긴다. 이름은 겹치거나 바뀔 수 있어 식별에 쓰지 않는다."""
    if scope != "admin":
        raise ValueError("unknown scope")
    authorize(store, organization_id, actor, "admin")
    keyword = str(args.get("query") or "").strip().lower()[:100]
    role = str(args.get("role") or "").strip()
    rows = _rows(
        store,
        "SELECT mb.user_id, mb.role, mb.status, u.display_name, u.email,"
        " (SELECT COUNT(*) FROM machines mm WHERE mm.organization_id=mb.organization_id"
        " AND mm.owner_user_id=mb.user_id) AS owned_machines"
        " FROM memberships mb LEFT JOIN users u ON u.id=mb.user_id"
        " WHERE mb.organization_id=? ORDER BY u.display_name, mb.user_id",
        [organization_id],
    )
    members: list[dict[str, Any]] = [
        {
            "user_id": str(r["user_id"]),
            "name": _owner_name(r.get("display_name"), r.get("email"), r["user_id"]),
            "email": str(r.get("email") or ""),
            "role": str(r.get("role") or ""),
            "status": str(r.get("status") or ""),
            "owned_machines": int(r.get("owned_machines") or 0),
        }
        for r in rows
    ]
    if keyword:
        members = [
            m
            for m in members
            if keyword in str(m["name"]).lower() or keyword in str(m["email"]).lower()
        ]
    if role:
        members = [m for m in members if m["role"] == role]
    limit = _limit(args, default=MAX_ROWS)
    return {
        "scope": "organization",
        "total": len(members),
        "shown": min(len(members), limit),
        "members": members[:limit],
        "note": "user_id를 monitor_*_admin·conversation_search_admin의 owner로 넘긴다. "
        "같은 이름이 여러 명이면 이메일로 구분하고, 구분할 수 없으면 사용자에게 되묻는다.",
    }

