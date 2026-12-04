"""로컬 호스트 에이전트 하트비트 수집기 — agentcenter 독립 실행형 커넥터.

이 프로그램은 "이 머신의 AI 에이전트가 지금 살아있는가"를 주기적으로
서버에 보고한다. 수집 원천은 두 갈래다:

1. 세션 소스 스캔 — 기존 도구 커넥터와 동일한 스캔 함수를 재사용한다
   (``connector/{claude_code,codex,gemini,devin}_collector.py``의
   scan_*). 각 소스의 "살아있는 세션" 판정(파일 mtime ≤ ENDED_SECONDS)
   을 그대로 따르므로 판정 의미론이 전용 커넥터와 일치한다. 세션 이벤트는
   원래 도구의 client_name/provider_family/surface/evidence를 유지해
   보낸다 — 서버가 (org, machine, client_name, external_session_id)로
   해석하므로 전용 커넥터와 같은 agent/session/run에 귀속된다.
2. 프로세스 스캔 — ``scan_agent_processes()``가 /proc(Linux) 또는
   ``ps -axo comm=``(기타)로 실행 중인 에이전트 CLI 이름을 best-effort
   수집한다. argv는 읽지 않는다(comm만 — 프롬프트 등 인자 유출 방지).

또한 매 스캔마다 "호스트 세션"(``local:host:<hostname>``)을 항상
반환한다 — 세션이 0개여도 존재하므로 session_started 1회 후
heartbeat 주기마다 run_state_changed가 emit되어, 서버에서 "이 머신의
에이전트 모니터가 T 시각에 살아있다"를 Run으로 관측할 수 있다.
``doing``에는 도구별 세션 수와 감지된 프로세스 이름 요약이 들어가
세션 이벤트 사이의 공백에서도 호스트 상태가 갱신된다. 여기에 더해
``CollectorHTTP.post_heartbeat``가 POST /api/v1/heartbeats를 주기적으로
보내 커넥터 credential이 바인딩된 machine의 connector-mode agent
연결 상태(online/stale/offline)를 서버가 갱신하게 한다.

설계 결정:

- usage_reported는 emit하지 않는다 — 스냅샷의 토큰/요청/도구 카운터를
  모두 None으로 내려 usage 델타 계산을 비활성화한다. 사용량 계량은
  전용 커넥터가 단일 소유자이며, 이 수집기가 같이내면 서버 합산이
  이중 계산된다.
- 세션 키는 ``<tool>:<원래 session_key>``로 내부 네임스페이스를 둔다
  (도구 간 키 충돌 방지). 이벤트 payload의 session_id/run_id는 원래
  키로 되돌려 보낸다 — 서버 측 세션 식별자가 전용 커넥터와 동일하다.
- 소스 디렉터리는 전용 커넥터와 같은 env(CLAUDE_PROJECTS_DIR,
  CODEX_SESSIONS_DIR, GEMINI_CONVERSATIONS_DIR, DEVIN_DATA_DIR)를
  공유한다 — 운영자가 경로를 한 번만 설정하면 된다.

실행::

    uv run python connector/local_agent_collector.py
    # 또는
    python -m connector.local_agent_collector
    # 일회성 상태 리포트(루프·락·이벤트 emit 없이 종료, env 불필요):
    python -m connector.local_agent_collector --status

필요 env: AGENTCENTER_BASE_URL, AGENTCENTER_CONNECTOR_TOKEN.
선택 env: AGENTCENTER_LOCAL_AGENT_ENV(env 파일 경로),
AGENTCENTER_LOCAL_STATE_PATH, AGENTCENTER_LOCAL_POLL_SECONDS(기본 30),
AGENTCENTER_LOCAL_HEARTBEAT_SECONDS(기본 60), AGENTCENTER_LOCAL_MAX_SESSIONS,
AGENTCENTER_LOCAL_SOURCES(쉼표 목록: claude,codex,gemini,devin),
AGENTCENTER_LOCAL_PROCESS_NAMES(쉼표 목록, "none"이면 프로세스 스캔 해제),
AGENTCENTER_LOCAL_HOST_LABEL(호스트 세션 제목에 붙는 사람용 머신 라벨),
AGENTCENTER_LOCAL_NOTIFY(off면 로컬 장애 알림 해제),
AGENTCENTER_LOCAL_NOTIFY_AFTER(연속 POST 실패 알림 임계, 기본 5),
AGENTCENTER_LOCAL_LOG_PATH(기동 시 로테이션 대상 로그, 기본 <state_dir>/collector.log),
AGENTCENTER_LOCAL_LOG_MAX_MB(로그 로테이션 상한 MB, 기본 10).

운영 기능:

- ``--status``: 감지 소스·소스별 세션 수·에이전트 프로세스·호스트 세션 키·
  state 파일 요약·설정(base_url은 호스트명만, 토큰은 절대 출력 안 함)을
  출력하고 종료한다. 인스턴스 락을 잡지 않고 이벤트도 emit하지 않는다.
- 로컬 장애 알림: events/batch·heartbeats POST가 연속
  AGENTCENTER_LOCAL_NOTIFY_AFTER회 실패하면 streak당 1회만 알린다.
  macOS는 osascript notification, 그 외/실패 시 logger.warning.
  문구는 호스트명+오류 유형만 포함(토큰·URL 자격증명 금지).
- 로그 로테이션: 기동 시 collector.log가 AGENTCENTER_LOCAL_LOG_MAX_MB를
  넘으면 ``collector.log.1``로 rename하고 새 파일을 만든다(1세대).

로그에는 토큰·프롬프트·페이로드 원문을 남기지 않는다.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    # `python connector/local_agent_collector.py` 직접 실행 대비 — 리포 루트를
    # sys.path에 추가해 `connector.*` 임포트를 가능하게 한다.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connector.adapters.local_agent import LocalAgentAdapter
from connector.claude_code_collector import scan_claude
from connector.codex_collector import scan_codex
from connector.collector_common import (
    CollectorEngine,
    SessionSnapshot,
    _clip,
    _env_float,
    _env_int,
    _iso,
    acquire_instance_lock,
    load_env_file,
)
from connector.devin_collector import scan_devin
from connector.gemini_collector import scan_gemini

logger = logging.getLogger("agentcenter.local_agent_collector")

# ---------------------------------------------------------------------------
# 소스 정의 — 전용 커넥터의 client_name/identity를 그대로 미러한다.
# 서버는 payload.client_name으로 (org,machine,client_name) agent를 해석하므로
# 같은 값을 쓰면 전용 커넥터와 세션/Run이 합쳐진다.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LocalSource:
    """스캔 소스 1개 — 이름, 디렉터리, 스캐너.

    서버 identity(client_name/provider_family/surface/evidence)는 여기에
    두지 않는다 — 이벤트 identity는 `_TOOL_IDENTITIES`(=_SOURCE_SPECS 미러)가
    단일 기준이며, LocalSource에 복제해 두면 전용 커넥터와 값이 어긋날 때
    조용히 drift한다(실제로 gemini client_name 불일치 사례 발생)."""

    name: str  # 내부 세션키 접두사 (claude|codex|gemini|devin)
    root: Path
    scanner: Callable[..., Iterable[SessionSnapshot]]


@dataclass(frozen=True)
class _SourceSpec:
    """default_sources()가 env/기본 경로를 해석하기 전의 소스 명세."""

    name: str
    client_name: str
    provider_family: str
    surface: str
    evidence: str
    env_dir: str
    default_dir: Callable[[], Path]
    scanner: Callable[..., Iterable[SessionSnapshot]]


_SOURCE_SPECS: tuple[_SourceSpec, ...] = (
    _SourceSpec(
        "claude",
        "claude-code",
        "anthropic",
        "claude-code",
        "claude-code",
        "CLAUDE_PROJECTS_DIR",
        lambda: Path.home() / ".claude" / "projects",
        scan_claude,
    ),
    _SourceSpec(
        "codex",
        "codex",
        "openai",
        "codex-cli",
        "codex-cli",
        "CODEX_SESSIONS_DIR",
        lambda: Path.home() / ".codex" / "sessions",
        scan_codex,
    ),
    _SourceSpec(
        "gemini",
        "antigravity",
        "google",
        "antigravity-cli",
        "antigravity-cli",
        "GEMINI_CONVERSATIONS_DIR",
        lambda: Path.home() / ".gemini" / "antigravity-cli" / "conversations",
        scan_gemini,
    ),
    _SourceSpec(
        "devin",
        "devin",
        "cognition",
        "devin-cli",
        "devin-cli",
        "DEVIN_DATA_DIR",
        lambda: Path.home() / ".local" / "share" / "devin" / "cli",
        scan_devin,
    ),
)

# 내부 세션키 첫 세그먼트(<tool>:<external>) → 서버 identity.
# "local"은 호스트 모니터 세션 전용 pseudo-source다.
_TOOL_IDENTITIES: dict[str, tuple[str, str, str, str]] = {
    s.name: (s.client_name, s.provider_family, s.surface, s.evidence) for s in _SOURCE_SPECS
}
_TOOL_IDENTITIES["local"] = ("local-agent", "local", "local-host", "local-host")

_ALL_SOURCE_NAMES = frozenset(s.name for s in _SOURCE_SPECS)


# ---------------------------------------------------------------------------
# 프로세스 스캔 — best-effort, argv는 읽지 않는다
# ---------------------------------------------------------------------------

# 기본 감지 대상 — comm basename이 이 집합과 정확히 일치할 때만 인정한다.
_DEFAULT_PROCESS_NAMES = frozenset({"claude", "codex", "gemini", "devin"})
_PROCESS_NAMES_ENV = "AGENTCENTER_LOCAL_PROCESS_NAMES"
_PS_TIMEOUT_SECONDS = 5.0


def _process_names() -> frozenset[str]:
    """감지 대상 프로세스 이름 집합 — env override 또는 기본값.

    AGENTCENTER_LOCAL_PROCESS_NAMES="none"(또는 "off"/"-")이면 프로세스
    스캔을 완전히 끈다. 쉼표 구분, 대소문자 무시."""
    raw = os.environ.get(_PROCESS_NAMES_ENV)
    if raw is None or not raw.strip():
        return _DEFAULT_PROCESS_NAMES
    if raw.strip().lower() in ("none", "off", "-"):
        return frozenset()
    return frozenset(p.strip().lower() for p in raw.split(",") if p.strip())


def _comm_basename(comm: str) -> str:
    """comm 값 → 비교용 basename 소문자."""
    return comm.strip().rsplit("/", 1)[-1].lower()


def _proc_comm_names(root: Path) -> set[str]:
    """/proc/<pid>/comm 전수 — Linux 전용, 서브프로세스 없음."""
    names: set[str] = set()
    try:
        children = list(root.iterdir())
    except OSError:
        return names
    for p in children:
        if not p.name.isdigit():
            continue
        try:
            comm = p.joinpath("comm").read_text(encoding="utf-8", errors="replace")
            names.add(_comm_basename(comm))
        except OSError:
            continue
    return names


def _ps_comm_names() -> set[str]:
    """`ps -axo comm=` — Linux /proc이 없는 플랫폼(macOS 등) 폴백.

    comm(실행 파일명)만 읽고 argv는 절대 수집하지 않는다 — 에이전트 CLI
    인자에 프롬프트·경로가 들어갈 수 있기 때문이다."""
    ps = shutil.which("ps")
    if not ps:
        logger.debug("ps not found — process scan unavailable")
        return set()
    try:
        proc = subprocess.run(  # noqa: S603 - 고정 argv, 읽기 전용 조회
            [ps, "-axo", "comm="],
            capture_output=True,
            text=True,
            timeout=_PS_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("ps process scan failed: %s", e)
        return set()
    if proc.returncode != 0:
        logger.debug("ps exited %d — process scan unavailable", proc.returncode)
        return set()
    return {_comm_basename(line) for line in proc.stdout.splitlines() if line.strip()}


def scan_agent_processes(*, proc_root: Path | None = None) -> set[str]:
    """호스트에서 실행 중인 AI 에이전트 CLI 프로세스 이름 집합(best-effort).

    Linux는 ``/proc/<pid>/comm``, 그 외는 ``ps -axo comm=``. comm은 Linux에서
    15자로 truncate될 수 있으나 대상 이름(claude/codex/gemini/devin)은 모두
    짧아 영향이 없다. node/python 래퍼로 뜨는 CLI는 comm이 인터프리터
    이름이라 잡히지 않을 수 있다 — 그 경우 세션 파일 스캔이 보완한다."""
    allowed = _process_names()
    if not allowed:
        return set()
    root = proc_root if proc_root is not None else Path("/proc")
    raw = _proc_comm_names(root) if root.is_dir() else _ps_comm_names()
    return {name for name in raw if name in allowed}


def _hostname() -> str:
    """짧은 호스트명 — 세션키/제목에 안전한 문자만 남긴다."""
    try:
        name = socket.gethostname().split(".")[0]
    except Exception:
        name = ""
    cleaned = "".join(c if c.isalnum() or c in "._-" else "-" for c in name)
    return cleaned[:128] or "localhost"


def _host_label() -> str:
    """AGENTCENTER_LOCAL_HOST_LABEL — 호스트 세션 제목용 사람용 머신 라벨.

    _hostname과 같은 문자 집합(alnum + ._-)만 남기고, 나머지는 "-"로
    치환한 뒤 연속 "-"를 접는다. 공백·괄호가 들어간 라벨("Mac Studio
    (main)")도 제목에 안전하게 실을 수 있다. 미설정/전부 무효면 ""."""
    raw = os.environ.get("AGENTCENTER_LOCAL_HOST_LABEL", "").strip()
    if not raw:
        return ""
    cleaned = "".join(c if c.isalnum() or c in "._-" else "-" for c in raw)
    collapsed = "-".join(seg for seg in cleaned.split("-") if seg)
    return collapsed[:64]


# ---------------------------------------------------------------------------
# 소스 해석
# ---------------------------------------------------------------------------


def _enabled_source_names() -> frozenset[str]:
    """AGENTCENTER_LOCAL_SOURCES 쉼표 목록 — 미설정/빈 값이면 전체."""
    raw = os.environ.get("AGENTCENTER_LOCAL_SOURCES", "").strip()
    if not raw:
        return _ALL_SOURCE_NAMES
    wanted = {p.strip().lower() for p in raw.split(",") if p.strip()}
    unknown = wanted - _ALL_SOURCE_NAMES
    if unknown:
        logger.warning("unknown AGENTCENTER_LOCAL_SOURCES entries ignored: %s", sorted(unknown))
    return frozenset(wanted & _ALL_SOURCE_NAMES)


def default_sources() -> list[LocalSource]:
    """env override(소스별 디렉터리 env + AGENTCENTER_LOCAL_SOURCES)를 적용한 소스 목록."""
    enabled = _enabled_source_names()
    sources: list[LocalSource] = []
    for spec in _SOURCE_SPECS:
        if spec.name not in enabled:
            continue
        override = os.environ.get(spec.env_dir, "").strip()
        root = Path(override) if override else spec.default_dir()
        sources.append(
            LocalSource(
                name=spec.name,
                root=root,
                scanner=spec.scanner,
            )
        )
    return sources


# ---------------------------------------------------------------------------
# 배치 청킹 — 서버 events/batch 단일 요청 상한(기본 observability_batch_
# max_events=200)을 넘는 사이클이 422로 거부돼 영구 롤백 루프에 빠지는 것을
# 막는다. 이 수집기는 소스별 max_sessions를 적용하므로 최대 세션 수가
# 4×50+1=201 — 첫 사이클(session_started+run_state_changed 2건/세션)은
# ~402 이벤트, 하트비트 동시 발행도 ~201건이라 무조건 상한을 넘는다.
# ---------------------------------------------------------------------------

_BATCH_CHUNK_SIZE = 100  # 서버 기본 상한(200)의 절반 — 여유분 확보


class _ChunkedHTTP:
    """post_batch를 chunk_size 이하 조각으로 나눠 순차 POST하는 래퍼.

    한 청크라도 실패하면 None을 반환해 엔진이 사이클 전체를 롤백하게 한다
    — 이미 수용된 청크의 이벤트는 다음 사이클에 동일 id로 재전송되므로
    서버가 duplicate로 판정한다(부분 수용 상태 불일치 없음)."""

    def __init__(self, inner: Any, *, chunk_size: int = _BATCH_CHUNK_SIZE) -> None:
        self._inner = inner
        self._chunk_size = chunk_size

    @property
    def base_url(self) -> str:
        return str(getattr(self._inner, "base_url", ""))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def post_batch(self, events: list[dict[str, Any]]) -> dict[str, Any] | None:
        if len(events) <= self._chunk_size:
            return self._inner.post_batch(events)
        results: list[Any] = []
        accepted = 0
        for i in range(0, len(events), self._chunk_size):
            resp = self._inner.post_batch(events[i : i + self._chunk_size])
            if not isinstance(resp, dict):
                return None
            chunk_results = resp.get("results")
            if isinstance(chunk_results, list):
                results.extend(chunk_results)
            summary = resp.get("summary")
            if isinstance(summary, dict) and isinstance(summary.get("accepted"), int):
                accepted += summary["accepted"]
        return {"summary": {"accepted": accepted}, "results": results}

    def post_heartbeat(self) -> bool:
        return bool(self._inner.post_heartbeat())


# ---------------------------------------------------------------------------
# 로컬 장애 알림 — 연속 POST 실패가 임계를 넘으면 streak당 1회만 알린다.
# 서버가 죽어도 운영자가 로컬에서 알아챌 수 있게 하는 last-resort 채널.
# ---------------------------------------------------------------------------

_NOTIFY_ENV = "AGENTCENTER_LOCAL_NOTIFY"
_NOTIFY_AFTER_ENV = "AGENTCENTER_LOCAL_NOTIFY_AFTER"
_NOTIFY_AFTER_DEFAULT = 5
_OSASCRIPT_TIMEOUT_SECONDS = 5.0


def _notify_enabled() -> bool:
    """AGENTCENTER_LOCAL_NOTIFY=off(0/false/no)면 알림 전체 해제."""
    return os.environ.get(_NOTIFY_ENV, "").strip().lower() not in ("off", "0", "false", "no")


def _notify_after() -> int:
    """연속 실패 알림 임계 — 0 이하로 설정해도 최소 1(첫 실패부터 알림)."""
    return max(1, _env_int(_NOTIFY_AFTER_ENV, _NOTIFY_AFTER_DEFAULT))


def _os_notify(text: str) -> None:
    """로컬 OS 알림 — macOS는 osascript, 그 외/실패 시 logger.warning.

    best-effort: 알림 실패가 수집 루프를 죽이지 않는다. 문구에는 호스트명과
    오류 유형만 넣는다 — 토큰·URL 자격증명·페이로드는 절대 포함하지 않는다."""
    if not _notify_enabled():
        return
    # osascript 문자열 리터럴 안전화 — 문구는 우리가 만든 고정 형식이지만
    # 호스트명/오류 유형에 따옴표가 섞여도 깨지지 않게 한다.
    safe = text.replace("\\", " ").replace('"', "'")[:200]
    if sys.platform == "darwin":
        osascript = shutil.which("osascript")
        if osascript:
            try:
                subprocess.run(  # noqa: S603 - 고정 argv, 사용자 알림 1회
                    [
                        osascript,
                        "-e",
                        f'display notification "{safe}" with title "agentcenter-collector"',
                    ],
                    capture_output=True,
                    timeout=_OSASCRIPT_TIMEOUT_SECONDS,
                    check=False,
                )
                return
            except (OSError, subprocess.SubprocessError) as e:
                logger.debug("osascript notification failed: %s", e)
    logger.warning("collector POST failing: %s", safe)


class _FailureNotifier:
    """연속 POST 실패 카운터 — 임계 도달 시 streak당 1회만 알림.

    성공 1회면 카운터와 notified 플래그가 리셋돼 다음 장애 streak은
    다시 1회 알린다. threshold/notify_fn은 테스트 주입용."""

    def __init__(
        self,
        *,
        threshold: int | None = None,
        notify_fn: Callable[[str], None] | None = None,
    ) -> None:
        self._threshold = _notify_after() if threshold is None else max(1, threshold)
        self._notify_fn = notify_fn or _os_notify
        self.consecutive = 0
        self._notified = False

    def record(self, ok: bool, *, reason: str = "") -> None:
        if ok:
            self.consecutive = 0
            self._notified = False
            return
        self.consecutive += 1
        if self.consecutive < self._threshold or self._notified:
            return
        self._notified = True
        # 문구는 호스트명+오류 유형+연속 횟수만 — URL/토큰/응답 본문 금지.
        self._notify_fn(
            f"{reason or 'POST'} failing on {_hostname()} ({self.consecutive} consecutive failures)"
        )


class _FailureTrackingHTTP:
    """post_batch/post_heartbeat 결과를 _FailureNotifier에 기록하는 래퍼.

    _ChunkedHTTP 바깥에 씌운다 — 청크 분할과 무관하게 "사이클의 배치
    POST가 실패했는가"를 1회로 집계한다."""

    def __init__(self, inner: Any, notifier: _FailureNotifier) -> None:
        self._inner = inner
        self._notifier = notifier

    @property
    def base_url(self) -> str:
        return str(getattr(self._inner, "base_url", ""))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def post_batch(self, events: list[dict[str, Any]]) -> dict[str, Any] | None:
        resp = self._inner.post_batch(events)
        self._notifier.record(resp is not None, reason="events/batch POST failed")
        return resp

    def post_heartbeat(self) -> bool:
        ok = bool(self._inner.post_heartbeat())
        self._notifier.record(ok, reason="heartbeats POST failed")
        return ok


# ---------------------------------------------------------------------------
# 로그 로테이션 — launchd plist는 stdout/stderr를 collector.log에 계속
# append하므로 상한 초과 시 1세대 로테이션한다(기동 시 1회, best-effort).
# ---------------------------------------------------------------------------

_LOG_PATH_ENV = "AGENTCENTER_LOCAL_LOG_PATH"
_LOG_MAX_MB_ENV = "AGENTCENTER_LOCAL_LOG_MAX_MB"
_LOG_MAX_MB_DEFAULT = 10


def _state_path() -> Path:
    """영속 상태 파일 경로 — --status와 main이 공유하는 단일 기준."""
    return Path(
        os.environ.get("AGENTCENTER_LOCAL_STATE_PATH")
        or (Path.home() / ".agentcenter-local-collector" / "state.json")
    )


def _collector_log_path() -> Path:
    """로테이션 대상 로그 — env override, 기본은 <state_dir>/collector.log."""
    raw = os.environ.get(_LOG_PATH_ENV, "").strip()
    if raw:
        return Path(raw).expanduser()
    return _state_path().expanduser().parent / "collector.log"


def _log_max_bytes() -> int:
    return max(1, _env_int(_LOG_MAX_MB_ENV, _LOG_MAX_MB_DEFAULT)) * 1024 * 1024


def _log_needs_rotation(path: Path, max_bytes: int) -> bool:
    """파일이 존재하고 상한을 초과하는지만 판단 — 읽기/쓰기 없음."""
    try:
        return path.stat().st_size > max_bytes
    except OSError:
        return False


def _rotate_collector_log(
    path: Path | None = None,
    max_bytes: int | None = None,
) -> bool:
    """collector.log가 상한 초과면 ``<name>.1``로 rename 후 새 빈 파일 생성.

    크기를 먼저 확인하고, rename은 원자적 os.replace로 수행한다 — 다른
    프로세스가 쓰는 중인 파일을 truncate하지 않는다(rename은 기존 fd가
    계속 옛 inode를 가리키게 해 진행 중 쓰기를 보존한다). 1세대만 유지."""
    log_path = path or _collector_log_path()
    limit = _log_max_bytes() if max_bytes is None else max_bytes
    if not _log_needs_rotation(log_path, limit):
        return False
    rotated = log_path.with_name(log_path.name + ".1")
    try:
        os.replace(log_path, rotated)
    except OSError as e:
        logger.warning("collector log rotation failed for %s: %s", log_path, e)
        return False
    try:
        log_path.touch()
    except OSError as e:
        # launchd가 다음 write 때 새로 만들므로 실패해도 계속 진행한다.
        logger.warning("collector log recreate failed for %s: %s", log_path, e)
    logger.warning(
        "rotated oversized collector log %s (> %d bytes) -> %s",
        log_path,
        limit,
        rotated,
    )
    return True


# ---------------------------------------------------------------------------
# --status — 일회성 상태 리포트
# ---------------------------------------------------------------------------


def _base_url_host() -> str:
    """설정된 base_url의 호스트명만 — 자격증명·경로·토큰은 절대 반환 안 함."""
    raw = os.environ.get("AGENTCENTER_BASE_URL", "").strip()
    if not raw:
        return ""
    try:
        host = urllib.parse.urlsplit(raw).hostname or ""
    except ValueError:
        return ""
    return host


def _status_state_summary(state_path: Path) -> list[str]:
    """state 파일 요약 — 읽기 전용. 락을 잡지 않고 내용을 파싱만 한다."""
    if not state_path.exists():
        return [f"  state: {state_path} (not found — collector never ran?)"]
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        return [f"  state: {state_path} (unreadable: {e})"]
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, dict):
        return [f"  state: {state_path} (no sessions)"]
    last_push = 0.0
    for v in sessions.values():
        if isinstance(v, dict):
            try:
                last_push = max(last_push, float(v.get("last_push") or 0.0))
            except (TypeError, ValueError):
                continue
    lines = [f"  state: {state_path}", f"    tracked sessions: {len(sessions)}"]
    if last_push:
        lines.append(f"    last emit: {_iso(last_push)}")
    return lines


