# spec 005 US6 — 실측 대조 검수 기록 (T048)

**상태: NOT RUN** — 본 절차는 동의된 임시 환경(전용 테스트 머신/계정 또는
허용된 임시 프로젝트, 19 §5.1 opt-in)에서만 수행한다. 승인된 환경이
없으므로 실행하지 않았으며, 아래는 절차 문서화다.

## 절차

1. 대상 조합 1개 선택(예: Claude Code CLI + 확인된 버전).
   - 공식 monitoring 문서(code.claude.com/docs/en/monitoring-usage)에서
     대상 버전의 실제 제공 필드를 먼저 확정한다.
2. 커넥터(`connector/adapters/claude_code.py` 참조 구현 또는 동등물)를
   opt-in으로 기동하고 대표 시나리오 실행:
   - 세션 시작/종료, run 상태 전이(waiting_input·waiting_approval 포함),
     사용량 보고, 오류.
3. `GET /runs/{run_id}`의 각 필드를 원본 증거(플랫폼 로그·UI 표시)와
   대조한다:
   - `status` ↔ 실제 작업 상태
   - `requested_model`/`response_model` ↔ 실제 요청·응답 모델
   - `usage_records` 토큰 ↔ 플랫폼 제공 사용량
   - `occurred_at`/`received_at` ↔ 원본 시각 vs 서버 수신 시각
4. 필드별로 `evidence_ref`(원본 증거 위치)·확인 시각을 기록한다.
5. 결과를 `capability_records.evidence_ref`에 연결하되, **fake adapter
   성공만으로 `verified_auto`를 부여하지 않는다**(FR-OBS-021, 12 §9).
   미검증 조합(ChatGPT 앱·웹, Gemini 앱·웹, 미확인 버전)은
   manual/unknown/investigating으로 유지한다.

## 결과 기록란 (실행 시 기입)

| 조합(client, version, OS) | 이벤트 type | 필드 | 원본 증거 | evidence | 확인 시각 | 판정 |
|---|---|---|---|---|---|---|
| (미실행) | | | | | | |

## 금지 사항

- 토큰·원문 대화·개인 경로·홈 경로를 증거로 수집·기록하지 않는다
  (T051/17 §8). 샘플 payload에 민감 필드 포함 여부를 먼저 검수한다
  (19 §7.1 telemetry 주의와 동일 원칙).
- 확인되지 않은 필드는 null/unknown으로 둔다 — 추측값을 observed로
  승격하지 않는다.
