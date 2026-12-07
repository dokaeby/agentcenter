"""Codex CLI 관제 어댑터 — 정규화 봉투.

workmateboard `bridge_codex.py` 수집 의미론을 agentcenter 계약으로
포팅한 커넥터의 어댑터다. 봉투 변환(kind→type 매핑, 상태 화이트리스트,
usage 키 필터, source_sequence/epoch, project_id)은 DevinAdapter와
동일 계약이므로 상속해 재사용한다 — client_name만 "codex"로 다르다.

상태: UNVERIFIED — rollout jsonl/catalog 실측 필드 대조는 배포 전
검수 대상이다(19 §5.1).
"""

from __future__ import annotations

from typing import Any

from connector.adapters.devin import DevinAdapter


class CodexAdapter(DevinAdapter):
    """Codex CLI 모니터링 레코드 → 정규화 이벤트 봉투."""

    client_name = "codex"

    def normalize(self, record: dict[str, Any]) -> dict[str, Any]:
        event = super().normalize(record)
        client_name = record.get("client_name")
        if client_name in {"codex", "codex-desktop", "codex-unknown"}:
            event["payload"]["client_name"] = client_name
        return event
