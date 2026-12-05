"""usage_hud 서비스 계층 — spec 011 server API+services.

- ingest_report: connector 보고 배치 검증·upsert·샘플/알림/활동 처리
- build_*_view: GET /usage/hud/* 응답 조립 (forecast/sparkline/health/
  group/monthly_total/claudeFallback/attachLogSpend 포팅)
- prefs: usage_prefs GET/PUT 헬퍼

모든 조회는 org 스코프. 토큰·자격증명·로그 원문은 다루지 않는다 —
집계 숫자만 저장·응답한다.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from . import alerts as alerts_mod
from . import catalog as cat
from . import devstats as devstats_mod
from . import events_export as events_mod
from .accounts import account_to_api, screen_merge
from .forecast import ForecastSample, make_forecast
from .models import (
    AccountInfo,
    AlertMemory,
    AlertSettings,
    DevCounts,
    ProviderInfo,
    ProviderSnapshot,
    ProviderState,
    QuotaReading,
    TokenUsage,
    UsageWindow,
    _dt,
    _loads,
    _num,
)
from .ordering import ProviderFamilies, RowOrdering, SparklineSeries
from .pricing import PRICE_TABLE_KEY, load_price_table
from .statusfeeds import health_for_provider

logger = logging.getLogger("agentcenter.usage_hud.service")

# ---- 상수 ----

_SNAPSHOT_STATES = frozenset({"loading", "ok", "idle", "unavailable", "error"})
_MEASURE_KINDS = frozenset({"quota", "balance", "meter"})
_BODY_MAX_BYTES = 256 * 1024
_SPARK_DAYS = 14
_SPARK_HOURS = 24 * _SPARK_DAYS
_FORECAST_SAMPLE_HOURS = 8  # lookback 최대 6h + 여유
_LAST_KNOWN_WINDOW_SECONDS = 600
_CLAUDE_WAIT_PREFIXES = ("token-refresh-waiting", "토큰 갱신 대기")
_ACTIVITY_KIND = "activity"
_LOG_SOURCES = ("claude", "codex", "gemini", "cline", "roo")

_TRANSIENT_ERROR = re.compile(r"^(HTTP 429|HTTP 5\d\d)\b")


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _day_key(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%d")


def _today() -> str:
    return _day_key(_now())


def _money(v: float, currency: str) -> str:
    """Fmt.money 포팅 — "$20" / "₩290,000" / "EUR 12.50"."""
    cur = (currency or "USD").upper()
    if cur == "KRW":
        return f"₩{int(round(v)):,}"
    if cur == "USD":
        if v == int(v):
            return f"${int(v)}"
        return f"${v:,.2f}"
    if v == int(v):
        return f"{cur} {int(v):,}"
    return f"{cur} {v:,.2f}"


# =====================================================================
# windows_json 코덱 — {"windows": [...], "stale_note": str|null} 래퍼.
# (data-model의 windows_json은 UsageWindow[]이지만 stale_note 컬럼이
# 없어 래퍼로 함께 저장한다 — 리더는 list/dict 양쪽을 받는다.)
# =====================================================================


def encode_windows(windows: list[UsageWindow], stale_note: str | None = None) -> dict[str, Any]:
    return {
        "windows": [w.to_dict() for w in windows],
        "stale_note": stale_note,
    }


def decode_snapshot(row: dict[str, Any]) -> tuple[list[UsageWindow], str | None]:
    """snapshot 행 → (UsageWindow 목록, stale_note)."""
    raw = _loads(row.get("windows_json"), [])
    stale: str | None = None
    if isinstance(raw, dict):
        stale = raw.get("stale_note") if isinstance(raw.get("stale_note"), str) else None
        raw = raw.get("windows") or []
    if not isinstance(raw, list):
        return [], stale
    windows = [w for w in (UsageWindow.from_dict(x) for x in raw) if w is not None]
    return windows, stale


def _snapshot_state(row: dict[str, Any]) -> ProviderState:
    kind = str(row.get("state") or "loading")
    message = str(row.get("state_message") or "")
    plan = row.get("plan") if isinstance(row.get("plan"), str) else None
    windows, _stale = decode_snapshot(row)
    if kind == "ok":
        return ProviderState.ok(windows, plan)
    if kind == "idle":
        return ProviderState.idle(message, plan)
    if kind == "unavailable":
        return ProviderState.unavailable(message)
    if kind == "error":
        return ProviderState.error(message)
    return ProviderState.loading()


def _snapshot_obj(row: dict[str, Any]) -> ProviderSnapshot:
    """snapshot 행 → ProviderSnapshot (info는 instance로 lookup)."""
    instance = str(row.get("provider_instance") or "")
    cinfo = cat.provider_info(instance)
    info = ProviderInfo(
        id=cinfo.id, name=cinfo.name, monogram=cinfo.monogram, color_hex=cinfo.color_hex
    )
    snap = ProviderSnapshot(
        info=info,
        state=_snapshot_state(row),
        updated_at=_dt(row.get("updated_at")),
        stale_note=None,
    )
    _windows, stale = decode_snapshot(row)
    snap.stale_note = stale
    return snap


def _effective_used(w: UsageWindow) -> float:
    """윈도우 표시용 used% — balance/meter는 measure에서 재계산."""
    m = w.measure
    if m.kind == "balance" and m.total is not None and m.total > 0:
        left = m.left or 0.0
        return min(100.0, max(0.0, (m.total - left) / m.total * 100))
    if m.kind == "meter":
        return 0.0
    return w.used_percent


# =====================================================================
# ingest — POST /connectors/self/usage/report
# =====================================================================


def _err(errors: list[str], msg: str) -> None:
    errors.append(msg)


def _v_str(v: Any, *, field: str, errors: list[str], required: bool = False) -> str | None:
    if v is None:
        if required:
            _err(errors, f"{field} is required")
        return None
    if not isinstance(v, str):
        _err(errors, f"{field} must be a string")
        return None
    s = v.strip()
    if required and not s:
        _err(errors, f"{field} must not be empty")
        return None
    return s or None


def _v_num(v: Any, *, field: str, errors: list[str], required: bool = False) -> float | None:
    if v is None:
        if required:
            _err(errors, f"{field} is required")
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        _err(errors, f"{field} must be a number")
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        _err(errors, f"{field} must be a number")
        return None
    # NaN/inf는 이후 JSON 직렬화·비교를 깨뜨린다 — 저장 전에 거부.
    if not math.isfinite(n):
        _err(errors, f"{field} must be a finite number")
        return None
    return n


# SQLite INTEGER 상한(2^63-1)보다 충분히 작은 토큰 상한 —
# 초과값은 DB 변환 시 500이 아니라 422로 거부한다.
_INT_MAX = 2**62


def _v_int(v: Any, *, field: str, errors: list[str]) -> int | None:
    """토큰 카운트 — 0..2**62 정수만 허용. None 반환은 호출부가 섹션 오류로 처리."""
    if v is None:
        return 0
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        _err(errors, f"{field} must be an integer")
        return None
    if isinstance(v, float) and not v.is_integer():
        _err(errors, f"{field} must be an integer")
        return None
    n = int(v)
    if n < 0 or n > _INT_MAX:
        _err(errors, f"{field} out of range")
        return None
    return n


def _v_bool(v: Any, *, field: str, errors: list[str], default: bool = True) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    _err(errors, f"{field} must be a boolean")
    return default


def _clean_window(raw: Any, *, idx: int, errors: list[str]) -> dict[str, Any] | None:
    """snapshots[].windows[] 1개 검증 → 정규화 dict."""
    f = f"windows[{idx}]"
    if not isinstance(raw, dict):
        _err(errors, f"{f} must be an object")
        return None
    label = _v_str(raw.get("label"), field=f"{f}.label", errors=errors, required=True)
    if label is None:
        return None
    kind = raw.get("kind")
    measure_raw = raw.get("measure")
    if measure_raw is None:
        # 계약상 kind는 measure kind — measure 객체가 없으면 kind만으로 복원.
        measure_raw = {"kind": kind if kind in _MEASURE_KINDS else "quota"}
    if not isinstance(measure_raw, dict):
        _err(errors, f"{f}.measure must be an object")
        return None
    mkind = str(measure_raw.get("kind") or kind or "quota")
    if mkind not in _MEASURE_KINDS:
        _err(errors, f"{f}.measure.kind must be one of {sorted(_MEASURE_KINDS)}")
        return None

    # balance/meter의 수치는 measure 안 또는 윈도우 최상위에 올 수 있다 —
    # measure 우선, 없으면 윈도우 레벨 필드를 병합한다.
    def field(name: str) -> Any:
        v = measure_raw.get(name)
        return raw.get(name) if v is None else v

    measure: dict[str, Any] = {"kind": mkind}
    if mkind == "balance":
        left = _v_num(field("left"), field=f"{f}.measure.left", errors=errors, required=True)
        if left is None:
            return None
        measure["left"] = left
        total = _v_num(field("total"), field=f"{f}.measure.total", errors=errors)
        if total is not None:
            measure["total"] = total
        measure["unit"] = str(field("unit") or "")
    elif mkind == "meter":
        used = _v_num(field("used"), field=f"{f}.measure.used", errors=errors, required=True)
        if used is None:
            return None
        measure["used"] = used
        measure["unit"] = str(field("unit") or "")

    used_percent = _v_num(
        raw.get("used_percent"), field=f"{f}.used_percent", errors=errors, required=True
    )
    if used_percent is None:
        return None
    resets_at = raw.get("resets_at")
    if resets_at is not None and not isinstance(resets_at, str):
        _err(errors, f"{f}.resets_at must be a string or null")
        return None
    window_seconds = _v_num(raw.get("window_seconds"), field=f"{f}.window_seconds", errors=errors)
    tags_raw = raw.get("tags")
    tags: list[str] = []
    if tags_raw is not None:
        if not isinstance(tags_raw, list):
            _err(errors, f"{f}.tags must be an array")
            return None
        tags = [str(t) for t in tags_raw]
    detail = raw.get("detail")
    return {
        "label": label,
        "used_percent": used_percent,
        "resets_at": resets_at,
        "window_seconds": window_seconds,
        "active_session": _v_bool(
            raw.get("active_session"), field=f"{f}.active_session", errors=errors
        ),
        "measure": measure,
        "detail": detail if isinstance(detail, str) else None,
        "tags": tags,
    }


def _clean_snapshot(raw: Any, *, idx: int, errors: list[str]) -> dict[str, Any] | None:
    f = f"snapshots[{idx}]"
    if not isinstance(raw, dict):
        _err(errors, f"{f} must be an object")
        return None
    instance = _v_str(raw.get("instance"), field=f"{f}.instance", errors=errors, required=True)
    if instance is None:
        return None
    provider = _v_str(raw.get("provider"), field=f"{f}.provider", errors=errors)
    state = raw.get("state")
    if not isinstance(state, str) or state not in _SNAPSHOT_STATES:
        _err(errors, f"{f}.state must be one of {sorted(_SNAPSHOT_STATES)}")
        return None
    state_message = raw.get("state_message")
    if state_message is not None and not isinstance(state_message, str):
        _err(errors, f"{f}.state_message must be a string or null")
        return None
    plan = raw.get("plan")
    if plan is not None and not isinstance(plan, str):
        _err(errors, f"{f}.plan must be a string or null")
        return None
    stale_note = raw.get("stale_note")
    if stale_note is not None and not isinstance(stale_note, str):
        _err(errors, f"{f}.stale_note must be a string or null")
        return None
    windows_raw = raw.get("windows")
    windows: list[dict[str, Any]] = []
    if windows_raw is not None:
        if not isinstance(windows_raw, list):
            _err(errors, f"{f}.windows must be an array")
            return None
        if len(windows_raw) > _MAX_WINDOWS_PER_SNAPSHOT:
            _err(errors, f"{f}.windows exceeds {_MAX_WINDOWS_PER_SNAPSHOT}")
            return None
        for wi, w in enumerate(windows_raw):
            cw = _clean_window(w, idx=wi, errors=errors)
            if cw is not None:
                windows.append(cw)
            else:
                return None
    updated_at = raw.get("updated_at")
    if updated_at is not None and not isinstance(updated_at, str):
        _err(errors, f"{f}.updated_at must be a string or null")
        return None
    return {
        "instance": instance,
        "provider": provider or cat.base_id(instance),
        "state": state,
        "state_message": state_message,
        "plan": plan,
        "windows": windows,
        "stale_note": stale_note,
        "updated_at": updated_at if isinstance(updated_at, str) else None,
    }


def _clean_token_daily(raw: Any, *, idx: int, errors: list[str]) -> dict[str, Any] | None:
    f = f"token_daily[{idx}]"
    if not isinstance(raw, dict):
        _err(errors, f"{f} must be an object")
        return None
    day = _v_str(raw.get("day"), field=f"{f}.day", errors=errors, required=True)
    if day is None:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        _err(errors, f"{f}.day must be yyyy-MM-dd")
        return None
    source = _v_str(raw.get("source"), field=f"{f}.source", errors=errors, required=True)
    model = _v_str(raw.get("model"), field=f"{f}.model", errors=errors, required=True)
    if source is None or model is None:
        return None
    logged = raw.get("logged_cost")
    if logged is not None and not isinstance(logged, str):
        _err(errors, f"{f}.logged_cost must be a string or null")
        return None
    ints: dict[str, int] = {}
    for key in ("input", "output", "cache_read", "cache_write"):
        n = _v_int(raw.get(key), field=f"{f}.{key}", errors=errors)
        if n is None:
            return None
        ints[key] = n
    return {
        "day": day,
        "source": source,
        "model": model,
        "input_tokens": ints["input"],
        "output_tokens": ints["output"],
        "cache_read_tokens": ints["cache_read"],
        "cache_write_tokens": ints["cache_write"],
        "logged_cost": logged,
    }


# 계약(accounts[].account)은 snake_case, AccountInfo.from_dict는
# camelCase(alerts.json 정본)를 읽는다 — ingest 경계에서 정규화한다.
_ACCOUNT_SNAKE_TO_CAMEL = {
    "monthly_price": "monthlyPrice",
    "plan_note": "planNote",
    "price_note": "priceNote",
    "next_bill": "nextBill",
    "bill_note": "billNote",
    "credits_note": "creditsNote",
    "from_screen": "fromScreen",
    "plan_overridden": "planOverridden",
    "screen_source": "screenSource",
    "screen_checked_at": "screenCheckedAt",
    "stale_reasons": "staleReasons",
}


def _account_camel(account: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in account.items():
        out[_ACCOUNT_SNAKE_TO_CAMEL.get(str(k), str(k))] = v
    return out


def _clean_account(raw: Any, *, idx: int, errors: list[str]) -> dict[str, Any] | None:
    f = f"accounts[{idx}]"
    if not isinstance(raw, dict):
        _err(errors, f"{f} must be an object")
        return None
    instance = _v_str(raw.get("instance"), field=f"{f}.instance", errors=errors, required=True)
    if instance is None:
        return None
    account = raw.get("account")
    if not isinstance(account, dict):
        _err(errors, f"{f}.account must be an object")
        return None
    info = AccountInfo.from_dict(_account_camel(account))
    if info is None:
        _err(errors, f"{f}.account is not a valid AccountInfo")
        return None
    return {"instance": instance, "account": info.to_dict()}


# 섹션별 항목 상한 — 256KB 본문 안에서도 DB 행·쿼리 수가 폭증하지 않게.
_MAX_SNAPSHOTS = 256
_MAX_WINDOWS_PER_SNAPSHOT = 64
_MAX_TOKEN_DAILY = 5000
_MAX_ACCOUNTS = 256
_MAX_SCREEN_PROVIDERS = 256
_MAX_CREDITS = 100
_MAX_MAP_KEYS = 256

# billing_screens[].* — screen_merge가 읽는 키만 저장한다.
# 그 외 키(api_key 등)는 저장하지 않고 버린다(비밀값 비보관 원칙).
_SCREEN_READING_KEYS = frozenset(
    {
        "checkedAt",
        "checked_at",
        "override",
        "plan",
        "monthlyPrice",
        "monthly_price",
        "currency",
        "nextBill",
        "next_bill",
        "credits",
        "source",
    }
)
_SCREEN_CREDIT_KEYS = frozenset({"title", "amount", "expires"})

# devstats — DevCounts 필드 + fx/problem(호출부에서 분리)만 저장.
_DEVSTATS_KEYS = frozenset(
    {
        "login",
        "mergedToday",
        "merged7",
        "merged30",
        "openedToday",
        "opened7",
        "opened30",
        "commitsToday",
        "commits7",
        "commits30",
        "mergedWeeks",
        "commitWeeks",
        "localCommits7",
        "localCommits30",
        "localRepos",
        "merged_today",
        "merged_7",
        "merged_30",
        "opened_today",
        "opened_7",
        "opened_30",
        "commits_today",
        "commits_7",
        "commits_30",
        "merged_weeks",
        "commit_weeks",
        "local_commits_7",
        "local_commits_30",
        "local_repos",
    }
)


def _clean_screen_reading(raw: Any) -> dict[str, Any] | None:
    """billing_screens provider 항목 — screen_merge 입력 키만 추출."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for k, v in raw.items():
        key = str(k)
        if key not in _SCREEN_READING_KEYS:
            continue
        if key == "credits":
            if not isinstance(v, list):
                continue
            credits = []
            for c in v[:_MAX_CREDITS]:
                if isinstance(c, dict):
                    credits.append(
                        {
                            ck: c[ck]
                            for ck in _SCREEN_CREDIT_KEYS
                            if ck in c and isinstance(c[ck], (str, int, float))
                        }
                    )
            out["credits"] = credits
            continue
        if isinstance(v, str):
            out[key] = v[:512]
        elif isinstance(v, list) and key == "override":
            out[key] = [str(x)[:128] for x in v[:32] if isinstance(x, str)]
        elif v is None or isinstance(v, (int, float, bool)):
            out[key] = v
    return out