def _status_source_counts(now: float, max_sessions: int) -> list[str]:
    """소스별 감지 디렉터리 + 살아있는 세션 수 — best-effort 스캔."""
    lines: list[str] = []
    for src in default_sources():
        exists = src.root.exists()
        count_txt = "?"
        try:
            found = src.scanner(src.root, now, max_sessions=max_sessions) or []
            count_txt = str(len(list(found)))
        except Exception as e:
            count_txt = f"scan failed: {e}"
        mark = "" if exists else " (missing)"
        lines.append(f"  {src.name}: {src.root}{mark} — sessions: {count_txt}")
    return lines


def _print_status() -> int:
    """--status 본체 — env 없이도 동작, 토큰은 절대 출력하지 않는다."""
    now = time.time()
    hostname = _hostname()
    label = _host_label()
    state_path = _state_path()
    max_sessions = _env_int("AGENTCENTER_LOCAL_MAX_SESSIONS", 50)

    print(f"host: {hostname}" + (f" ({label})" if label else ""))
    print(f"host session key: local:host:{hostname}")
    print("sources:")
    print("\n".join(_status_source_counts(now, max_sessions)))
    try:
        procs = sorted(scan_agent_processes())
        print(f"agent processes: {', '.join(procs) if procs else '(none detected)'}")
    except Exception as e:
        print(f"agent processes: scan failed: {e}")
    print("state:")
    print("\n".join(_status_state_summary(state_path)))
    print("config:")
    host = _base_url_host()
    print(f"  base_url: {host if host else '(unset)'}")
    print(
        "  token: "
        + ("(set)" if os.environ.get("AGENTCENTER_CONNECTOR_TOKEN", "").strip() else "(unset)")
    )
    print(
        "  poll_seconds:"
        f" {_env_float('AGENTCENTER_LOCAL_POLL_SECONDS', 30.0)}"
        f"  heartbeat_seconds:"
        f" {_env_float('AGENTCENTER_LOCAL_HEARTBEAT_SECONDS', 60.0)}"
        f"  max_sessions: {max_sessions}"
    )
    print(
        "  sources:"
        f" {','.join(sorted(_enabled_source_names()))}"
        f"  process_names: {','.join(sorted(_process_names())) or '(disabled)'}"
    )
    print(
        "  notify:"
        f" {'off' if not _notify_enabled() else 'on'}"
        f" after {_notify_after()} consecutive failures"
    )
    print(f"  log_path: {_collector_log_path()}")
    print(f"  log_max_mb: {_env_int(_LOG_MAX_MB_ENV, _LOG_MAX_MB_DEFAULT)}")
    return 0


