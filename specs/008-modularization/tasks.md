# Tasks: 모듈화 리팩터링

## Phase 1 — 횡단 관심사 + 프론트엔드 구조 (병렬)
- [ ] 1A. `api/crosscutting/` 추출: pagination(limit/cursor), errors 표준 매핑 — 라우터 공통 import로 교체
- [ ] 1B. 멱등키 자동 release: dependency/middleware 또는 guard 컨텍스트 매니저 — 수동 release 전수 제거 가능한 구조
- [ ] 1C. web/src `features/<name>/` 재배치: 페이지별 api.ts(엔드포인트·타입) + model.ts(순수 집계) 분리, App.tsx 라우팅 테이블 유지

## Phase 2 — 백엔드 대형 파일 분할 (병렬, 파일 단위)
- [ ] 2A. services/operations.py → operations/{state_machine,lifecycle,policy}
- [ ] 2B. services/recovery.py → recovery/{prepare,execute,verify}
- [ ] 2C. store/catalog_domain.py → store/catalog/{assets,versions,snapshots}
- [ ] 2D. api/routers/observability.py → observability/{agents,runs,events,usage,sessions}

## Phase 3 — 경계 강제
- [ ] 3A. import-linter(또는 아키텍처 테스트)로 계층 방향 강제
- [ ] 3B. 최종 전체 검증 + 배포
