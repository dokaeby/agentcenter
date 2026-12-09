# agentcenter Spec Kit 산출물 인덱스

이 디렉터리의 spec/plan/tasks는 `docs/v1.0.0/` 설계 문서 세트를 구현 단위로 분해한 것입니다.

**계약 우선순위**: 요구사항·API·DB·상태 계약의 단일 기준은 `docs/v1.0.0/`입니다. spec 문서와 v1.0.0 문서가 충돌하면 v1.0.0이 우선하며, spec을 수정해 정합성을 회복합니다. 구현 중 발견한 계약 변경은 v1.0.0 문서와 해당 spec을 함께 갱신합니다.

## Spec ↔ 문서 ↔ 마일스톤 매핑

| Spec | 범위 | 마일스톤/게이트 | 핵심 AC | v1.0.0 참조 문서 |
|---|---|---|---|---|
| [001-platform-foundation](001-platform-foundation/) | 인증·조직·머신·커넥터 등록, 작업큐/outbox/멱등, artifact 저장소 | M1 / G1 | AC-AUTH-01 | 01, 02, 04 §1·§2, 06, 07, 08, 10 |
| [002-asset-manager](002-asset-manager/) | 자산 import·AssetVersion, 인벤토리 스냅샷, README 분석, 위험 검사 | M2 / G2 | AC-SM-01~04 | 01, 02, 04 §3~§6, 06, 07, 08~10, 13 |
| [003-change-operations](003-change-operations/) | 승인 기반 변경, apply 권한 원장, 커넥터 명령 프로토콜, 취소·복구 | M3 / G3 | AC-AUDIT-01 | 03 §3.4, 04 §1.1·§11, 06, 07, 08, 10, 13 |
| [004-conflict-merge](004-conflict-merge/) | 중복·상충 검사, 머지 제안·revision, 다중 대상 적용 | M4 / G4 | AC-SM-05, AC-SM-06 | 03 §3.5, 04 §7~§8, 06, 07, 08, 10 |
| [005-agent-observability](005-agent-observability/) | 에이전트·Run·이벤트 정규화, heartbeat·연결 상태, SSE | M5 / G5 | AC-OBS-01, AC-OBS-02 | 03 §3.6, 04 §9~§10, 06, 07, 08, 10, 13 |
| [006-pilot-ops](006-pilot-ops/) | 배포·migration·비밀 주입, 백업·격리 복원, 검수·파일럿·운영 전환 | M6 / G6 | (IT-023 포함) | 03 §3.7·§4·§6, 12, 15, 16, 17 |
| [012-agent-runtime](012-agent-runtime/) | 에이전트 런타임(tool loop·세션 메모리·RAG·LangGraph·승인) — spec 자체가 계약(contracts/runtime-api.md) | — | spec.md US1~US5 | spec contracts/runtime-api.md, data-model.md |

## 의존 순서

```
001 (G1) → 002 (G2) → 003 (G3) → 004 (G4)
   └──────────→ 005 (G5) ──→ 006 (G6)
```

- 005의 이벤트 수집은 001의 커넥터 인증을 사용하지만 003의 변경 적용과는 독립 진행 가능(문서 §2: G2 분석·G5 수집 어댑터 연구는 G1 이후 분리 가능).
- 006은 M3~M5 산출물의 배포·복원·검수를 포함하므로 마지막 관문.

## 파일 구성 규칙

- 각 spec 디렉터리: `spec.md`(사용자 스토리·요구사항), `plan.md`(기술 계획), `tasks.md`(실행 태스크, WBS/UT/IT/UI ID 매핑)
- `NEEDS CLARIFICATION` 표기 항목은 v1.0.0 문서의 미정 항목(03 §6 등)과 연결됨 — 구현 전 결정 필요
- 신규 spec 추가 시 이 표에 행을 추가하고 번호를 이어간다
