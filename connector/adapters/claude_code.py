"""Claude Code CLI 관제 어댑터 — 참조 구현 (spec 005 US6, T046).

상태: UNVERIFIED — 실제 monitoring 경로의 필드 대조는 동의된 임시 환경의
실측 검수(IT-022 범위, 별도 승인 필요)가 선행돼야 한다. 이 모듈은
19_플랫폼_연동_가이드 §5.1의 원칙을 코드로 옮긴 것이다:

- 공식 monitoring 문서(code.claude.com/docs/en/monitoring-usage)가
  제공하는 이벤트만 정규화한다. 문서에 없는 필드는 수집하지 않는다.
- README 명령을 자동 실행하거나 버전별 경로를 하드코딩하지 않는다 —
  입력은 이미 수집 계층이 읽어온 정규화 레코드 dict다.
- 없는 값(실제 모델 ID·토큰 등)은 null/unknown으로 둔다.

입력 레코드 계약(감시 계층 → 어댑터):
  {
    "kind": "session_started" | "session_ended" | "run_state_changed" |
            "usage_reported" | 기타,
    "session_id": str, "run_id": str,
    "occurred_at": ISO8601 str,
    "status"?: str,          # run_state_changed 시도 상태
    "usage"?: {...},         # usage_reported 시 토큰
    "requested_model"?: str, "response_model"?: str|null,
    "evidence"?: str,
  }

출력: POST /events/batch 항목과 동일한 정규화 봉투.
"""

from __future__ import annotations

import uuid
from typing import Any

# 서버 RUN_STATUSES와 동일 enum — 어댑터가 아는 상태만 통과시킨다.
_KNOWN_STATUSES = {
    "unknown", "idle", "queued", "running", "waiting_input",
    "waiting_approval", "completed", "failed", "cancelled",
}

# kind → 이벤트 type 매핑. 미지 kind는 "custom:<kind>"로 보존(서버는
# 미지 type을 이력으로만 저장 — 투영 없음).
_KIND_TO_TYPE = {
    "session_started": "session_started",
    "session_ended": "session_ended",
    "run_state_changed": "run_state_changed",
    "run_completed": "run_completed",
    "run_failed": "run_failed",
    "run_cancelled": "run_cancelled",
    "usage_reported": "usage_reported",
}


class ClaudeCodeAdapter:
    """Claude Code monitoring 레코드 → 정규화 이벤트 봉투.

    source_epoch는 인스턴스당 1회 발급(프로세스 세대), source_sequence는
    단조 증가 — 서버의 역순 판정 근거가 된다."""

    client_name = "claude-code"

    def __init__(self, *, client_name: str | None = None) -> None:
        self.client_name = client_name or self.client_name
        self._epoch = uuid.uuid4().hex
        self._seq = 0

    @property
    def source_epoch(self) -> str:
        return self._epoch

    def normalize(self, record: dict[str, Any]) -> dict[str, Any]:
        """모니터링 레코드 1건 → events/batch 항목.

        알 수 없는 필드는 payload에 그대로 보존하지 않고 계약 필드만
        추출한다 — 원문 프롬프트·응답·개인 경로가 이벤트로 새지 않게
        하는 최소 수집 원칙(19 §5.1, T051 마스킹 경계)."""
        if not isinstance(record, dict):
            raise ValueError("record must be a dict")
        kind = str(record.get("kind") or "")
        etype = _KIND_TO_TYPE.get(kind, f"custom:{kind or 'unknown'}")

        self._seq += 1
        payload: dict[str, Any] = {"client_name": self.client_name}

        status = record.get("status")
        if isinstance(status, str) and status in _KNOWN_STATUSES:
            payload["status"] = status
        elif status is not None:
            # 미지 상태 문자열은 투영하지 않도록 버린다 — 서버 enum과
            # 불일치하는 값을 observed로 주장하지 않는다.
            payload["status"] = "unknown"

        for key in ("requested_model", "response_model", "model_label",
                    "snapshot_id", "provider_family", "surface"):
            v = record.get(key)
            if v is not None:
                payload[key] = v
        ev = record.get("evidence")
        if isinstance(ev, str) and ev:
            payload["evidence"] = ev

        usage = record.get("usage")
        if isinstance(usage, dict):
            # 토큰 키만 추출 — usage 원문에 프롬프트 등이 섞여 있어도
            # 계약 필드만 전달한다.
            payload["usage"] = {
                k: usage[k]
                for k in ("input_tokens", "output_tokens", "cached_tokens",
                          "estimated_cost", "currency", "pricing_version")
                if k in usage
            }

        return {
            "id": str(record.get("id") or f"{self._epoch}-{self._seq:06d}"),
            "occurred_at": str(record.get("occurred_at") or ""),
            "session_id": str(record.get("session_id") or ""),
            "run_id": str(record.get("run_id") or ""),
            "type": etype,
            "source_sequence": self._seq,
            "source_epoch": self._epoch,
            "payload": payload,
        }
