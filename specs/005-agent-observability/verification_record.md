# spec 005 US6 — 실측 대조 검수 기록 (T048)

**상태: RUN — Codex CLI 조합 실측 완료(2026-12-04).** 동의된 환경은
사용자 본인 Windows PC와 WSL Ubuntu의 Codex CLI(App Server·exec)다.
나머지 조합(ChatGPT 앱·웹, Claude Code, Gemini, 미확인 버전)은
manual/unknown/investigating으로 유지한다 — fake adapter 성공만으로
`verified_auto`를 부여하지 않았다(FR-OBS-021).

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
| Codex CLI 0.173.0, Windows NT, App Server | run_state_changed | status=completed | App Server `turn.completed` | observed | 2026-12-04T07:13:02Z | 일치 |
| Codex CLI 0.173.0, Windows NT, App Server | run_state_changed | requested_model=gpt-6.2-sol | `codex exec -m` 요청 인자 | observed | 2026-12-04T07:13:02Z | 일치 |
| Codex CLI 0.173.0, Windows NT, App Server | run_state_changed | response_model=gpt-6.2-sol | rollout `turn_context.model` | observed | 2026-12-04T07:13:02Z | 일치 |
| Codex CLI 0.173.0, Windows NT, App Server | usage_reported | input 19,225 / cached 15,488 / output 5 | App Server usage.total | observed | 2026-12-04T07:13:02Z | 일치 |
| Codex CLI 0.173.0, Windows NT, App Server | occurred/received | source 07:13:02.086Z → 수신 07:13:02.160Z | evidence JSON 시각 필드 | observed | 2026-12-04T07:13:02Z | 일치 |
| Codex CLI 0.174.0, WSL Ubuntu, `codex exec`(파일 수집) | session+run_state_changed | status: 세션 idle / 턴 completed | rollout `task_complete` | observed | 2026-12-04 | 일치(턴 단위) |
| Codex CLI 0.174.0, WSL Ubuntu, `codex exec` | run_state_changed | response_model=gpt-6.2-sol | rollout `turn_context.model` | observed | 2026-12-04 | 일치 |
| Codex CLI 0.174.0, WSL Ubuntu, `codex exec` | usage_reported | input 17,208 / cached 13,696 / output 5 | rollout `token_count.total_token_usage` ↔ `GET /runs` | observed | 2026-12-04 | 일치 |
| Codex CLI 0.173.0, Windows NT, 파일 수집 `-m` 3종 | run_state_changed | requested_model=gpt-6.1-sol / gpt-6-luna / gpt-6-astra | `-m` 인자 ↔ `thread_settings_applied.thread_settings.model` | observed | 2026-12-04 | 일치(요청=관측) |
| Codex CLI 0.173.0, Windows NT, 파일 수집 `-m` 3종 | usage_reported | 세션별 누적 토큰 | `token_count.total_token_usage` ↔ `scan_codex` | observed | 2026-12-04 | 일치 |
| Codex 파일 수집(공통), 턴 모델링 | run_state_changed | 턴 run `external_run_id`=turn_id, status=completed | rollout turn_id ↔ `runs` 테이블 | observed | 2026-12-04 | 일치 |
| Codex 파일 수집, catalog 조인 | run_state_changed | ChatGPT 데스크톱 스레드의 response_model·토큰 | `codex.db local_thread_catalog` ↔ rollout 조인 | observed | 2026-12-04 | 일치 |

**evidence_ref**: App Server 단일 턴 원본 증거 `codex_stage1_evidence.json`
(로컬 보관, 토큰·원문 없음 — 모델·토큰·시각만). 나머지 행의 원본 증거는
각 rollout jsonl·`codex.db`·서버 `runs`/`events` 테이블이며 대조 내역은
`docs/v1.0.2/20_Windows_데모_진행기록.md`에 기록했다.

**주의(모델링 차이)**: 파일 수집의 세션 Run은 재개 가능 단위라
`task_complete` 후에도 `idle`을 유지하고, 턴 완료는 `run_id=turn_id`의
별도 Run이 `completed`로 기록한다. 세션 run의 usage_reported는 관측된
턴 토큰 합계를 뺀 잔여만 보내 이중 집계하지 않는다(턴 합계가 세션 총량보다
~0.4% 큰 실측 오차는 잔여가 흡수).

## 금지 사항

- 토큰·원문 대화·개인 경로·홈 경로를 증거로 수집·기록하지 않는다
  (T051/17 §8). 샘플 payload에 민감 필드 포함 여부를 먼저 검수한다
  (19 §7.1 telemetry 주의와 동일 원칙).
- 확인되지 않은 필드는 null/unknown으로 둔다 — 추측값을 observed로
  승격하지 않는다.
