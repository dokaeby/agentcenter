"""Gemini / Antigravity CLI 관제 어댑터 — 정규화 봉투.

workmateboard `bridge_gemini.py` 수집 의미론을 agentcenter 계약으로
포팅한 커넥터의 어댑터다. 봉투 변환(kind→type 매핑, 상태 화이트리스트,
usage 키 필터, source_sequence/epoch, project_id)은 DevinAdapter와
동일 계약이므로 상속해 재사용한다 — client_name만 "antigravity"로 다르다.

상태: UNVERIFIED — conversations/*.db(protobuf blob) 실측 필드 대조는
배포 전 검수 대상이다(19 §5.1). doing 텍스트는 blob에서 추출한
best-effort 문자열 조각이다.
"""

from __future__ import annotations

from connector.adapters.devin import DevinAdapter


class GeminiAdapter(DevinAdapter):
    """Gemini/Antigravity 모니터링 레코드 → 정규화 이벤트 봉투."""

    client_name = "antigravity"
