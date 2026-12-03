# Implementation Plan: workmateboard UI 이식 (관제센터 확장)

**Branch**: `007-workmate-ui-port` | **Date**: 2026-12-04 | **Spec**: [spec.md](spec.md)

## Summary

workmateboard `v2/src/features/`의 검증된 뷰 패턴을 agentcenter `web/`에 이식한다. 백엔드 API는 대부분 존재하므로 작업은 **프론트엔드 뷰 신설 + 필요한 경우 소규모 집계 API 보강**에 집중한다. 단계별(P1→P3) 진행, 각 단계는 독립 배포 가능.

## Technical Context

- **Language**: TypeScript/React (Vite SPA, `web/`), Python/FastAPI 백엔드
- **UI 패턴**: hash 라우팅(`#view`), 사이드바 `nav`/`nav-sub`, `panel`/`kpi-card`/`work-controls` 디자인 시스템, `useApi`/`apiGet`/`apiPost`
- **참고 소스**: `workmateboard/v2/src/features/{runs,approvals,monitor,sessionlog,audit,...}/index.tsx`
- **기존 뷰**: dashboard, #skills(SkillManager), #radar(SkillRadar), #usage(UsagePage)

## API 매핑 (조사 완료)

| 뷰 | 기존 API | 비고 |
|---|---|---|
| Runs | `GET /api/v1/runs`(cursor), `/runs/{id}`, `/events?run_id=` | 상태 필터 파라미터 확인 필요 |
| 승인 | `POST /api/v1/approvals/{id}/decisions` | 대기 목록은 runs `waiting_approval` 필터로 조달 가능 — approval 엔티티 별도 목록 API 있으면 우선 사용 |
| 세션 | `agent_sessions` store 존재 — `GET /api/v1/agents`가 session 힌트 포함, 전용 목록 API 없으면 runs 기반 집계 or 소규모 엔드포인트 추가 | 조사 결과에 따라 결정 |
| 실행 분석 | `/runs` + `/events` + `/usage/summary` 클라이언트 집계 | 신규 집계 엔드포인트 불필요 |
| 감사 | `GET /api/v1/audit-logs` (admin) | 존재 확인됨 |
| 머신/프로젝트 | `GET/POST /api/v1/machines`, `GET/POST /api/v1/projects` | 존재 확인됨 |
| Operations | operations.py 라이프사이클 라우터 | 엔드포인트 목록을 구현 시 확인 |

## 단계별 구현 (tasks.md와 1:1)

- **Stage A (P1)**: RunsPage(`#runs`) + ApprovalsPage(`#approvals`) — 관제센터 핵심 공백 해소
- **Stage B (P2)**: SessionsPage(`#sessions`) + MonitorPage(`#monitor` 실행 분석)
- **Stage C (P3)**: AuditPage(`#audit`) + InfraPage(`#infra` machines/projects) + OperationsPage(`#ops`)

각 Stage 완료 시 독립적으로 빌드·검증·커밋. 병렬 서브에이전트로 페이지 단위 구현, App.tsx 배선은 직렬.

## Constitution Check

- docs-as-contract: spec/plan/tasks 갱신 필수 ✓
- deny-by-default authz: audit/ops 뷰는 기존 API의 역할 요구를 그대로 따름 (UI에서 권한 우회 없음) ✓
- null≠0: 미수집 지표는 '–' 표시, 0 위장 금지 ✓
- idempotency: 승인 결정 POST는 `Idempotency-Key` 헤더 사용 ✓