# ---------------------------------------------------------------------------
# Collector — CollectorEngine 상속
# ---------------------------------------------------------------------------


class LocalAgentCollector(CollectorEngine):
    """로컬 소스 스캔 + 호스트 세션을 diff해 events/batch로 emit한다.

    세션 이벤트는 원래 도구 identity를 유지하고(session_id는 원래 키),
    호스트 세션 ``local:host:<hostname>``이 머신 생존 신호를 담당한다.
    usage_reported는 발생시키지 않는다(스냅샷의 토큰 계열을 None으로
    내려 엔진의 델타 계산을 비활성화 — 사용량 계량은 전용 커넥터 소유)."""

    tool = "local-agent"
    client_name = "local-agent"
    provider_family = "local"
    surface = "local-host"
    evidence = "local-host"
    event_prefix = "local-"
    session_cls = SessionSnapshot
    adapter_cls = LocalAgentAdapter

    def __init__(
        self,
        *,
        sources: list[LocalSource] | None = None,
        process_scanner: Callable[[], set[str]] | None = None,
        hostname: str | None = None,
        host_label: str | None = None,
        notifier: _FailureNotifier | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._sources = tuple(sources) if sources is not None else tuple(default_sources())
        self._process_scanner = process_scanner or scan_agent_processes
        self._hostname = hostname or _hostname()
        self._host_label = _host_label() if host_label is None else host_label
        # 서버 배치 상한 대응 — 소스×max_sessions 합산 세션 수가 커도
        # events/batch 422 거부로 롤백 루프에 빠지지 않게 청크 분할한다.
        self.http = _ChunkedHTTP(self.http)
        # 연속 POST 실패 추적 — 임계 도달 시 로컬 OS 알림/경고 1회/streak.
        self.http = _FailureTrackingHTTP(self.http, notifier or _FailureNotifier())

    # -- 스캔 -------------------------------------------------------------

    def _scan_sessions(self, now: float) -> list[SessionSnapshot]:
        states: list[SessionSnapshot] = []
        per_tool: dict[str, int] = {}
        any_decision = False
        any_working = False
        for src in self._sources:
            try:
                found = src.scanner(src.root, now, max_sessions=self.max_sessions)
            except Exception as e:  # 한 소스 실패가 전체 스캔을 죽이지 않게
                self._log.warning("local source %s scan failed: %s", src.name, e)
                continue
            count = 0
            for s in found or []:
                orig = str(getattr(s, "session_key", "") or "")
                if not orig:
                    continue
                # 내부 키에 도구 접두사 — 도구 간 session_key 충돌 방지.
                # 이벤트의 session_id/run_id는 _record에서 원래 키로 복원한다.
                s.session_key = f"{src.name}:{orig}"
                # 사용량 계량은 전용 커넥터가 단일 소유 — 이중 집계 방지로
                # 델타 계산 입력을 비운다(usage_reported 미발생).
                s.tokens_in = None
                s.tokens_out = None
                s.requests = None
                s.tool_calls = None
                if s.status == "decision":
                    any_decision = True
                elif s.status == "working":
                    any_working = True
                states.append(s)
                count += 1
            if count:
                per_tool[src.name] = count
        states.append(self._host_snapshot(now, per_tool, any_working, any_decision))
        return states

    def _host_snapshot(
        self,
        now: float,
        per_tool: dict[str, int],
        any_working: bool,
        any_decision: bool,
    ) -> SessionSnapshot:
        """머신 생존 신호용 항상-존재 호스트 세션.

        doing에 도구별 세션 수·감지 프로세스 요약을 실어 세션 이벤트 사이
        공백에서도 호스트 상태가 서버에 보이게 한다. status는 관측된
        세션의 최악 상태를 집계한다(decision > working > rest)."""
        try:
            raw_procs = self._process_scanner() or ()
        except Exception as e:
            self._log.warning("process scan failed: %s", e)
            raw_procs = ()
        # allowlist 재검증 — 주입된 스캐너가 임의 이름을 넣어도
        # AGENTCENTER_LOCAL_PROCESS_NAMES 기준을 벗어나지 않는다.
        allowed = _process_names()
        procs = sorted(
            {str(p).strip().lower() for p in raw_procs if str(p).strip().lower() in allowed}
        )[:20]
        if per_tool:
            sess_txt = " ".join(f"{k}×{v}" for k, v in sorted(per_tool.items()))
        else:
            sess_txt = "none"
        doing = _clip(
            f"sessions {sess_txt} · procs {','.join(procs) if procs else '-'}",
            80,
        )
        status = "decision" if any_decision else ("working" if any_working else "rest")
        # 세션키는 hostname만으로 안정적으로 유지하고, 사람용 라벨은
        # 제목에만 붙인다 — 라벨 변경이 ended/started 재생을 유발하지 않게.
        title = f"{self._hostname} ({self._host_label})" if self._host_label else self._hostname
        return SessionSnapshot(
            session_key=f"local:host:{self._hostname}",
            title=title,
            status=status,
            doing=doing,
            project=platform.system() or sys.platform,
            event_at=_iso(now),
        )

    # -- 레코드 identity ---------------------------------------------------

    def _record(
        self,
        state: SessionSnapshot,
        *,
        kind: str,
        occurred_at: str,
        status: str = "",
        usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """내부 키 ``<tool>:<external>``에서 서버 identity/session_id를 복원한다.

        session_id/run_id는 원래 external 키로 되돌려 보낸다 — 서버 측
        (agent, external_session_id) 해석이 전용 커넥터와 동일해지도록.
        알 수 없는 접두사(방어 경로)는 엔진 기본 identity와 내부 키를
        그대로 유지한다."""
        rec = super()._record(state, kind=kind, occurred_at=occurred_at, status=status, usage=usage)
        tool, _, external = str(state.session_key).partition(":")
        ident = _TOOL_IDENTITIES.get(tool)
        if ident is None:
            return rec
        client_name, provider_family, surface, evidence = ident
        external_id = external or str(state.session_key)
        rec["session_id"] = external_id
        rec["run_id"] = external_id
        rec["client_name"] = client_name
        rec["provider_family"] = provider_family
        rec["surface"] = surface
        rec["evidence"] = evidence
        return rec


def _load_local_env() -> None:
    env_file = os.environ.get("AGENTCENTER_LOCAL_AGENT_ENV")
    if env_file:
        load_env_file(Path(env_file))


def main() -> int:
    # --status는 env 검증·인스턴스 락·이벤트 emit 없이 즉시 리포트하고
    # 종료한다 — 실행 중 데몬과 무관하게 진단용으로 쓸 수 있어야 한다.
    if "--status" in sys.argv[1:]:
        _load_local_env()
        return _print_status()
    # launchd가 무한 append하는 stdout/stderr 로그의 크기 상한 가드 —
    # logging 설정 전에 수행해 회전 사실도 로그에 남길 수 있게 한다.
    _rotate_collector_log()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    _load_local_env()
    base_url = os.environ.get("AGENTCENTER_BASE_URL", "").strip()
    token = os.environ.get("AGENTCENTER_CONNECTOR_TOKEN", "").strip()
    if not base_url or not token:
        logger.error("AGENTCENTER_BASE_URL and AGENTCENTER_CONNECTOR_TOKEN are required")
        return 2
    state_path = _state_path()
    # 단일 인스턴스 보장 — launchd/cron 중복 기동 시 seq 기준선이
    # 서로를 덮어쓰지 않게 state 파일 옆 락을 잡는다.
    lock_fh = acquire_instance_lock(state_path.with_name(state_path.name + ".lock"), "local-agent")
    if lock_fh is None:
        return 3
    collector = LocalAgentCollector(
        base_url=base_url,
        token=token,
        data_dir=Path.home(),
        state_path=state_path,
        poll_seconds=_env_float("AGENTCENTER_LOCAL_POLL_SECONDS", 30.0),
        heartbeat_seconds=_env_float("AGENTCENTER_LOCAL_HEARTBEAT_SECONDS", 60.0),
        max_sessions=_env_int("AGENTCENTER_LOCAL_MAX_SESSIONS", 50),
    )
    collector.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
