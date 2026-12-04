"""통합 로컬 수집기(pc_collector) 데몬 골격 — spec 009 US2.

개인PC에 설치되는 단일 수집 프로세스. US2 범위는 "서버 주도 config 채널"
까지다 — config를 폴링·검증·영속화하고, 변경 시 소스 스레드/스킬 액션
루프에 hot-reload로 반영하는 골격을 제공한다. 5개 도구 엔진의 실제
내장(claude/codex/gemini/devin/local_agent)은 US4 범위 — ``ENGINE_REGISTRY``
확장 지점만 정의해 두고 US2에서는 비워 둔다(또는 테스트가 주입).

구조(research R1 — 소스별 CollectorEngine 인스턴스를 데몬 스레드로 실행):

- ``PcConfigClient``: GET /connectors/self/config 폴링(기본 300초) +
  로컬 재검증 + state 영속화 + version 변경 콜백.
- ``SourceManager``: ENGINE_REGISTRY의 각 엔진을 ``engine.run(stop_event)``
  스레드로 기동. config.sources.<name>=false이면 stop_event로 정지,
  poll/heartbeat_seconds 변경 시 스레드를 재기동한다. 엔진 스레드는
  전부 비-메인 스레드이므로 CollectorEngine.run()의 signal 등록 가드와
  충돌하지 않는다.
- ``SkillActionLoop``: config.skill_actions.enabled가 켜진 동안
  SkillActionRunner.poll_once를 주기 실행(US4의 local_agent 엔진과
  공존 시 이중 폴링은 서버 claim CAS가 조정 — research R2/US4 T032).
- heartbeat: config.heartbeat_seconds 주기로 POST /heartbeats.

실행::

    uv run python connector/pc_collector.py
    python -m connector.pc_collector
    python -m connector.pc_collector --status   # env 없이 마지막 상태 리포트
    python -m connector.pc_collector --once     # config 1회 조회 후 종료

필요 env: AGENTCENTER_BASE_URL, AGENTCENTER_CONNECTOR_TOKEN.
선택 env: AGENTCENTER_PC_COLLECTOR_ENV(env 파일),
AGENTCENTER_PC_STATE_DIR(기본 ~/.agentcenter/pc-collector/state),
AGENTCENTER_PC_CONFIG_DIR(기본 state dir와 동일 — pc-config.json 위치),
AGENTCENTER_PC_CONFIG_SECONDS(기본 300), AGENTCENTER_CONFIG_DISABLED=1
(config 채널 비활성 — pc_config.py 참조), AGENTCENTER_PC_SKILL_ACTION_SECONDS
(기본 60, 0 이하이면 스킬 액션 루프 해제).

로그에는 토큰·페이로드 원문을 남기지 않는다.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    # `python connector/pc_collector.py` 직접 실행 대비 — 리포 루트를
    # sys.path에 추가해 `connector.*` 임포트를 가능하게 한다.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connector.collector_common import (
    CollectorHTTP,
    _env_float,
    acquire_instance_lock,
    load_env_file,
)
from connector.pc_config import (
    KNOWN_SOURCES,
    PcConfigClient,
    config_disabled,
    default_config,
    load_persisted_document,
    normalize_config,
)
from connector.pc_config import (
    config_poll_seconds as env_config_poll_seconds,
)
from connector.skill_actions import SkillActionRunner

logger = logging.getLogger("agentcenter.pc_collector")

DEFAULT_STATE_DIR = Path.home() / ".agentcenter" / "pc-collector" / "state"
ENV_FILE_ENV = "AGENTCENTER_PC_COLLECTOR_ENV"
STATE_DIR_ENV = "AGENTCENTER_PC_STATE_DIR"
CONFIG_DIR_ENV = "AGENTCENTER_PC_CONFIG_DIR"
SKILL_ACTION_SECONDS_ENV = "AGENTCENTER_PC_SKILL_ACTION_SECONDS"
DEFAULT_SKILL_ACTION_SECONDS = 60.0
USER_AGENT = "agentcenter-pc-collector/0.1"


# ---------------------------------------------------------------------------
# 소스 엔진 레지스트리 — US4 확장 지점
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EngineSpec:
    """소스 엔진 1종의 등록 명세 — US4에서 5종을 채운다.

    factory는 keyword 인자(http, state_dir, poll_seconds,
    heartbeat_seconds)를 받아 ``run(stop_event=threading.Event)``를
    지원하는 엔진 인스턴스(통상 CollectorEngine 서브클래스)를 반환해야
    한다. state_dir는 ``<state_root>/<name>/`` — 소스별 state 분리
    (research R2: seq 기준선 공유 금지)."""

    name: str  # config.sources 키 — KNOWN_SOURCES 중 하나
    factory: Callable[..., Any]


# US2 골격 — 엔진 내장은 US4(T029)에서 등록한다. 빈 레지스트리여도
# config 채널·스킬 액션·heartbeat는 정상 동작한다.
ENGINE_REGISTRY: list[EngineSpec] = []


# ---------------------------------------------------------------------------
# SourceManager — config.sources 기반 엔진 스레드 enable/disable·재기동
# ---------------------------------------------------------------------------


@dataclass
class _SourceThread:
    """실행 중인 소스 엔진 스레드 1개분의 상태."""

    name: str
    stop_event: threading.Event
    thread: threading.Thread | None = None
    engine: Any = None
    last_error: str = ""


class SourceManager:
    """ENGINE_REGISTRY 엔진들의 라이프사이클 관리자.

    ``apply_config(document)``는 config 문서({version, config})를 받아
    sources 활성 맵·poll/heartbeat 주기를 반영한다 — 변경이 있으면 해당
    엔진 스레드를 stop_event로 정지시키고 새 설정으로 재기동한다
    (hot-reload). 엔진 스레드는 daemon이고 run()은 stop_event를 존중해야
    한다(CollectorEngine.run(stop_event=...) 계약)."""

    def __init__(self, http: Any, state_root: Path) -> None:
        self._http = http
        self._state_root = Path(state_root)
        self._sources: dict[str, _SourceThread] = {}
        self._lock = threading.Lock()

    def apply_config(self, document: dict[str, Any]) -> None:
        config = document.get("config") if isinstance(document, dict) else None
        config = config if isinstance(config, dict) else default_config()
        normalized = normalize_config(config)
        sources = normalized["sources"]
        poll = float(normalized["poll_seconds"])
        heartbeat = float(normalized["heartbeat_seconds"])
        with self._lock:
            running = set(self._sources)
            for spec in ENGINE_REGISTRY:
                enabled = bool(sources.get(spec.name, False))
                entry = self._sources.get(spec.name)
                # poll/heartbeat 속성이 없는 엔진은 getattr 기본값으로
                # "변경 없음" 취급 — 무의미한 재기동 churn을 막는다.
                # (CollectorEngine은 두 속성을 public하게 노출한다.)
                needs_restart = (
                    entry is None
                    or entry.thread is None
                    or not entry.thread.is_alive()
                    or getattr(entry.engine, "poll_seconds", poll) != poll
                    or getattr(entry.engine, "heartbeat_seconds", heartbeat) != heartbeat
                )
                if enabled and needs_restart:
                    self._restart(spec, poll=poll, heartbeat=heartbeat)
                elif not enabled and entry is not None:
                    self._sources.pop(spec.name, None)
                    self._stop_entry(entry)
            # 레지스트리에서 빠진 소스(버전 다운그레이드 등)도 정지시킨다.
            for name in running - {s.name for s in ENGINE_REGISTRY}:
                entry = self._sources.pop(name, None)
                if entry is not None:
                    self._stop_entry(entry)

    def _restart(self, spec: EngineSpec, *, poll: float, heartbeat: float) -> None:
        """기존 스레드 정지 후 새 설정으로 재기동 — 호출부가 lock 보유."""
        old = self._sources.pop(spec.name, None)
        if old is not None:
            self._stop_entry(old)
        stop_event = threading.Event()
        state_dir = self._state_root / spec.name
        try:
            engine = spec.factory(
                http=self._http,
                state_dir=state_dir,
                poll_seconds=poll,
                heartbeat_seconds=heartbeat,
            )
        except Exception as e:
            logger.error("source %s engine init failed: %s", spec.name, e)
            return
        entry = _SourceThread(name=spec.name, stop_event=stop_event, engine=engine)

        def _target() -> None:
            try:
                engine.run(stop_event=stop_event)
            except Exception as e:  # 엔진 크래시가 데몬을 죽이지 않게
                entry.last_error = str(e)[:256]
                logger.warning("source %s engine crashed: %s", spec.name, e)

        thread = threading.Thread(target=_target, name=f"pc-src-{spec.name}", daemon=True)
        entry.thread = thread
        self._sources[spec.name] = entry
        thread.start()
        logger.info("source %s started (poll=%ss heartbeat=%ss)", spec.name, poll, heartbeat)

    @staticmethod
    def _stop_entry(entry: _SourceThread) -> None:
        entry.stop_event.set()
        if entry.thread is not None:
            entry.thread.join(timeout=10)
            if entry.thread.is_alive():
                logger.warning("source %s did not stop within 10s", entry.name)

    def stop_all(self) -> None:
        with self._lock:
            for entry in list(self._sources.values()):
                self._stop_entry(entry)
            self._sources.clear()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """status reporter(US3)·--status용 소스별 상태 스냅샷."""
        with self._lock:
            return {
                name: {
                    "state": "active" if e.thread is not None and e.thread.is_alive() else "error",
                    "last_error": e.last_error or None,
                }
                for name, e in self._sources.items()
            }


# ---------------------------------------------------------------------------
# SkillActionLoop — config.skill_actions.enabled 연동 폴링 스레드
# ---------------------------------------------------------------------------


class SkillActionLoop:
    """SkillActionRunner 폴링을 감싸는 enable/disable 가능한 데몬 스레드.

    enabled=False면 poll_once를 건너뛴다 — 서버 큐는 유지되고 다음 활성
    주기에 재개된다(config 계약: skill_actions.enabled=false면 폴링 중단)."""

    def __init__(self, http: Any, interval_seconds: float) -> None:
        self._runner = SkillActionRunner(http)
        self._interval = max(1.0, interval_seconds)
        self._enabled = True
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error = ""

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def last_error(self) -> str:
        return self._last_error

    def set_enabled(self, enabled: bool) -> None:
        if enabled != self._enabled:
            logger.info("skill_actions %s", "enabled" if enabled else "disabled")
        self._enabled = enabled

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="pc-skill-actions", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _run(self) -> None:
        # 첫 폴링은 즉시 — 기동 지연 없이 queued 액션을 회수한다.
        next_poll = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if self._enabled and now >= next_poll:
                try:
                    self._runner.poll_once()
                    self._last_error = ""
                except Exception as e:
                    self._last_error = str(e)[:256]
                    logger.warning("skill action poll failed: %s", e)
                next_poll = time.monotonic() + self._interval
            self._stop.wait(1.0)


# ---------------------------------------------------------------------------
# PcCollector — config 채널 + 소스/스킬/heartbeat 감독 루프
# ---------------------------------------------------------------------------


class PcCollector:
    """통합 수집기 본체 — config 폴링 루프와 stop_event 기반 종료."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        state_dir: Path,
        config_dir: Path | None = None,
        config_poll_seconds: float | None = None,
        skill_action_seconds: float | None = None,
        http: Any = None,
        sources: SourceManager | None = None,
        skill_loop: SkillActionLoop | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._clock = clock
        self._stop = threading.Event()
        self._state_dir = Path(state_dir)
        self.http = http or CollectorHTTP(base_url, token, user_agent=USER_AGENT)
        self.config = PcConfigClient(
            self.http,
            config_dir=config_dir or self._state_dir,
            on_change=self._on_config_change,
        )
        self.sources = sources or SourceManager(self.http, self._state_dir / "sources")
        skill_interval = (
            skill_action_seconds
            if skill_action_seconds is not None
            else _env_float(SKILL_ACTION_SECONDS_ENV, DEFAULT_SKILL_ACTION_SECONDS)
        )
        self.skill = skill_loop or SkillActionLoop(self.http, skill_interval)
        self._config_poll = (
            config_poll_seconds if config_poll_seconds is not None else env_config_poll_seconds()
        )
        self._heartbeat_seconds = float(default_config()["heartbeat_seconds"])
        self._last_heartbeat = 0.0

    @property
    def stop_event(self) -> threading.Event:
        return self._stop

    def stop(self) -> None:
        self._stop.set()

    def _on_config_change(self, document: dict[str, Any]) -> None:
        """config 변경 콜백 — 소스 스레드·스킬 루프·heartbeat 주기 재적용."""
        config = document.get("config") or {}
        self._heartbeat_seconds = float(config.get("heartbeat_seconds") or 60)
        skill_cfg = config.get("skill_actions") or {}
        self.skill.set_enabled(bool(skill_cfg.get("enabled", True)))
        self.sources.apply_config(document)

    def _apply_current_config(self) -> None:
        """기동 시점의 마지막 정상 config(영속본 포함)를 즉시 반영한다."""
        self._on_config_change(self.config.current)

    def _maybe_heartbeat(self) -> None:
        now = self._clock()
        if now - self._last_heartbeat >= self._heartbeat_seconds:
            if self.http.post_heartbeat():
                self._last_heartbeat = now

    def run(self) -> None:
        """메인 루프 — config 폴링·heartbeat·stop_event 감독.

        SIGINT/SIGTERM은 main()이 메인 스레드에서 stop_event에 연결한다 —
        CollectorEngine.run()의 signal 등록 가드(메인 스레드 전용)와
        충돌하지 않도록 엔진은 전부 워커 스레드다."""
        logger.info(
            "pc_collector starting: base=%s state_dir=%s config_poll=%ss heartbeat=%ss",
            _safe_host(self.http.base_url),
            self._state_dir,
            self._config_poll,
            self._heartbeat_seconds,
        )
        self._apply_current_config()
        self.skill.start()
        # 기동 직후 1회 config 조회 — 영속본보다 최신 서버값을 우선 적용.
        self.config.fetch_once()
        next_config = self._clock() + self._config_poll
        while not self._stop.is_set():
            now = self._clock()
            if now >= next_config:
                self.config.fetch_once()
                next_config = now + self._config_poll
            try:
                self._maybe_heartbeat()
            except Exception as e:
                logger.warning("heartbeat failed: %s", e)
            self._stop.wait(1.0)
        logger.info("pc_collector stopping")
        self.skill.stop()
        self.sources.stop_all()
        logger.info("pc_collector stopped")


