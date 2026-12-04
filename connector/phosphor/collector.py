"""UsageHudCollector — spec 011 US1: 주기적 쿼터 스냅샷 수집→서버 보고.

``connector/phosphor``의 탐지·소스를 모아 enabled 프로바이더의 스냅샷을
만들고 ``POST /api/v1/connectors/self/usage/report``로 보낸다
(contracts/usage-hud-api.md). CollectorEngine이 아닌 독립 reporter 스레드 —
StatusReporter/SkillActionLoop과 같은 패턴으로 pc_collector가 기동한다.

보고 주기: ``AGENTCENTER_USAGE_HUD_SECONDS``(기본 180초).
상태 디렉터리: ``~/.agentcenter/usage-hud/``(AGENTCENTER_USAGE_HUD_DIR로
변경 가능) — 마지막 보고 페이로드를 usage-hud.json에 원자적으로 남긴다.

토큰·자격증명·로그 원문은 절대 보고하지 않는다 — 스냅샷은 집계된
윈도우 숫자뿐이다. 네트워크 실패 시 지수 백오프로 다음 주기를 미루고,
어떤 소스/네트워크 오류도 collector 스레드를 죽이지 않는다.

TODO(T017/T022/T032, 다른 작업): token_daily/accounts/billing_screens/
devstats 섹션은 현재 빈 값으로 보낸다 — 각 모듈(logscanner/accounts/
devstats)이 완성되면 채운다.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from connector.phosphor import keychain
from connector.phosphor.catalog import (
    PROVIDER_CATALOG,
    DataSource,
    Detector,
    ProviderSelection,
)
from connector.phosphor.models import ProviderSnapshot
from connector.phosphor.sources import native as native_sources

logger = logging.getLogger("agentcenter.phosphor.collector")

REPORT_PATH = "/api/v1/connectors/self/usage/report"
DEFAULT_INTERVAL_SECONDS = 180.0
INTERVAL_ENV = "AGENTCENTER_USAGE_HUD_SECONDS"
STATE_DIR_ENV = "AGENTCENTER_USAGE_HUD_DIR"
DEFAULT_STATE_DIR = Path.home() / ".agentcenter" / "usage-hud"
STATE_FILENAME = "usage-hud.json"
AGENT_VERSION = "011-connector"
# 실패 백오프 — 연속 실패 시 주기를 2^n배(최대 8배, 30분 상한)로 늘린다.
MAX_BACKOFF_MULTIPLIER = 8
MAX_BACKOFF_SECONDS = 1800.0


def _interval_seconds() -> float:
    raw = os.environ.get(INTERVAL_ENV, "").strip()
    if not raw:
        return DEFAULT_INTERVAL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        logger.warning("invalid %s=%r — using default %s", INTERVAL_ENV, raw,
                       DEFAULT_INTERVAL_SECONDS)
        return DEFAULT_INTERVAL_SECONDS
    return max(30.0, value)


def _state_dir() -> Path:
    raw = os.environ.get(STATE_DIR_ENV, "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_STATE_DIR


class UsageHudCollector:
    """스냅샷 수집 + report POST를 반복하는 데몬 스레드 래퍼.

    ``http``는 CollectorHTTP(post_json(path, payload) → (status, body))
    호환 객체. ``enabled=False``면 수집·보고를 건너뛴다(스레드는 유지 —
    config가 다시 켜면 즉시 재개)."""

    def __init__(
        self,
        http: Any,
        *,
        state_dir: str | Path | None = None,
        interval_seconds: float | None = None,
        agent_version: str = AGENT_VERSION,
        detector: Detector | None = None,
        overrides: dict[str, bool] | None = None,
        sources: dict[str, Any] | None = None,
    ) -> None:
        self._http = http
        self._state_dir = Path(state_dir) if state_dir is not None else _state_dir()
        self._interval = interval_seconds if interval_seconds is not None else _interval_seconds()
        self._agent_version = agent_version
        self._detector = detector or Detector()
        # provider_overrides는 서버 prefs(T037)에서 올 예정 — 지금은
        # 주입 가능하게만 열어둔다.
        self._overrides = dict(overrides or {})
        # 테스트는 provider_id → source 객체(fetch()->list[ProviderSnapshot])
        # 매핑으로 교체한다. None이면 native_source()를 사용.
        self._sources = sources
        self._enabled = True
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fails = 0
        self._last_error = ""
        self._last_report_at: float | None = None

    # -- 제어 -------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def last_report_at(self) -> float | None:
        return self._last_report_at

    def set_enabled(self, enabled: bool) -> None:
        if enabled != self._enabled:
            logger.info("usage_hud %s", "enabled" if enabled else "disabled")
        self._enabled = enabled

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="pc-usage-hud", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    # -- 수집 -------------------------------------------------------------

    def _detected(self) -> dict[str, str]:
        """설치 증거 + API 키 보유 — Registry.rescan 포팅.

        반환값은 보고 payload의 ``detected`` 필드(증거 문자열)다."""
        found = self._detector.detected()
        for s in PROVIDER_CATALOG:
            if DataSource.API_KEY not in s.sources:
                continue
            if s.id in found:
                continue
            if s.api_key_env and os.environ.get(s.api_key_env, "").strip():
                found[s.id] = f"${s.api_key_env}"
            elif keychain.api_key_exists(s):
                found[s.id] = "key in Keychain"
        return found

    def _enabled_ids(self, detected: dict[str, str]) -> list[str]:
        return ProviderSelection.enabled(
            list(PROVIDER_CATALOG), set(detected), self._overrides)

    def _source_for(self, provider_id: str) -> Any | None:
        if self._sources is not None:
            return self._sources.get(provider_id)
        return native_sources.native_source(provider_id)

    def collect_snapshots(self) -> tuple[dict[str, str], list[ProviderSnapshot]]:
        """enabled 프로바이더의 스냅샷 — (detected, snapshots).

        native 소스가 있는 id만 fetch한다 — extra 소스(installed/logusage/
        geminiapi/…)는 T036 범위라 현재는 detected 보고만 한다."""
        detected = self._detected()
        enabled = set(self._enabled_ids(detected))
        snapshots: list[ProviderSnapshot] = []
        for pid in sorted(enabled):
            source = self._source_for(pid)
            if source is None:
                continue  # 소스 미구현 — T036 extra sources가 채운다
            try:
                result = source.fetch()
            except Exception as e:
                logger.warning("usage-hud source %s crashed: %s", pid,
                               type(e).__name__)
                continue
            for snap in result if isinstance(result, list) else []:
                snapshots.append(snap)
        # custom providers는 카탈로그 밖 — 항상 평가한다.
        custom = self._custom_source()
        if custom is not None:
            try:
                snapshots.extend(custom.fetch())
            except Exception as e:
                logger.warning("usage-hud custom source failed: %s",
                               type(e).__name__)
        return detected, snapshots

    def _custom_source(self) -> Any | None:
        if self._sources is not None:
            # 테스트 주입 시 "__custom__" 키로 교체/제거(None)를 명시한다.
            return self._sources.get("__custom__")
        # import 지연 — custom은 providers.json이 없으면 빈 목록을 반환한다.
        from connector.phosphor.sources.native import CustomSource

        return CustomSource()

    def build_payload(self) -> dict[str, Any]:
        """contracts/usage-hud-api.md 요청 본문 — 토큰·자격증명 없음."""
        detected, snapshots = self.collect_snapshots()
        return {
            "agent_version": self._agent_version,
            "detected": detected,
            "provider_overrides_seen": dict(self._overrides),
            "snapshots": [s.to_dict() for s in snapshots],
            # TODO(T017/T022/T032): logscanner/accounts/devstats 모듈이
            # 완성되면 실제 집계를 채운다 — 지금은 계약상 빈 섹션.
            "token_daily": [],
            "accounts": [],
            "billing_screens": {},
            "devstats": {},
            "service_status_seen": False,
        }

    # -- 보고 -------------------------------------------------------------

    def report_once(self) -> bool:
        """수집→POST 1회 — 2xx면 True. 실패는 백오프 카운트만 증가."""
        try:
            payload = self.build_payload()
        except Exception as e:
            self._fails += 1
            self._last_error = f"collect: {type(e).__name__}"
            logger.warning("usage-hud collect failed: %s", e)
            return False
        try:
            status, _data = self._http.post_json(REPORT_PATH, payload)
        except Exception as e:
            self._fails += 1
            self._last_error = str(e)[:256]
            logger.warning("usage-hud report failed: %s", e)
            return False
        if 200 <= status < 300:
            self._fails = 0
            self._last_error = ""
            self._last_report_at = time.time()
            self._persist(payload)
            return True
        self._fails += 1
        self._last_error = f"HTTP {status}"
        logger.warning("usage-hud report HTTP %d", status)
        return False

    def _persist(self, payload: dict[str, Any]) -> None:
        """마지막 보고 본문을 state dir에 원자적 저장 — 진단·--status용."""
        doc = {
            "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "payload": payload,
        }
        try:
            self._state_dir.mkdir(parents=True, exist_ok=True)
            path = self._state_dir / STATE_FILENAME
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            logger.warning("usage-hud state write failed: %s", e)

    # -- 루프 -------------------------------------------------------------

    def _run(self) -> None:
        # 기동 직후 1회 — 서버가 빠르게 첫 스냅샷을 얻게 한다.
        next_run = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_run:
                try:
                    if self._enabled:
                        self.report_once()
                except Exception as e:  # 보고 실패가 데몬을 죽이지 않게
                    self._fails += 1
                    self._last_error = str(e)[:256]
                    logger.warning("usage-hud cycle error: %s", e)
                delay = self._interval * min(2 ** self._fails,
                                             MAX_BACKOFF_MULTIPLIER)
                next_run = time.monotonic() + min(delay, MAX_BACKOFF_SECONDS)
            self._stop.wait(1.0)
