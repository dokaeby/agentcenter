"""정적 규칙 세트 버전 — scan_reports.rule_version에 기록되는 결합 키.

규칙 추가·변경·삭제 시 반드시 올린다 — 버전이 다르면 기존 scan 결과를
재사용하지 않는다(UT-014). 형식: rules-<semver>.
"""

RULE_SET_VERSION = "rules-0.4.0"
"""US4 정적 규칙 세트 버전 — rules/static.py의 5개 카테고리 규칙 세트.
규칙 추가·변경·삭제 시 반드시 올린다(0.1.0은 Phase 6 이전 플레이스홀더)."""