def _safe_host(base_url: str) -> str:
    """로그용 base_url — scheme://host:port만 남기고 경로·자격증명 제거."""
    try:
        p = urllib.parse.urlsplit(base_url)
        host = p.hostname or ""
        if p.port:
            host = f"{host}:{p.port}"
        return f"{p.scheme}://{host}" if p.scheme else host
    except ValueError:
        return "(invalid-url)"


# ---------------------------------------------------------------------------
# --status / --once / main
# ---------------------------------------------------------------------------


def _state_dir() -> Path:
    raw = os.environ.get(STATE_DIR_ENV)
    return Path(raw).expanduser() if raw else DEFAULT_STATE_DIR


def _config_dir() -> Path:
    raw = os.environ.get(CONFIG_DIR_ENV)
    return Path(raw).expanduser() if raw else _state_dir()


def _print_status() -> int:
    """--status 본체 — env 없이 동작, 토큰·credential은 절대 출력하지 않는다."""
    state_dir = _state_dir()
    config_dir = _config_dir()
    base_url = os.environ.get("AGENTCENTER_BASE_URL", "").strip()
    token_set = bool(os.environ.get("AGENTCENTER_CONNECTOR_TOKEN", "").strip())
    doc = load_persisted_document(config_dir)
    if doc is None:
        doc = {"version": 0, "config": default_config(), "updated_at": None}
    config = doc["config"]
    sources = config.get("sources") or {}
    print("pc-collector status")
    server = _safe_host(base_url) if base_url else "(AGENTCENTER_BASE_URL not set)"
    print(f"  server:        {server}")
    print(f"  credential:    {'set' if token_set else 'not set'}")
    print(f"  registered:    {'yes' if token_set else 'no (run install/enroll first)'}")
    print(f"  state_dir:     {state_dir}")
    print(f"  config_dir:    {config_dir}")
    print(f"  config_version:{doc.get('version', 0)}")
    print(f"  updated_at:    {doc.get('updated_at') or '-'}")
    print(
        "  sources:       "
        + ", ".join(f"{k}={'on' if sources.get(k) else 'off'}" for k in KNOWN_SOURCES)
    )
    print(
        f"  poll/heartbeat:{config.get('poll_seconds')}s/{config.get('heartbeat_seconds')}s "
        f"skill_actions={'on' if (config.get('skill_actions') or {}).get('enabled') else 'off'}"
    )
    print(f"  config_channel:{'disabled' if config_disabled() else 'enabled'}")
    # 인스턴스 락 점유 여부 — 별도 프로세스라 획득 성공 시 "미실행".
    lock_fh = acquire_instance_lock(state_dir / "pc_collector.lock", "pc-collector")
    if lock_fh is None:
        print("  running:       yes (another instance holds the lock)")
    else:
        lock_fh.close()
        print("  running:       no")
    return 0


