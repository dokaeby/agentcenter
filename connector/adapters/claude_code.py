"""Claude Code CLI 관제 어댑터 — 정규화 봉투 (spec 005 US6, T046).

상태: UNVERIFIED — 공식 monitoring 문서(code.claude.com/docs/en/
monitoring-usage) 기준 필드 대조는 동의된 임시 환경의 실측 검수
(IT-022 범위, 별도 승인 필요)가 선행돼야 한다. 이 모듈은 19_플랫폼_
연동_가이드 §5.1의 원칙을 코드로 옮긴 것이다:

- 확인된 필드만 정규화한다. 문서에 없는 필드는 수집하지 않는다.
- README 명령을 자동 실행하거나 버전별 경로를 하드코딩하지 않는다 —
  입력은 이미 수집 계층(connector/claude_code_collector.py)이 읽어온
  정규화 레코드 dict다.
- 없는 값(실제 모델 ID·토큰 등)은 null/unknown으로 둔다.

봉투 변환(kind→type 매핑, 상태 화이트리스트, usage 키 필터, source_
sequence/epoch, project_id)은 DevinAdapter와 동일 계약이므로 상속해
재사용한다 — client_name만 "claude-code"로 다르다.
"""

from __future__ import annotations

from connector.adapters.devin import DevinAdapter


class ClaudeCodeAdapter(DevinAdapter):
    """Claude Code monitoring 레코드 → 정규화 이벤트 봉투."""

    client_name = "claude-code"
