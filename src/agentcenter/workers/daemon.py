"""worker 데몬 엔트리포인트 — `python -m agentcenter.workers.daemon`.

compose.yml의 `worker` 서비스가 실행한다. jobs 큐 lease 디스패처
(workers/dispatcher.py)를 주기적으로 돌려 등록된 kind의 job을 처리한다.

- kind 핸들러가 없는 job은 claim되지 않고 queued로 남는다 — 미구현
  작업을 소각하지 않는 dispatcher 계약을 그대로 따른다.
- 분석 격리: 이 프로세스는 api와 분리된 컨테이너에서 돌고, artifact
  볼륨은 읽기 전용으로만 마운트한다(compose.yml). 분석 임시 영역은
  컨테이너 로컬 — 호스트 경로를 마운트하지 않는다.
- 종료: SIGTERM/SIGINT 수신 시 현재 사이클 완료 후 종료.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import time

from ..config import Settings, configure_logging, database_dsn, get_settings
from ..ops.secrets import apply_contract_env
from ..store.db import Store
from .dispatcher import default_handlers, run_dispatch_cycle

logger = logging.getLogger("agentcenter.workers.daemon")

DEFAULT_POLL_SECONDS = 5.0


def _poll_seconds() -> float:
    raw = os.environ.get("AGENTCENTER_WORKER_POLL_SECONDS", "").strip()
    if not raw:
        return DEFAULT_POLL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        logger.warning("invalid AGENTCENTER_WORKER_POLL_SECONDS=%r — using default", raw)
        return DEFAULT_POLL_SECONDS
    return max(0.5, value)


def run_forever(
    store: Store,
    settings: Settings,
    *,
    poll_seconds: float | None = None,
    should_stop=None,
) -> None:
    """디스패치 루프 — poll_seconds 간격으로 run_dispatch_cycle 반복.

    should_stop()이 True를 반환하면 현재 사이클 완료 후 반환한다
    (테스트·시그널 핸들러 주입용)."""
    interval = poll_seconds if poll_seconds is not None else _poll_seconds()
    handlers = default_handlers(store, settings)
    logger.info(
        "worker daemon starting poll=%.1fs kinds=%s",
        interval,
        sorted(handlers.keys()),
    )
    stop = should_stop if should_stop is not None else (lambda: False)
    while not stop():
        try:
            stats = run_dispatch_cycle(store, handlers)
            if any(stats.values()):
                logger.info("dispatch cycle stats=%s", stats)
        except Exception:
            # 사이클 실패가 데몬을 죽이지 않는다 — 다음 폴에서 재시도.
            logger.exception("dispatch cycle failed")
        # 인터럽트 가능한 대기 — should_stop을 촘촘히 확인한다.
        deadline = time.monotonic() + interval
        while time.monotonic() < deadline and not stop():
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    apply_contract_env()
    settings = get_settings()
    configure_logging(settings)
    store = Store(database_dsn(settings))

    stopping = {"flag": False}

    def _handle(signum: int, _frame: object) -> None:
        logger.info("worker daemon received signal %s — finishing current cycle", signum)
        stopping["flag"] = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    try:
        run_forever(store, settings, should_stop=lambda: stopping["flag"])
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