def _load_env() -> None:
    env_file = os.environ.get(ENV_FILE_ENV)
    if env_file:
        load_env_file(Path(env_file))


def _usage() -> str:
    return (
        "usage: python -m connector.pc_collector [--status|--once|--help]\n"
        "  --status  마지막 알려진 config/상태 요약 출력 후 종료 (env 불필요)\n"
        "  --once    config 1회 조회·적용 후 종료 (heartbeat/소스 스레드는 기동 안 함)\n"
        "  --help    이 도움말 출력"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--help" in args or "-h" in args:
        print(_usage())
        return 0
    # --status는 env 검증·인스턴스 락 없이 즉시 리포트한다 — 실행 중
    # 데몬과 무관하게 진단용으로 쓸 수 있어야 한다.
    if "--status" in args:
        _load_env()
        return _print_status()
    _load_env()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    base_url = os.environ.get("AGENTCENTER_BASE_URL", "").strip()
    token = os.environ.get("AGENTCENTER_CONNECTOR_TOKEN", "").strip()
    if not base_url or not token:
        logger.error("AGENTCENTER_BASE_URL and AGENTCENTER_CONNECTOR_TOKEN are required")
        return 2
    state_dir = _state_dir()
    config_dir = _config_dir()
    # 단일 인스턴스 보장 — 중복 기동 시 config/스레드 상태가 갈라지지 않게.
    lock_fh = acquire_instance_lock(state_dir / "pc_collector.lock", "pc-collector")
    if lock_fh is None:
        return 3
    collector = PcCollector(
        base_url=base_url,
        token=token,
        state_dir=state_dir,
        config_dir=config_dir,
    )
    if "--once" in args:
        # 일회성 config 조회 — 데몬 기동 없이 채널 동작만 검증한다.
        collector.config.fetch_once()
        doc = collector.config.current
        print(
            f"config version={doc['version']} poll={doc['config']['poll_seconds']}s "
            f"heartbeat={doc['config']['heartbeat_seconds']}s"
        )
        # on_change 콜백이 시작한 소스 스레드를 즉시 정리하고 종료한다.
        collector.sources.stop_all()
        return 0

    def _sig(_signum: int, _frame: Any) -> None:
        collector.stop()

    # signal.signal은 메인 스레드에서만 등록 가능 — 여기(main)가 메인
    # 스레드이고, 엔진 스레드는 stop_event로만 종료된다.
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    collector.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