def validate_report(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """보고 페이로드 검증 — (cleaned, section_errors).

    섹션별 독립 검증: 오류가 하나라도 있으면 호출부가 422를 반환하고
    아무것도 저장하지 않는다(strict — 부분 적용 없음)."""
    errors: dict[str, list[str]] = {}
    out: dict[str, Any] = {}

    av = payload.get("agent_version")
    if av is not None and not isinstance(av, str):
        errors.setdefault("agent_version", []).append("must be a string")
    elif isinstance(av, str):
        out["agent_version"] = av[:128]

    detected = payload.get("detected")
    if detected is not None:
        if not isinstance(detected, dict):
            errors.setdefault("detected", []).append("must be an object")
        elif len(detected) > _MAX_MAP_KEYS:
            errors.setdefault("detected", []).append("too many keys")
        else:
            out["detected"] = {
                str(k)[:128]: str(v)[:256]
                for k, v in list(detected.items())[:_MAX_MAP_KEYS]
                if isinstance(v, str)
            }

    overrides = payload.get("provider_overrides_seen")
    if overrides is not None:
        if not isinstance(overrides, dict):
            errors.setdefault("provider_overrides_seen", []).append("must be an object")
        elif len(overrides) > _MAX_MAP_KEYS:
            errors.setdefault("provider_overrides_seen", []).append("too many keys")
        else:
            out["provider_overrides_seen"] = {
                str(k)[:128]: bool(v) for k, v in list(overrides.items())[:_MAX_MAP_KEYS]
            }

    snaps_raw = payload.get("snapshots")
    if snaps_raw is not None:
        if not isinstance(snaps_raw, list):
            errors.setdefault("snapshots", []).append("must be an array")
        elif len(snaps_raw) > _MAX_SNAPSHOTS:
            errors.setdefault("snapshots", []).append(
                f"at most {_MAX_SNAPSHOTS} snapshots per report"
            )
        else:
            cleaned: list[dict[str, Any]] = []
            sec_errors: list[str] = []
            for i, s in enumerate(snaps_raw):
                c = _clean_snapshot(s, idx=i, errors=sec_errors)
                if c is not None:
                    cleaned.append(c)
            if sec_errors:
                errors["snapshots"] = sec_errors
            else:
                out["snapshots"] = cleaned

    td_raw = payload.get("token_daily")
    if td_raw is not None:
        if not isinstance(td_raw, list):
            errors.setdefault("token_daily", []).append("must be an array")
        elif len(td_raw) > _MAX_TOKEN_DAILY:
            errors.setdefault("token_daily", []).append(
                f"at most {_MAX_TOKEN_DAILY} rows per report"
            )
        else:
            cleaned_td: list[dict[str, Any]] = []
            sec_errors = []
            for i, t in enumerate(td_raw):
                c = _clean_token_daily(t, idx=i, errors=sec_errors)
                if c is not None:
                    cleaned_td.append(c)
            if sec_errors:
                errors["token_daily"] = sec_errors
            else:
                out["token_daily"] = cleaned_td

    acc_raw = payload.get("accounts")
    if acc_raw is not None:
        if not isinstance(acc_raw, list):
            errors.setdefault("accounts", []).append("must be an array")
        elif len(acc_raw) > _MAX_ACCOUNTS:
            errors.setdefault("accounts", []).append(f"at most {_MAX_ACCOUNTS} accounts per report")
        else:
            cleaned_acc: list[dict[str, Any]] = []
            sec_errors = []
            for i, a in enumerate(acc_raw):
                c = _clean_account(a, idx=i, errors=sec_errors)
                if c is not None:
                    cleaned_acc.append(c)
            if sec_errors:
                errors["accounts"] = sec_errors
            else:
                out["accounts"] = cleaned_acc

    screens = payload.get("billing_screens")
    if screens is not None:
        if not isinstance(screens, dict):
            errors.setdefault("billing_screens", []).append("must be an object")
        elif len(screens) > _MAX_SCREEN_PROVIDERS:
            errors.setdefault("billing_screens", []).append("too many providers")
        else:
            cleaned_screens: dict[str, Any] = {}
            sec_errors = []
            for k, v in screens.items():
                screen = _clean_screen_reading(v)
                if screen is None:
                    sec_errors.append(f"billing_screens.{k} must be an object")
                    continue
                cleaned_screens[str(k)[:128]] = screen
            if sec_errors:
                errors["billing_screens"] = sec_errors
            else:
                out["billing_screens"] = cleaned_screens

    dev = payload.get("devstats")
    if dev is not None:
        if not isinstance(dev, dict):
            errors.setdefault("devstats", []).append("must be an object")
        elif len(dev) > _MAX_MAP_KEYS * 2:
            errors.setdefault("devstats", []).append("too many keys")
        else:
            # fx/problem은 ingest에서 분리 — 나머지는 DevCounts 키만 통과.
            out["devstats"] = {
                str(k): v
                for k, v in dev.items()
                if str(k) in _DEVSTATS_KEYS and k not in ("fx", "problem")
            }
            fx = dev.get("fx")
            if isinstance(fx, dict):
                rates = fx.get("rates")
                fx_out: dict[str, Any] = {
                    "date": fx.get("date") if isinstance(fx.get("date"), str) else None
                }
                if isinstance(rates, dict):
                    fx_out["rates"] = {
                        str(rk)[:16]: rv
                        for rk, rv in list(rates.items())[:_MAX_MAP_KEYS]
                        if isinstance(rv, (int, float)) and not isinstance(rv, bool)
                    }
                out["devstats"]["fx"] = fx_out
            prob = dev.get("problem")
            if prob is not None:
                out["devstats"]["problem"] = prob if isinstance(prob, str) else ""

    sss = payload.get("service_status_seen")
    if sss is not None and not isinstance(sss, bool):
        errors.setdefault("service_status_seen", []).append("must be a boolean")

    return out, errors


def _is_waiting(message: str) -> bool:
    return any(message.startswith(p) for p in _CLAUDE_WAIT_PREFIXES)


def _is_transient_error(message: str) -> bool:
    return bool(_TRANSIENT_ERROR.match(message.strip()))


def _prev_connected(row: dict[str, Any] | None) -> bool:
    return row is not None and str(row.get("state") or "") in ("ok", "idle")


def _evidence_for(instance: str, provider: str, detected: dict[str, str]) -> str:
    return (
        detected.get(instance)
        or detected.get(provider)
        or detected.get(cat.base_id(instance))
        or ""
    )


def ingest_report(
    store: Any,
    *,
    organization_id: str,
    connector_id: str,
    machine_id: str,
    payload: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """검증된 보고를 원자적으로 저장 — 어느 섹션이든 실패하면 전체 롤백."""
    with store.tx(immediate=True):
        return _ingest_report_tx(
            store,
            organization_id=organization_id,
            connector_id=connector_id,
            machine_id=machine_id,
            payload=payload,
            now=now,
        )


def _ingest_report_tx(
    store: Any,
    *,
    organization_id: str,
    connector_id: str,
    machine_id: str,
    payload: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """검증된 보고를 저장하고 파생 작업(샘플/알림/활동)을 수행.

    반환: {"sections": {name: count}, "alerts": n, "activity": n,
    "kept_last_good": n}."""
    now = now or _now()
    now_iso = now.isoformat()
    detected = payload.get("detected") or {}
    counts: dict[str, int] = {}

    # ---- snapshots (keepLastGoodOnBlip은 upsert 전에 prev와 비교) ----
    prev_rows = store.list_usage_snapshots(organization_id, connector_id=connector_id)
    prev_map = {str(r.get("provider_instance")): r for r in prev_rows}
    new_rows: dict[str, dict[str, Any]] = {}
    kept = 0
    snaps = payload.get("snapshots") or []
    if snaps:
        n = 0
        for s in snaps:
            instance = s["instance"]
            provider = s["provider"]
            state = s["state"]
            message = s.get("state_message") or ""
            prev = prev_map.get(instance)
            # keepLastGoodOnBlip — 429/5xx 블립이면 마지막 정상 스냅샷 유지.
            if state == "error" and _is_transient_error(message) and _prev_connected(prev):
                kept += 1
                new_rows[instance] = prev  # type: ignore[assignment]
                continue
            windows = [w for w in (UsageWindow.from_dict(x) for x in s["windows"]) if w is not None]
            store.upsert_usage_snapshot(
                organization_id,
                connector_id=connector_id,
                provider_instance=instance,
                machine_id=machine_id,
                provider_id=provider,
                state=state,
                state_message=message,
                plan=s.get("plan"),
                windows=encode_windows(windows, s.get("stale_note")),
                detected_evidence=_evidence_for(instance, provider, detected),
                updated_at=s.get("updated_at") or now_iso,
            )
            row = store.get_usage_snapshot(organization_id, connector_id, instance)
            assert row is not None
            new_rows[instance] = row
            n += 1
            # 쿼터 샘플 — gauged 윈도우만, stale_note 있는 스냅샷은 기록 안 함.
            if state == "ok" and not s.get("stale_note"):
                samples = []
                for w in windows:
                    if not w.gauged:
                        continue
                    samples.append(
                        {
                            "window_label": w.label,
                            "sampled_at": now_iso,
                            "used_percent": _effective_used(w),
                            "resets_at": _iso(w.resets_at),
                            "window_seconds": w.window_seconds,
                        }
                    )
                if samples:
                    store.add_quota_samples(organization_id, connector_id, instance, samples)
        counts["snapshots"] = n

    # ---- token_daily ----
    td = payload.get("token_daily") or []
    if td:
        store.upsert_token_daily_rows(
            organization_id,
            connector_id,
            [
                {
                    "day": t["day"],
                    "source": t["source"],
                    "model": t["model"],
                    "input_tokens": t["input_tokens"],
                    "output_tokens": t["output_tokens"],
                    "cache_read_tokens": t["cache_read_tokens"],
                    "cache_write_tokens": t["cache_write_tokens"],
                    "logged_cost": t.get("logged_cost"),
                    "updated_at": now_iso,
                }
                for t in td
            ],
        )
        counts["token_daily"] = len(td)

    # ---- accounts ----
    accs = payload.get("accounts") or []
    if accs:
        for a in accs:
            store.upsert_usage_account(
                organization_id,
                connector_id,
                a["instance"],
                a["account"],
                updated_at=now_iso,
            )
        counts["accounts"] = len(accs)

    # ---- billing_screens ----
    screens = payload.get("billing_screens") or {}
    if screens:
        for pid, reading in screens.items():
            store.upsert_usage_billing_screen(
                organization_id, connector_id, pid, reading, updated_at=now_iso
            )
        counts["billing_screens"] = len(screens)

    # ---- devstats ----
    dev = payload.get("devstats")
    if isinstance(dev, dict):
        fx = dev.get("fx") if isinstance(dev.get("fx"), dict) else None
        problem_raw = dev.get("problem")
        problem = problem_raw if isinstance(problem_raw, str) else ""
        dev_clean = _devstats_camel({k: v for k, v in dev.items() if k not in ("fx", "problem")})
        store.upsert_usage_devstats(
            organization_id,
            connector_id,
            dev_clean,
            fx=fx,
            problem=problem[:256],
            fetched_at=now_iso,
        )
        counts["devstats"] = 1

    # ---- alerts (AlertEngine — connector 단위 메모리) ----
    alerts_fired = _evaluate_alerts(store, organization_id, connector_id, now=now)

    # ---- combat-log narrate (이전 스냅샷 대비) ----
    activity = _narrate(store, organization_id, connector_id, prev_map, new_rows, now=now)

    return {
        "sections": counts,
        "kept_last_good": kept,
        "alerts": alerts_fired,
        "activity": activity,
    }


_DEVSTATS_SNAKE_TO_CAMEL = {
    "merged_today": "mergedToday",
    "merged_7": "merged7",
    "merged_30": "merged30",
    "opened_today": "openedToday",
    "opened_7": "opened7",
    "opened_30": "opened30",
    "commits_today": "commitsToday",
    "commits_7": "commits7",
    "commits_30": "commits30",
    "merged_weeks": "mergedWeeks",
    "commit_weeks": "commitWeeks",
    "local_commits_7": "localCommits7",
    "local_commits_30": "localCommits30",
    "local_repos": "localRepos",
}


def _devstats_camel(dev: dict[str, Any]) -> dict[str, Any]:
    """계약의 snake_case devstats 키 → DevCounts.from_dict가 읽는
    camelCase 정본으로 정규화한다."""
    out: dict[str, Any] = {}
    for k, v in dev.items():
        out[_DEVSTATS_SNAKE_TO_CAMEL.get(str(k), str(k))] = v
    return out


def _merged_accounts_for_connector(
    store: Any, organization_id: str, connector_id: str
) -> list[tuple[str, AccountInfo]]:
    """connector의 accounts + billing_screens 병합 결과."""
    out: list[tuple[str, AccountInfo]] = []
    screens = {
        str(r.get("provider_id") or ""): _loads(r.get("reading_json"), {})
        for r in store.list_usage_billing_screens(organization_id, connector_id=connector_id)
    }
    for row in store.list_usage_accounts(organization_id, connector_id=connector_id):
        info = AccountInfo.from_dict(_loads(row.get("account_json"), {}))
        if info is None:
            continue
        instance = str(row.get("provider_instance") or "")
        if cat.is_retired(instance):
            continue
        reading = screens.get(instance) or screens.get(cat.base_id(instance))
        screen_merge(info, reading)
        out.append((instance, info))
    return out


def _evaluate_alerts(store: Any, organization_id: str, connector_id: str, *, now: datetime) -> int:
    """보고 수신 후 AlertEngine 평가 → usage_alerts insert + memory 저장."""
    rows = store.list_usage_snapshots(organization_id, connector_id=connector_id)
    by_instance = {str(r.get("provider_instance") or ""): r for r in rows}
    readings: list[QuotaReading] = []
    for instance, row in by_instance.items():
        if cat.is_retired(instance):
            continue
        _ws, stale = decode_snapshot(row)
        if stale:
            continue
        name = cat.provider_info(instance).name
        for w in _ws:
            if not w.gauged:
                continue
            readings.append(
                QuotaReading(
                    provider=instance,
                    provider_name=name,
                    window=w.label,
                    used=_effective_used(w),
                    resets_at=w.resets_at,
                )
            )

    accounts = _merged_accounts_for_connector(store, organization_id, connector_id)
    bills = alerts_mod.billing_readings(
        accounts, provider_name=lambda i: cat.provider_info(i).name, now=now
    )

    mem_row = store.get_usage_alert_memory(organization_id, connector_id)
    memory = AlertMemory.from_dict(_loads(mem_row.get("memory_json"), {}) if mem_row else {})
    # alert_settings는 org+user prefs — 서버 평가는 기본값 사용(편차 기록).
    fired = alerts_mod.evaluate(readings, bills, AlertSettings(), memory, now=now)
    for a in fired:
        provider_instance, window_label = _alert_subject(a, readings, bills)
        store.insert_usage_alert(
            organization_id,
            kind=alerts_mod.db_kind(a.kind),
            connector_id=connector_id,
            provider_instance=provider_instance,
            window_label=window_label,
            title=a.title,
            body=a.body,
            fired_at=now.isoformat(),
        )
    store.upsert_usage_alert_memory(
        organization_id, connector_id, memory.to_dict(), updated_at=now.isoformat()
    )
    return len(fired)


def _alert_subject(alert: Any, readings: list[QuotaReading], bills: list[Any]) -> tuple[str, str]:
    """UsageAlert.key에서 provider/window를 역추적 — key에 q.key가
    그대로 박히므로 부분 문자열 매칭으로 충분하다."""
    for q in readings:
        if q.key and q.key in alert.key:
            return q.provider, q.window
    for b in bills:
        if b.provider and f".{b.provider}." in alert.key:
            return b.provider, ""
    return "", ""


def _narrate(
    store: Any,
    organization_id: str,
    connector_id: str,
    prev_map: dict[str, dict[str, Any]],
    new_rows: dict[str, dict[str, Any]],
    *,
    now: datetime,
) -> int:
    """Store.narrate 포팅 — 스냅샷 diff → 전투 로그 활동 행.

    활동은 usage_alerts(kind='activity', body=log kind)로 저장하고
    GET /alerts에서 분리해 반환한다."""
    lines: list[tuple[str, str]] = []  # (log kind, text)

    # forecast는 읽기 시 계산값 — narrate의 runs-dry 판정에도 필요하므로
    # 양쪽 스냅샷에 동일하게 decorate한다.
    def load(row: dict[str, Any]) -> ProviderSnapshot:
        return _decorate_windows(store, organization_id, _snapshot_obj(row), connector_id, now=now)

    new_snaps = [
        load(r) for i, r in new_rows.items() if r is not None and not cat.is_retired(i)
    ]
    prev_snaps = {
        i: load(r)
        for i, r in prev_map.items()
        if r is not None and not cat.is_retired(i)
    }

    online = [s for s in new_snaps if s.windows]
    name_of = lambda s: s.info.name  # noqa: E731

    if not prev_snaps:
        lines.append(("info", f"Raid assembled · {len(online)} online"))
        # 가장 먼저 마르는 예측 — warns_before_reset 중 hits_limit_at 최소.
        best = None
        for s in online:
            for w in s.windows:
                f = w.forecast
                if f and f.warns_before_reset:
                    if best is None or (
                        f.hits_limit_at is not None
                        and (
                            best[2].hits_limit_at is None or f.hits_limit_at < best[2].hits_limit_at
                        )
                    ):
                        best = (s, w, f)
        if best is not None:
            s, w, f = best
            if f.hits_limit_at is not None:
                hh = f.hits_limit_at.astimezone(UTC).strftime("%H:%M")
                lines.append(("warn", f"{name_of(s)} {w.label} runs dry at {hh}"))
    else:
        for s in new_snaps:
            prev = prev_snaps.get(s.info.id)
            if prev is None:
                continue
            name = name_of(s)
            if prev.windows and not s.windows and s.is_available:
                lines.append(("danger", f"{name} has gone offline"))
                continue
            if not prev.windows and s.windows:
                lines.append(("info", f"{name} joins the raid"))
            for w in s.windows:
                pw = next((p for p in prev.windows if p.label == w.label), None)
                if pw is None:
                    continue
                wu = _effective_used(w)
                reset_moved = False
                if w.resets_at is not None:
                    if pw.resets_at is None:
                        reset_moved = True
                    else:
                        reset_moved = (w.resets_at - pw.resets_at).total_seconds() > 3600
                if pw.used_percent - w.used_percent >= 25 or (
                    reset_moved and _effective_used(w) < _effective_used(pw)
                ):
                    hp = round(max(0.0, 100.0 - wu))
                    lines.append(("heal", f"✚ {name} {w.label} resurrected · {hp}% HP"))
                elif pw.used_percent < 100 and w.used_percent >= 100:
                    lines.append(("danger", f"☠ {name} has been defeated ({w.label})"))
                elif pw.used_percent < 95 and w.used_percent >= 95:
                    lines.append(
                        ("danger", f"{name} is Exhausted · {w.label} at {int(w.used_percent)}%")
                    )
                elif pw.used_percent < 90 and w.used_percent >= 90:
                    lines.append(
                        ("danger", f"{name} {w.label} is at {int(w.used_percent)}% · low HP")
                    )
                elif (
                    w.forecast is not None
                    and w.forecast.warns_before_reset
                    and not (pw.forecast and pw.forecast.warns_before_reset)
                    and w.forecast.hits_limit_at is not None
                ):
                    hh = w.forecast.hits_limit_at.astimezone(UTC).strftime("%H:%M")
                    lines.append(("warn", f"{name} {w.label} runs dry at {hh}"))

    for kind, text in lines[-30:]:
        store.insert_usage_alert(
            organization_id,
            kind=_ACTIVITY_KIND,
            connector_id=connector_id,
            title=text[:500],
            body=kind,
            fired_at=now.isoformat(),
        )
    return len(lines[-30:])


# =====================================================================
# 조회 — providers
# =====================================================================

_PREFS_DEFAULTS = {
    "row_order": [],
    "hidden": [],
    "collapsed_groups": [],
    "provider_overrides": {},
    "alert_settings": {},
    "show_unavailable": False,
    "show_devstats": False,
    "chart_cost": True,
    "claude_reset_credits": False,
}


def get_prefs(store: Any, organization_id: str, user_id: str) -> dict[str, Any]:
    """usage_prefs 행 → 웹 prefs dict (없으면 기본값)."""
    row = store.get_usage_prefs(organization_id, user_id)
    if not row:
        return dict(_PREFS_DEFAULTS)
    alert_raw = _loads(row.get("alert_settings_json"), {})
    settings = AlertSettings.from_dict(alert_raw if isinstance(alert_raw, dict) else {})
    return {
        "row_order": _loads(row.get("row_order_json"), []),
        "hidden": _loads(row.get("hidden_json"), []),
        "collapsed_groups": _loads(row.get("collapsed_groups_json"), []),
        "provider_overrides": _loads(row.get("provider_overrides_json"), {}),
        "alert_settings": alerts_mod.alert_settings_to_prefs(settings),
        "show_unavailable": bool(row.get("show_unavailable")),
        "show_devstats": bool(row.get("show_devstats")),
        "chart_cost": bool(row.get("chart_cost")),
        "claude_reset_credits": bool(row.get("claude_reset_credits")),
    }


def _machine_names(store: Any, organization_id: str, machine_ids: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for mid in machine_ids:
        if not mid:
            continue
        m = store.get_machine(mid)
        if m is not None and str(m.get("organization_id") or "") == organization_id:
            out[mid] = str(m.get("name") or mid)
        else:
            out[mid] = mid
    return out


def _accounts_by_instance(store: Any, organization_id: str) -> dict[str, tuple[str, AccountInfo]]:
    """org 전체 accounts — instance별 최신 행 + screen merge."""
    latest: dict[str, tuple[str, dict[str, Any]]] = {}
    for row in store.list_usage_accounts(organization_id):
        inst = str(row.get("provider_instance") or "")
        if cat.is_retired(inst):
            continue
        cur = latest.get(inst)
        if cur is None or str(row.get("updated_at") or "") >= str(cur[1].get("updated_at") or ""):
            latest[inst] = (str(row.get("connector_id") or ""), row)
    out: dict[str, tuple[str, AccountInfo]] = {}
    screens_by_conn: dict[str, dict[str, Any]] = {}
    for inst, (cid, row) in latest.items():
        info = AccountInfo.from_dict(_loads(row.get("account_json"), {}))
        if info is None:
            continue
        if cid not in screens_by_conn:
            screens_by_conn[cid] = {
                str(r.get("provider_id") or ""): _loads(r.get("reading_json"), {})
                for r in store.list_usage_billing_screens(organization_id, connector_id=cid)
            }
        screens = screens_by_conn[cid]
        reading = screens.get(inst) or screens.get(cat.base_id(inst))
        screen_merge(info, reading)
        out[inst] = (cid, info)
    return out


def _token_week(
    store: Any, organization_id: str, connector_id: str, source: str
) -> tuple[int, float, int]:
    """최근 7일 (tokens, cost_usd, unpriced_tokens) — attachLogSpend용."""
    since = (_today_dt() - timedelta(days=6)).isoformat()[:10]
    rows = store.list_token_daily(
        organization_id, since_day=since, connector_id=connector_id, limit=20000
    )
    table = load_price_table(store)
    tokens = 0
    cost = 0.0
    unpriced = 0
    for r in rows:
        if str(r.get("source") or "") != source:
            continue
        u = TokenUsage(
            input=int(r.get("input_tokens") or 0),
            output=int(r.get("output_tokens") or 0),
            cache_read=int(r.get("cache_read_tokens") or 0),
            cache_write=int(r.get("cache_write_tokens") or 0),
            logged_cost=_num(r.get("logged_cost")),
        )
        tokens += u.total
        c = table.cost(u, str(r.get("model") or ""))
        if c is None:
            unpriced += u.total
        else:
            cost += c
    return tokens, cost, unpriced


def _today_dt() -> datetime:
    return datetime.now(UTC)


def _log_source_key(instance: str) -> str | None:
    base = cat.base_id(instance)
    if base in ("claude", "codex", "gemini"):
        return base
    return None


def _daily_cost_series(
    store: Any, organization_id: str, connector_id: str, source: str, *, cost: bool
) -> list[float]:
    """최근 7일 일별 시리즈(오래된→최신, 0 포함) — attachLogSpend sparkline."""
    since = (_today_dt() - timedelta(days=6)).strftime("%Y-%m-%d")
    rows = store.list_token_daily(
        organization_id, since_day=since, connector_id=connector_id, limit=20000
    )
    table = load_price_table(store)
    by_day: dict[str, float] = {}
    for r in rows:
        if str(r.get("source") or "") != source:
            continue
        day = str(r.get("day") or "")
        u = TokenUsage(
            input=int(r.get("input_tokens") or 0),
            output=int(r.get("output_tokens") or 0),
            cache_read=int(r.get("cache_read_tokens") or 0),
            cache_write=int(r.get("cache_write_tokens") or 0),
            logged_cost=_num(r.get("logged_cost")),
        )
        if cost:
            c = table.cost(u, str(r.get("model") or ""))
            if c is not None:
                by_day[day] = by_day.get(day, 0.0) + c
        else:
            by_day[day] = by_day.get(day, 0.0) + u.total
    return [
        by_day.get((_today_dt() - timedelta(days=i)).strftime("%Y-%m-%d"), 0.0)
        for i in range(6, -1, -1)
    ]


def _last_known_windows(
    store: Any, organization_id: str, connector_id: str, instance: str
) -> tuple[list[UsageWindow], datetime | None]:
    """History.lastKnown 포팅 — 최신 샘플 기준 10분 이내 윈도우들."""
    since = (_now() - timedelta(hours=_FORECAST_SAMPLE_HOURS)).isoformat()
    rows = store.list_quota_samples(
        organization_id,
        provider_instance=instance,
        connector_id=connector_id,
        since=since,
        limit=2000,
    )
    if not rows:
        return [], None
    by_window: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_window.setdefault(str(r.get("window_label") or ""), []).append(r)
    newest = max(
        (_dt(r.get("sampled_at")) for rs in by_window.values() for r in rs),
        key=lambda d: d.timestamp() if d else 0,
        default=None,
    )
    if newest is None:
        return [], None
    newest_ts = newest.timestamp()
    windows: list[UsageWindow] = []
    for label, rs in by_window.items():
        latest = max(rs, key=lambda r: str(r.get("sampled_at") or ""))
        ts = _dt(latest.get("sampled_at"))
        if ts is None or newest_ts - ts.timestamp() >= _LAST_KNOWN_WINDOW_SECONDS:
            continue
        used = float(latest.get("used_percent") or 0.0)
        resets = _dt(latest.get("resets_at"))
        wsec = latest.get("window_seconds")
        if not isinstance(wsec, (int, float)):
            wsec = (
                18000.0
                if label.startswith("5H")
                else (604800.0 if label.startswith("7D") else None)
            )
        windows.append(
            UsageWindow(
                label=label,
                used_percent=used,
                resets_at=resets,
                window_seconds=float(wsec) if wsec is not None else None,
                active_session=not (label.startswith("5H") and used == 0 and resets is None),
            )
        )
    windows.sort(key=lambda w: (len(w.label), w.label))
    return windows, newest


def _claude_fallback(
    store: Any,
    organization_id: str,
    snap: ProviderSnapshot,
    connector_id: str,
    accounts: dict[str, tuple[str, AccountInfo]],
    *,
    now: datetime,
) -> ProviderSnapshot:
    """Store.claudeFallback 포팅 — 토큰 갱신 대기 시 마지막 라이브
    reading(cached 표시) + 로그 폴백(TODAY/7D TOK/7D EST)."""
    base = cat.base_id(snap.info.id)
    if base != "claude" or snap.state.kind != "idle" or not _is_waiting(snap.state.message):
        return snap
    plan = None
    acc = accounts.get(snap.info.id)
    if acc is not None:
        plan = acc[1].plan
    if plan is None:
        plan = snap.state.plan

    windows: list[UsageWindow] = []
    note: str | None = None
    known, at = _last_known_windows(store, organization_id, connector_id, snap.info.id)
    if known:
        windows = known  # forecast는 이후 decorate에서 부여
        if at is not None:
            note = f"cached:{int(at.timestamp())}"

    if snap.info.id == "claude":
        week_tokens, week_cost, _unpriced = _token_week(
            store, organization_id, connector_id, "claude"
        )
        if week_tokens > 0:
            today_tokens, _tc, _tu = _token_week_day(store, organization_id, connector_id, "claude")
            windows.append(UsageWindow.meter("TODAY", float(today_tokens), "tokens"))
            if any(w.label == "7D" for w in windows):
                if week_cost > 0:
                    windows.append(UsageWindow.meter("7D EST", week_cost, "usd"))
            else:
                windows.append(UsageWindow.meter("7D TOK", float(week_tokens), "tokens"))
            note = note or "logs"
    if not windows:
        return snap
    out = ProviderSnapshot(
        info=snap.info,
        state=ProviderState.ok(windows, plan),
        updated_at=snap.updated_at,
        stale_note=note,
    )
    return out


def _token_week_day(
    store: Any, organization_id: str, connector_id: str, source: str
) -> tuple[int, float, int]:
    """오늘(KST/UTC) 토큰·비용 — claudeFallback TODAY 미터용."""
    today = _today()
    rows = store.list_token_daily(
        organization_id, since_day=today, connector_id=connector_id, limit=5000
    )
    table = load_price_table(store)
    tokens = 0
    cost = 0.0
    unpriced = 0
    for r in rows:
        if str(r.get("source") or "") != source or str(r.get("day") or "") != today:
            continue
        u = TokenUsage(
            input=int(r.get("input_tokens") or 0),
            output=int(r.get("output_tokens") or 0),
            cache_read=int(r.get("cache_read_tokens") or 0),
            cache_write=int(r.get("cache_write_tokens") or 0),
            logged_cost=_num(r.get("logged_cost")),
        )
        tokens += u.total
        c = table.cost(u, str(r.get("model") or ""))
        if c is None:
            unpriced += u.total
        else:
            cost += c
    return tokens, cost, unpriced


def _attach_log_spend(
    store: Any,
    organization_id: str,
    snap: ProviderSnapshot,
    connector_id: str,
) -> ProviderSnapshot:
    """Store.attachLogSpend 포팅 — 7D EST(API 환산 $)/7D TOK 미터 행."""
    key = _log_source_key(snap.info.id)
    if key is None:
        return snap
    week_tokens, week_cost, week_unpriced = _token_week(store, organization_id, connector_id, key)
    if week_tokens <= 0:
        return snap

    def append_meters(windows: list[UsageWindow]) -> list[UsageWindow]:
        out = list(windows)
        labels = {w.label for w in out}
        if "7D EST" in labels or "7D API" in labels:
            return out
        if week_cost > 0:
            m = UsageWindow.meter("7D EST", week_cost, "usd")
            m.detail = "API-equivalent from local logs"
            m.sparkline = _daily_cost_series(store, organization_id, connector_id, key, cost=True)
            out.append(m)
        elif "7D TOK" not in labels:
            m = UsageWindow.meter("7D TOK", float(week_tokens), "tokens")
            if week_unpriced > 0:
                m.detail = f"unpriced:{_compact(week_unpriced)}"
            m.sparkline = _daily_cost_series(store, organization_id, connector_id, key, cost=False)
            out.append(m)
        return out

    if snap.state.kind == "ok":
        windows = append_meters(snap.state.windows)
        return ProviderSnapshot(
            info=snap.info,
            state=ProviderState.ok(windows, snap.state.plan),
            updated_at=snap.updated_at,
            stale_note=snap.stale_note,
        )
    if snap.state.kind == "idle":
        windows = append_meters([])
        if not windows:
            return snap
        return ProviderSnapshot(
            info=snap.info,
            state=ProviderState.ok(windows, snap.state.plan),
            updated_at=snap.updated_at,
            stale_note=snap.state.message or snap.stale_note,
        )
    return snap


def _compact(v: float) -> str:
    a = abs(v)
    if a >= 1e9:
        return f"{v / 1e9:.0f}B" if v / 1e9 >= 100 else f"{v / 1e9:.1f}B"
    if a >= 1e6:
        return f"{v / 1e6:.0f}M" if v / 1e6 >= 100 else f"{v / 1e6:.1f}M"
    if a >= 1e4:
        return f"{v / 1e3:.0f}K" if v / 1e3 >= 100 else f"{v / 1e3:.1f}K"
    if v == int(v):
        return str(int(v))
    return f"{v:.1f}"


def _provider_sample_rows(
    store: Any, organization_id: str, connector_id: str, instance: str
) -> list[dict[str, Any]]:
    """프로바이더의 14일 샘플 — forecast(8h)와 sparkline(14d)이 같은
    행 집합을 공유하도록 프로바이더당 1회만 조회한다."""
    since = (_now() - timedelta(days=_SPARK_DAYS)).isoformat()
    return store.list_quota_samples(
        organization_id,
        provider_instance=instance,
        connector_id=connector_id,
        since=since,
        limit=20000,
    )


def _forecast_samples_from(
    rows: list[dict[str, Any]], label: str, now: datetime
) -> list[ForecastSample]:
    """공유 샘플 행 → 해당 라벨의 8h 이내 ForecastSample."""
    cutoff = (now - timedelta(hours=_FORECAST_SAMPLE_HOURS)).timestamp()
    out: list[ForecastSample] = []
    for r in rows:
        if str(r.get("window_label") or "") != label:
            continue
        t = _dt(r.get("sampled_at"))
        if t is None or t.timestamp() < cutoff:
            continue
        resets = _dt(r.get("resets_at"))
        out.append(
            ForecastSample(
                t=t.timestamp(),
                u=float(r.get("used_percent") or 0.0),
                r=resets.timestamp() if resets is not None else None,
            )
        )
    out.sort(key=lambda s: s.t)
    return out


def _sparkline_from(rows: list[dict[str, Any]], label: str) -> list[float]:
    """공유 샘플 행 → 라벨별 시간 버킷 최신값 → 28포인트 다운샘플."""
    buckets: dict[int, tuple[str, float]] = {}
    for r in rows:
        if str(r.get("window_label") or "") != label:
            continue
        t = _dt(r.get("sampled_at"))
        if t is None:
            continue
        hour = int(t.timestamp() // 3600)
        key = str(r.get("sampled_at") or "")
        cur = buckets.get(hour)
        if cur is None or key >= cur[0]:
            buckets[hour] = (key, float(r.get("used_percent") or 0.0))
    if not buckets:
        return []
    values = [v[1] for _k, v in sorted(buckets.items(), key=lambda kv: kv[0])]
    return SparklineSeries.downsample(values, 28)


def _decorate_windows(
    store: Any,
    organization_id: str,
    snap: ProviderSnapshot,
    connector_id: str,
    *,
    now: datetime,
) -> ProviderSnapshot:
    """History.annotate + decorate 포팅 — forecast/pace/is_weekly/
    amount_text/sparkline 부여."""
    if snap.state.kind != "ok":
        return snap
    sample_rows = _provider_sample_rows(store, organization_id, connector_id, snap.info.id)
    out_windows: list[UsageWindow] = []
    for w in snap.state.windows:
        nw = UsageWindow(
            label=w.label,
            used_percent=_effective_used(w),
            resets_at=w.resets_at,
            window_seconds=w.window_seconds,
            forecast=None,
            active_session=w.active_session,
            measure=w.measure,
            detail=w.detail,
            tags=list(w.tags),
            sparkline=list(w.sparkline),
        )
        if nw.gauged:
            samples = _forecast_samples_from(sample_rows, nw.label, now)
            nw.forecast = make_forecast(
                used_percent=nw.used_percent,
                resets_at=nw.resets_at,
                window_seconds=nw.window_seconds,
                active_session=nw.active_session,
                samples=samples,
                now=now,
            )
        if nw.is_weekly and not nw.sparkline:
            hist = _sparkline_from(sample_rows, nw.label)
            if hist:
                nw.sparkline = hist
            elif nw.gauged:
                nw.sparkline = [nw.used_percent]
        out_windows.append(nw)
    return ProviderSnapshot(
        info=snap.info,
        state=ProviderState.ok(out_windows, snap.state.plan),
        updated_at=snap.updated_at,
        stale_note=snap.stale_note,
    )


def _window_api(w: UsageWindow, *, now: datetime) -> dict[str, Any]:
    forecast = w.forecast
    fc = None
    if forecast is not None:
        fc = {
            "kind": forecast.kind,
            "hits_limit_at": _iso(forecast.hits_limit_at),
            "rate_per_hour": forecast.rate_per_hour,
            "before_reset": forecast.before_reset,
            "at_reset": forecast.at_reset,
            "warns_before_reset": forecast.warns_before_reset,
        }
    pace = w.pace_percent(now)
    return {
        "label": w.label,
        "kind": w.measure.kind,
        "used_percent": _effective_used(w) if w.gauged or w.measure.kind != "meter" else None,
        "resets_at": _iso(w.resets_at),
        "window_seconds": w.window_seconds,
        "active_session": w.active_session,
        "detail": w.detail,
        "tags": list(w.tags),
        "forecast": fc,
        "pace_percent": pace,
        "is_weekly": w.is_weekly,
        "amount_text": w.amount_text,
        "sparkline": list(w.sparkline),
    }


def _priced_ids(
    providers: list[dict[str, Any]],
    accounts: dict[str, tuple[str, AccountInfo]],
) -> list[str]:
    """Store.pricedIDs 포팅 — 월 구독 합계 대상 instance 목록."""
    out: list[str] = []
    for p in providers:
        inst = str(p.get("instance") or "")
        acc = accounts.get(inst)
        if acc is None:
            continue
        base = cat.base_id(inst)
        fam = ProviderFamilies.family(inst)
        if fam is not None and base != fam.billing_provider:
            continue
        spec = cat.spec_for(base)
        if spec is None:
            out.append(inst)
            continue
        if cat.BILLING_SCREEN in spec.sources and (
            base in cat.NATIVE_PROVIDERS or bool(acc[1].from_screen)
        ):
            out.append(inst)
    return out


def _monthly_sums(
    priced: list[str], accounts: dict[str, tuple[str, AccountInfo]]
) -> dict[str, float]:
    sums: dict[str, float] = {}
    for inst in priced:
        acc = accounts.get(inst)
        if acc is None or acc[1].monthly_price is None:
            continue
        cur = (acc[1].currency or "USD").upper()
        sums[cur] = sums.get(cur, 0.0) + acc[1].monthly_price
    return sums


def build_providers_view(
    store: Any,
    *,
    organization_id: str,
    user_id: str,
    machine_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """GET /usage/hud/providers — 스냅샷+forecast+sparkline+health+group+monthly."""
    now = now or _now()
    prefs = get_prefs(store, organization_id, user_id)
    rows = [
        r for r in store.list_usage_snapshots(organization_id)
        if not cat.is_retired(str(r.get("provider_instance") or ""))
    ]
    if machine_id:
        rows = [r for r in rows if str(r.get("machine_id") or "") == machine_id]
    accounts = _accounts_by_instance(store, organization_id)
    machine_names = _machine_names(
        store, organization_id, {str(r.get("machine_id") or "") for r in rows}
    )

    # 같은 instance가 여러 connector(머신)에서 보고될 수 있다 —
    # connector_id는 instance가 아니라 행별로 보관해야 샘플·예측이
    # 올바른 머신의 시계열을 참조한다.
    pairs: list[tuple[dict[str, Any], ProviderSnapshot]] = []
    for row in rows:
        snap = _snapshot_obj(row)
        cid = str(row.get("connector_id") or "")
        pairs.append((row, snap))

    # decorate 순서: claudeFallback → forecast/sparkline → attachLogSpend.
    decorated: list[ProviderSnapshot] = []
    for _row, snap in pairs:
        cid = str(_row.get("connector_id") or "")
        s = _claude_fallback(store, organization_id, snap, cid, accounts, now=now)
        s = _decorate_windows(store, organization_id, s, cid, now=now)
        s = _attach_log_spend(store, organization_id, s, cid)
        decorated.append(s)

    # plan override — accounts의 planOverridden가 스냅샷 plan을 덮는다.
    hidden = set(prefs.get("hidden") or [])
    overrides = prefs.get("provider_overrides") or {}
    show_unavailable = bool(prefs.get("show_unavailable"))

    providers: list[dict[str, Any]] = []
    for row, snap in zip(rows, decorated, strict=True):
        inst = snap.info.id
        acc = accounts.get(inst)
        plan = snap.plan
        if acc is not None and acc[1].plan_overridden and acc[1].plan:
            plan = acc[1].plan
        ov = overrides.get(inst)
        if ov is None:
            ov = overrides.get(cat.base_id(inst))
        evidence = str(row.get("detected_evidence") or "")
        if ov is not None:
            enabled = bool(ov)
        else:
            enabled = bool(evidence) or cat.base_id(inst) in cat.NATIVE_PROVIDERS
        health = health_for_provider(store, inst)
        providers.append(
            {
                "instance": inst,
                "provider": str(row.get("provider_id") or cat.base_id(inst)),
                "machine": machine_names.get(str(row.get("machine_id") or "")) or None,
                # 카탈로그 info는 category까지 포함 — 계약의 info.category 대응.
                "info": cat.provider_info(inst).to_dict(),
                "state": snap.state.kind,
                "state_message": snap.state.message or None,
                "plan": plan,
                "stale_note": snap.stale_note,
                "windows": [
                    _window_api(w, now=now)
                    for w in (snap.state.windows if snap.state.kind == "ok" else [])
                ],
                "detected": evidence or None,
                "enabled": enabled,
                "health": health.to_dict() if health else None,
                "updated_at": _iso(snap.updated_at),
            }
        )

    # 정렬 — RowOrdering (커스텀 순서 > 기본 > 이름).
    # 같은 instance가 여러 머신(커넥터)에서 보고될 수 있으므로 정렬 키는
    # instance 유니크 목록으로 하고, 각 instance 아래 원본 행 순서를 유지해
    # 전부 펼친다 — by_id dict로 접으면 머신별 카드가 사라진다.
    by_instance: dict[str, list[dict[str, Any]]] = {}
    for p in providers:
        by_instance.setdefault(str(p["instance"]), []).append(p)
    ids = list(by_instance)
    names = {
        i: str(by_instance[i][0]["info"].get("name") or i) for i in ids
    }
    order = RowOrdering.sort(
        ids, cat.default_order(), list(prefs.get("row_order") or []), name=lambda i: names.get(i, i)
    )
    providers = [p for i in order if i in by_instance for p in by_instance[i]]

    # groups — ProviderFamilies 멤버가 응답에 있을 때만. 같은 instance가 머신별로
    # 여러 행이어도 members는 instance 기준으로 중복 없이(순서 유지) 담는다.
    groups: list[dict[str, Any]] = []
    for fam in ProviderFamilies.all:
        members = list(
            dict.fromkeys(
                p["instance"]
                for p in providers
                if cat.base_id(str(p["instance"])) in fam.members
            )
        )
        if members:
            groups.append({"key": fam.key, "name": fam.name, "members": members})

    # monthly_total — pricedIDs는 hidden/show_unavailable 적용 후의 visible 기준.
    visible_providers = [
        p
        for p in providers
        if str(p["instance"]) not in hidden and (show_unavailable or p["state"] != "unavailable")
    ]
    # 같은 instance가 머신별로 여러 행이어도 계정·가격은 instance 단위 —
    # 중복 priced는 월 합계를 두 번 세므로 유니크화한다.
    priced = list(dict.fromkeys(_priced_ids(visible_providers, accounts)))
    sums = _monthly_sums(priced, accounts)
    monthly_total = None
    if priced:
        read = sum(
            1 for i in priced if accounts.get(i) and accounts[i][1].monthly_price is not None
        )
        text = " + ".join(_money(sums[c], c) for c in sorted(sums)) if sums else "–"
        monthly_total = {"text": text, "read": read, "of": len(priced)}

    return {
        "providers": providers,
        "groups": groups,
        "monthly_total": monthly_total,
    }


# =====================================================================
# 조회 — tokens
# =====================================================================


def _cost_usd_str(cost: float | None) -> str | None:
    if cost is None:
        return None
    s = f"{cost:.6f}".rstrip("0").rstrip(".")
    return s if s else "0"


def build_tokens_view(
    store: Any,
    *,
    organization_id: str,
    days: int = 14,
    now: datetime | None = None,
) -> dict[str, Any]:
    """GET /usage/hud/tokens — 일별 토큰+비용 + today/week7/month30 요약."""
    now = now or _now()
    days = max(1, min(int(days or 14), 90))
    # 가격표 갱신은 app.py의 백그라운드 poll loop이 담당 — 요청 경로에서
    # 외부 fetch(최대 30s)를 하면 GitHub 장애 시 뷰어 요청이 전부 묶인다.
    table = load_price_table(store)
    since = (now - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    rows = store.list_token_daily(organization_id, since_day=since, limit=50000)

    # (day,source,model) 합산 — connector 무관 org 전체.
    agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in rows:
        key = (
            str(r.get("day") or ""),
            str(r.get("source") or ""),
            str(r.get("model") or ""),
        )
        cur = agg.setdefault(
            key,
            {"tokens": 0, "cost": 0.0, "unpriced": 0, "priced": 0},
        )
        u = TokenUsage(
            input=int(r.get("input_tokens") or 0),
            output=int(r.get("output_tokens") or 0),
            cache_read=int(r.get("cache_read_tokens") or 0),
            cache_write=int(r.get("cache_write_tokens") or 0),
            logged_cost=_num(r.get("logged_cost")),
        )
        cur["tokens"] += u.total
        c = table.cost(u, key[2])
        if c is None:
            cur["unpriced"] += u.total
        else:
            cur["cost"] += c
            cur["priced"] += 1

    # 가격이 없어 unpriced로만 계산된 행은 "0"이 아니라 null — 웹 차트가
    # null을 제외하므로 미가격 토큰이 $0으로 과소 합산되지 않는다.
    daily = [
        {
            "day": k[0],
            "source": k[1],
            "model": k[2],
            "tokens": v["tokens"],
            "cost_usd": _cost_usd_str(v["cost"]) if v["priced"] or not v["unpriced"] else None,
            "unpriced_tokens": v["unpriced"],
        }
        for k, v in sorted(agg.items())
    ]

    def bucket(n_days: int) -> dict[str, Any]:
        cutoff = (now - timedelta(days=n_days - 1)).strftime("%Y-%m-%d")
        today_key = now.strftime("%Y-%m-%d")
        tokens = 0
        cost = 0.0
        unpriced = 0
        priced = 0
        for (day, _s, _m), v in agg.items():
            if day < cutoff or day > today_key:
                continue
            tokens += v["tokens"]
            cost += v["cost"]
            unpriced += v["unpriced"]
            priced += v["priced"]
        return {
            "tokens": tokens,
            "cost_usd": _cost_usd_str(cost) if priced or not unpriced else None,
            "unpriced_tokens": unpriced,
        }

    price_row = store.get_price_table(PRICE_TABLE_KEY)
    return {
        "daily": daily,
        "summary": {
            "today": bucket(1),
            "week7": bucket(7),
            "month30": bucket(30),
        },
        "prices_fetched_at": (price_row or {}).get("fetched_at"),
    }


# =====================================================================
# 조회 — accounts
# =====================================================================


def _monthly_sums_for_org(store: Any, organization_id: str) -> dict[str, float]:
    """pricedIDs 로직으로 월 구독 합계 — accounts 뷰와 devstats ROI 공용."""
    accounts = _accounts_by_instance(store, organization_id)
    # pricedIDs는 "providers on screen" 기준 — 스냅샷이 있는 instance만.
    rows = [
        r for r in store.list_usage_snapshots(organization_id)
        if not cat.is_retired(str(r.get("provider_instance") or ""))
    ]
    # prefs는 user 스코프 — 합계는 org 공통 값이라 hidden 미적용(전원 합계).
    providers = [
        {
            "instance": str(r.get("provider_instance") or ""),
            "state": str(r.get("state") or ""),
        }
        for r in rows
    ]
    priced = _priced_ids(providers, accounts)
    return _monthly_sums(priced, accounts)


def build_accounts_view(store: Any, *, organization_id: str) -> dict[str, Any]:
    """GET /usage/hud/accounts — 계정 정보 + 월 합계."""
    accounts = _accounts_by_instance(store, organization_id)
    out: dict[str, Any] = {}
    for inst, (_cid, info) in accounts.items():
        out[inst] = account_to_api(info)
    return {
        "accounts": out,
        "monthly_sums": _monthly_sums_for_org(store, organization_id),
    }


# =====================================================================
# 조회 — devstats
# =====================================================================


def build_devstats_view(
    store: Any,
    *,
    organization_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """GET /usage/hud/devstats — 최신 머신의 DevCounts + Efficiency/ROI.

    다중 머신이면 fetched_at 최신 1대를 대표로 쓴다(계약이 단일 객체)."""
    now = now or _now()
    rows = store.list_usage_devstats(organization_id)
    if not rows:
        return {"devstats": None, "problem": None}
    row = max(rows, key=lambda r: str(r.get("fetched_at") or ""))
    problem = str(row.get("problem") or "") or None
    counts = DevCounts.from_dict(_loads(row.get("devstats_json"), {}))
    if counts is None:
        return {"devstats": None, "problem": problem}
    connector_id = str(row.get("connector_id") or "")

    # Efficiency — 해당 connector의 token_daily + org 월 합계 + fx.
    monthly_sums = _monthly_sums_for_org(store, organization_id)
    token_rows = store.list_token_daily(organization_id, connector_id=connector_id, limit=50000)
    table = load_price_table(store)
    eff = devstats_mod.efficiency(
        counts,
        token_rows=token_rows,
        price_table=table,
        monthly_sums=monthly_sums,
        fx=_loads(row.get("fx_json"), {}),
        today=_day_key(now),
    )
    placement = devstats_mod.PRBenchmark.place(counts.prs_per_week)

    return {
        "devstats": {
            "login": counts.login,
            "merged_today": counts.merged_today,
            "merged_7": counts.merged_7,
            "merged_30": counts.merged_30,
            "opened_today": counts.opened_today,
            "opened_7": counts.opened_7,
            "opened_30": counts.opened_30,
            "commits_today": counts.commits_today,
            "commits_7": counts.commits_7,
            "commits_30": counts.commits_30,
            "local_commits_7": counts.local_commits_7,
            "local_commits_30": counts.local_commits_30,
            "local_repos": counts.local_repos,
            "prs_per_week": counts.prs_per_week,
            "placement": placement,
            "efficiency": eff,
        },
        "problem": problem,
    }


# =====================================================================
# 조회 — alerts / status / events-export / prefs
# =====================================================================


def build_alerts_view(store: Any, *, organization_id: str, limit: int = 50) -> dict[str, Any]:
    """GET /usage/hud/alerts — 알림 + 활동 로그(combat log)."""
    limit = max(1, min(int(limit or 50), 500))
    # activity 행도 같은 테이블 — 최근 500행을 가져와 두 종류로 분리한다.
    rows = store.list_usage_alerts(organization_id, limit=500)
    alerts: list[dict[str, Any]] = []
    activity: list[dict[str, Any]] = []
    for r in rows:
        kind = str(r.get("kind") or "")
        fired = r.get("fired_at")
        if kind == _ACTIVITY_KIND:
            activity.append(
                {
                    "kind": str(r.get("body") or "info"),
                    "text": str(r.get("title") or ""),
                    "at": fired,
                }
            )
        else:
            provider_instance = str(r.get("provider_instance") or "")
            if cat.is_retired(provider_instance):
                continue
            alerts.append(
                {
                    "id": str(r.get("id") or ""),
                    "kind": alerts_mod.api_kind(kind),
                    "provider": provider_instance or None,
                    "window": str(r.get("window_label") or "") or None,
                    "title": str(r.get("title") or ""),
                    "body": str(r.get("body") or ""),
                    "fired_at": fired,
                }
            )
        if len(alerts) >= limit:
            break
    activity.sort(key=lambda a: str(a.get("at") or ""))
    return {"alerts": alerts[:limit], "activity": activity[-50:]}


def build_status_view(store: Any, *, organization_id: str) -> dict[str, Any]:
    """GET /usage/hud/status — 프로바이더별 health + 피드 checked_at."""
    rows = store.list_usage_snapshots(organization_id)
    providers: dict[str, Any] = {}
    seen: set[str] = set()
    for r in rows:
        inst = str(r.get("provider_instance") or "")
        if not inst or inst in seen or cat.is_retired(inst):
            continue
        seen.add(inst)
        h = health_for_provider(store, inst)
        if h is not None:
            providers[inst] = h.to_dict()
    feeds: dict[str, Any] = {}
    for r in store.list_service_health():
        feeds[str(r.get("feed") or "")] = {
            "checked_at": r.get("fetched_at"),
            "error": str(r.get("error") or "") or None,
        }
    return {"providers": providers, "feeds": feeds}


def build_events_export(
    store: Any,
    *,
    organization_id: str,
    provider_name: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """GET /usage/hud/events-export — EventsExport JSON 문서."""
    name_fn = provider_name or (lambda i: cat.provider_info(i).name)
    accounts = _accounts_by_instance(store, organization_id)
    inputs = []
    for inst, (_cid, info) in accounts.items():
        credits = [
            events_mod.ExportCredit(title=c.title, amount=c.amount or None, expires=c.expires)
            for c in info.credits
            if c.expires is not None
        ]
        if info.next_bill is None and not credits:
            continue
        inputs.append(
            events_mod.ExportInput(
                provider=inst,
                provider_name=name_fn(inst),
                next_bill=info.next_bill,
                price=_money(info.monthly_price, info.currency)
                if info.monthly_price is not None
                else None,
                credits=credits,
                source=info.screen_source or info.source,
                checked_at=info.screen_checked_at,
            )
        )
    return events_mod.build_events_export(inputs, now=now)


def put_prefs(
    store: Any,
    *,
    organization_id: str,
    user_id: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """PUT /usage/hud/prefs — 제공된 필드만 부분 갱신."""
    kwargs: dict[str, Any] = {}
    for key in (
        "row_order",
        "hidden",
        "collapsed_groups",
        "provider_overrides",
    ):
        if key in body:
            v = body[key]
            if v is None:
                continue
            if key in ("row_order", "hidden", "collapsed_groups"):
                if not isinstance(v, list):
                    raise ValueError(f"{key} must be an array")
                kwargs[key] = [str(x) for x in v]
            else:
                if not isinstance(v, dict):
                    raise ValueError("provider_overrides must be an object")
                kwargs[key] = {str(k): bool(x) for k, x in v.items()}

    if "alert_settings" in body:
        v = body["alert_settings"]
        if v is None:
            kwargs["alert_settings"] = {}
        elif isinstance(v, dict):
            # 기존 저장값(camelCase)에 patch를 머지 — null은 기본값 복귀.
            existing = get_prefs(store, organization_id, user_id).get("alert_settings") or {}
            merged = alerts_mod.alert_settings_from_prefs(existing).to_dict()
            for k, val in v.items():
                camel = alerts_mod._SNAKE_TO_CAMEL.get(str(k), str(k))
                if val is None:
                    merged.pop(camel, None)
                else:
                    merged[camel] = val
            kwargs["alert_settings"] = merged
        else:
            raise ValueError("alert_settings must be an object")

    for key in ("show_unavailable", "show_devstats", "chart_cost", "claude_reset_credits"):
        if key in body:
            v = body[key]
            if v is not None and not isinstance(v, bool):
                raise ValueError(f"{key} must be a boolean")
            kwargs[key] = v

    store.upsert_usage_prefs(organization_id, user_id, **kwargs)
    return get_prefs(store, organization_id, user_id)
