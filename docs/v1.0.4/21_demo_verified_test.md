# 로컬 수집기(`connector/`) 코드 검증 및 pytest 관리 기록 (v1.0.4)

| 항목 | 값 |
|---|---|
| 문서 버전 | 1.0.4 |
| 작성일 | 2026-12-08 |
| 대상 범위 | `connector/` 로컬 수집기, `scripts/compare_collector_equivalence.py`, `docs/v1.0.4/` 정합성 |
| 기준 문서 | `docs/v1.0.4/20_로컬수집기_demo_기능구현.md`, `docs/v1.0.4/19_플랫폼_연동_가이드_v1.0.4.md`, `docs/v1.0.4/08_단위_test_cases_v1.0.4.md` |
| 문서 목적 | 다른 AI 모델·작업자가 코드 결함, 문서 불일치, 필수 pytest 회귀 테스트를 한눈에 확인하고 수정·검증 상태를 지속적으로 관리하기 위한 기준 문서 |

---

## 1. 이 문서가 왜 필요한가

`connector/`는 여러 AI 도구(Claude, Codex, Gemini/Antigravity, Devin 등)의 로컬 로그를 읽어 서버로 전송하는 핵심 경로이며, 최근 C안(`source_registry.py` 도구 표 도입), `run_step` 공용화, `local_agent_collector`의 `usage_sources` 부분 허용 등 구조 변경이 집중적으로 이루어졌다.

이 과정에서 **코드 정적 검토로만 발견되는 결함**(예: 기존 단위 테스트가 통과하지만 실제 복합 시나리오에서 토큰이 이중 집계되는 버그)과 **문서-코드 간 불일치**가 생겼다. 이를 별도 관리 문서로 고정해 두어야:

1. **작업자/모델 교체 시 맥락 유실 방지:** 누가 이어받더라도 "무엇이 왜 위험하고, 어떤 테스트로 검증해야 하는지"를 재조사 없이 즉시 파악할 수 있다.
2. **수정 전·후 검증 상태 추적:** 코드 수정과 pytest 실행·통과 여부를 항목별로 기록해 "구현 완료"와 "검증 완료"를 혼동하지 않는다.
3. **회귀 방지:** 테스트가 빠진 영역(턴 토큰 억제, `run_step` 거부 롤백, 환경변수 누수 등)을 명시해 같은 결함이 재발하지 않게 한다.

---

## 2. 코드 수정 필요 항목 (우선순위별)

| ID | 우선순위 | 상태 | 대상 파일 | 요약 |
|---|---|---|---|---|
| CV-01 | P0 (치명적) | 수정완료 (2026-12-08, 미커밋) | `connector/local_agent_collector.py` | 비허용 소스의 `TurnSnapshot` 토큰 및 `tokens_cached` 미초기화로 턴 `usage_reported` 이중 집계 |
| CV-02 | P1 (중간) | 수정완료 (2026-12-08, 미커밋) | `connector/collector_common.py`, `connector/local_agent_collector.py`, `scripts/compare_collector_equivalence.py` | `run_step`의 `event_id`가 전용 수집기와 `local_agent_collector`에서 서로 다름 |
| CV-03 | P1 (중간) | 수정완료 (2026-12-08, 미커밋) | `connector/collector_common.py` | `_emit_steps()`가 HTTP 200 응답 내부의 개별 `rejected`/`conflict`를 무시하고 발송 완료 처리 |
| CV-04 | P1 (중간) | 완료(T04 unknown/conflict) | `connector/source_registry.py`, `tests/unit/test_source_registry.py` | Claude 기본 `surface`/`evidence`가 구버전 값(`claude-code`)으로 잔존 |
| CV-05 | P1 (중간) | 수정완료 (2026-12-08, 미커밋) | `connector/codex_collector.py` | `scan_codex`가 오래된 모든 `.jsonl` 파일을 매 30초 폴링마다 최대 512KB씩 읽고 파싱 |
| CV-06 | P2 (사소) | 수정완료 (2026-12-08, 미커밋) | `connector/pc_collector.py` | `subprocess.run(["ps", ...])` 직접 호출로 Ruff `S607` 경고 잔존 |
| CV-07 | P2 (사소) | 수정완료 (2026-12-08, 미커밋) | `connector/codex_collector.py` | probe rollout 스킵 시 `local_thread_catalog` 행이 `codex-unknown` 세션으로 fall-through 생성 가능 |
| CV-08 | P2 (사소) | 확인 완료·유지(T05) | `connector/source_registry.py` | `devin`의 `session_cls`가 `DevinSessionState` 대신 `SessionSnapshot`으로 설정됨 |
| CV-14 | P1 (중간) | 진행 중(Antigravity, 사용자 확인; 프런트 필터 적용) | `connector/scanners/codex.py`, `src/agentcenter/store/observability/sessions.py`, `src/agentcenter/api/routers/observability/_common.py` | Codex rollout 첫 사용자 메시지의 시스템 주입 블록(`# AGENTS.md instructions...`)이 `title`로 채택돼 `local_thread_catalog.display_title`이 무시되고, `/api/v1/sessions`가 세션 `title`을 반환하지 않음 |

### 상세 내용 및 수정이 필요한 이유

#### CV-01. [P0] `local_agent_collector`의 usage 억제가 턴(`TurnSnapshot`) 토큰을 누락
- **근거:** `connector/local_agent_collector.py` (L1604-L1608), `connector/collector_common.py` (L1218-L1272)
- **현상:** `src.name not in self._usage_sources` 분기에서 `s.tokens_in`, `s.tokens_out`, `s.requests`, `s.tool_calls`만 `None`으로 지우고, `s.tokens_cached`와 `s.turns` 내부 각 `TurnSnapshot`의 `tokens_in`/`tokens_out`/`tokens_cached`는 지우지 않는다.
- **왜 필요한가:** `collector_common.py`는 세션 레벨 `usage_reported`만 건너뛰고(`resid_committed = None`, `remaining = None`), 턴별 `usage_reported` 루프(L1218)는 그대로 실행한다. 따라서 `local_agent_collector`를 기본 설정(또는 `AGENTCENTER_LOCAL_USAGE_SOURCES=claude`)으로 실행하면서 전용 `codex_collector`를 함께 돌리면 **Codex 턴 토큰이 억제되지 않고 서버에 이중 집계**된다.
- **수정 방향:** 비허용 소스에서 `s.tokens_cached = None`과 함께 `s.turns` 각 턴의 `tokens_in = tokens_out = tokens_cached = None`을 초기화한다.

#### CV-02. [P1] `run_step`의 `event_id`가 전용 수집기와 `local_agent_collector`에서 불일치
- **근거:** `connector/collector_common.py` (L957-L980), `scripts/compare_collector_equivalence.py` (L94-L107)
- **현상:** `_emit_steps()`가 `eid = f"step:{skey}:{step['step_key']}"[:256]`을 생성한다. `LocalAgentCollector`는 내부 키 `skey = "<tool>:<orig>"`를 쓰므로 전용 수집기(`step:<orig>:<step_key>`)와 다른 `event_id`가 나온다. 비교 스크립트의 `key(e)`는 `e["id"]`를 제외해 이를 감지하지 못했다.
- **왜 필요한가:** 전용 수집기에서 `local_agent_collector`로 전환할 때 활성 세션의 `run_step`이 서버 dedupe에 걸리지 않고 중복 기록될 수 있다.
- **수정 방향:** `_record()`로 복원된 `rec["session_id"]` 기준으로 `eid`를 만들거나, 의도된 차이라면 문서와 비교 스크립트에 명시한다.

#### CV-03. [P1] `_emit_steps()`가 배치 내부 개별 거부(`rejected`/`conflict`)를 검증하지 않음
- **근거:** `connector/collector_common.py` (L986-L993)
- **현상:** `_cycle_states()`는 HTTP 200 응답이라도 `results`에 `rejected`/`conflict`/`unresolved`가 있거나 항목 수가 불일치하면 롤백·재시도하지만, `_emit_steps()`는 `post_batch(events) is None`만 검사하고 `self._emitted_steps`에 확정한다.
- **왜 필요한가:** 일시적 서버 거부나 부분 실패 시 해당 `run_step` 이벤트가 영구 유실되며, 20번 문서에서 확립한 "부분 거부 시 롤백 후 재시도" 원칙과 어긋난다.
- **수정 방향:** `_emit_steps()`에서도 `results`의 항목별 `status`를 검사해 거부 시 `_emitted_steps`에 넣지 않고 seq를 롤백한다.

#### CV-04. [P1] `source_registry.py`의 Claude 기본 `surface`/`evidence`가 구버전 값(`claude-code`)
- **근거:** `connector/source_registry.py` (L105-L119), `tests/unit/test_source_registry.py` (L17), `docs/v1.0.4/20_로컬수집기_demo_기능구현.md` (L13, L176, L429)
- **현상:** Claude CLI의 신규 출처는 `claude-cli`이나, `TOOL_SPECS["claude"]`의 기본 `surface`/`evidence`는 여전히 옛 값 `claude-code`다.
- **왜 필요한가:** 평소엔 `scan_claude`가 세션별 값을 채우지만, 구버전 `state.json`에서 `session_ended`를 재구성하거나 fallback 경로를 탈 때 옛 값 `claude-code`가 전송된다. 또한 20번 문서 L429 설명(`claude-code`/`claude-cli`)과 코드가 어긋난다.
- **수정 방향:** `claude-cli`로 변경할지 호환성상 유지할지 결정 후 코드·테스트(`GOLDEN`)·문서를 일치시킨다.

#### CV-05. [P1] `scan_codex`의 과거 `.jsonl` 전수 읽기 성능 리스크
- **근거:** `connector/codex_collector.py` (L270-L292, L639-L650)
- **현상:** Windows 데스크톱 mtime 지연(~65분) 대응으로 일반 `.jsonl`의 사전 mtime 필터를 제거해, 오래된 과거 `.jsonl` 파일까지 매 폴링(30초)마다 최대 512KB씩 읽고 JSON 파싱한다.
- **왜 필요한가:** 장기간 사용 시 `~/.codex/sessions`에 수백~수천 개 파일이 쌓여 디스크 I/O와 CPU 부하가 선형 증가한다.
- **수정 방향:** 넉넉한 mtime 상한(예: 24시간) 사전 필터 또는 `(path, mtime, size)` 캐시를 적용한다.

#### CV-06~08. [P2] 린트 및 엣지 케이스
- **CV-06 (`connector/pc_collector.py` L1116):** `subprocess.run(["ps", ...])` → `shutil.which("ps")`로 교체해 Ruff `S607` 해소.
- **CV-07 (`connector/codex_collector.py` L731-L758):** `rollout_path`가 AgentCenter health check probe여서 `_scan_rollout`이 `None`을 반환해도 `local_thread_catalog` 행이 `codex-unknown` 세션으로 추가될 수 있음 → probe 여부 구분 검토.
- **CV-08 (`connector/source_registry.py` L151-L166):** `devin`의 `session_cls` 일관성 확인(`SessionSnapshot` vs `DevinSessionState`).

---

## 3. 문서(`docs/v1.0.4`) 정합성 보완 항목

| ID | 상태 | 대상 문서 | 불일치 내용 | 왜 필요한가 |
|---|---|---|---|---|
| DOC-01 | 미수정 | `docs/v1.0.4/19_플랫폼_연동_가이드_v1.0.4.md` (L85-L89, L232) | Claude 서버·화면 실측 "미완료" 표기 잔존, `source_registry.py` 도구 표 구조 미반영 | 다른 작업자가 19번 문서만 읽고 이미 완료된 실측을 재수행하거나 옛 어댑터 구조로 수정하는 실수 방지 |
| DOC-02 | 미수정 | `docs/v1.0.4/08_단위_test_cases_v1.0.4.md` (L209) | `test_source_registry.py` 및 최신 수집기 테스트 건수 미반영 | 단위 테스트 커버리지 기준표의 신뢰성 유지 |
| DOC-03 | 미수정 | `docs/v1.0.4/20_로컬수집기_demo_기능구현.md` (L429, L444) | L444에 이후 정정된 구 표현("Codex 이식 필요") 잔존, L429의 기본 `surface` 표기 불일치 | 인수인계 문서 내부 모순 제거 |
| DOC-04 | 미수정 | `docs/v1.0.4/18_화면설계서_v1.0.4.md` (§1, §1.2, §3, §3.4~3.5, §3.8~3.9) | 커맨드 센터 테마·관제센터 3영역 심플화(`WorkTable` 모델 열·5행 스크롤)·사이드바 `세션 내역` 통합·작업 상태 7종 통일·차트 단위/날짜(`MM/DD`) 미반영 | T17·T27 UI 개편 결과를 T24에서 화면설계서 계약과 일치시켜야 함 |

---

## 4. pytest 검증 및 추가 테스트 계획

### 4.1 신규로 반드시 추가해야 할 회귀 테스트

| ID | 상태 | 대상 테스트 파일 | 테스트 목적 | 왜 필요한가 |
|---|---|---|---|---|
| PT-01 | 통과 (2026-12-08) | `tests/unit/test_local_agent_collector.py` | `usage_sources=["claude"]`일 때 `codex` 스냅샷에 `turns=[TurnSnapshot(..., tokens_in/out/cached)]`가 있어도 `usage_reported`가 0건인지 검증 | 기존 테스트(L168-L219)는 세션 레벨 토큰만 확인해 CV-01(턴 토큰 이중 집계)을 놓쳤음 |
| PT-02 | 통과 (2026-12-08) | `tests/unit/test_local_agent_collector.py` | `_emit_steps()`에서 HTTP 200 내 `status="rejected"` 반환 시 `_emitted_steps` 미확정·seq 롤백 검증 및 `event_id` 일관성 검증 | CV-02, CV-03 수정 검증 및 `run_step` 유실/중복 회귀 방지 |
| PT-03 | 통과 (2026-12-08) | `tests/unit/test_phosphor_collector.py` | `test_payload_shape`의 전체 테스트 실행 시 환경변수 누수 원인 격리 (`monkeypatch`) | 전체 pytest 배치 실행 시 순서 의존 실패(20번 문서 L503, L539 기록) 제거 |
| PT-04 | 통과 (2026-12-08) | `tests/unit/test_codex_collector.py` | 과거 `.jsonl` 필터링(CV-05 수정 시) 및 probe+catalog 조합(CV-07 수정 시) 회귀 테스트 | 성능 최적화 후에도 mtime 지연 데스크톱 rollout이 누락되지 않음을 보장 |

### 4.2 수정 후 실행해야 할 기존 pytest 범위

1. **수집기·어댑터 단위 테스트:**
   - `tests/unit/test_source_registry.py`
   - `tests/unit/test_local_agent_collector.py`
   - `tests/unit/test_claude_code_collector.py`
   - `tests/unit/test_codex_collector.py`
   - `tests/unit/test_gemini_collector.py`
   - `tests/unit/test_devin_collector.py`
   - `tests/unit/test_local_session_sources.py`
   - `tests/unit/test_pc_collector.py`
   - `tests/unit/test_phosphor_collector.py`
2. **계약·통합 테스트:**
   - `tests/contract/test_observability_adapter_contract.py`
   - `tests/integration/test_observability.py`
3. **정적 검사:**
   - `ruff check connector/ tests/unit/test_*collector*.py tests/unit/test_source_registry.py`
   - `git diff --check`

### 4.3 Windows 실행 시 주의사항

- 시스템 임시 폴더 권한 문제 회피를 위해 `TEMP`/`TMP`를 프로젝트 내부 `data/test-runs`로 지정하고 `--basetemp` 및 `-p no:cacheprovider`, `python -X utf8` 사용을 권장한다.
- `tests/unit/test_local_agent_collector.py`의 `os.symlink` 테스트 3건(L830, L862, L880)은 Windows 개발자 모드가 꺼져 있으면 권한 오류로 실패한다.

```powershell
$env:TEMP = "c:\TeamProject_2\agentcenter\data\test-runs"
$env:TMP  = "c:\TeamProject_2\agentcenter\data\test-runs"
uv run --python 3.12 --extra dev python -X utf8 -m pytest -p no:cacheprovider --basetemp data/test-runs/bt -q `
  tests/unit/test_source_registry.py `
  tests/unit/test_local_agent_collector.py `
  tests/unit/test_claude_code_collector.py `
  tests/unit/test_codex_collector.py `
  tests/unit/test_gemini_collector.py `
  tests/unit/test_devin_collector.py `
  tests/unit/test_local_session_sources.py `
  tests/unit/test_pc_collector.py `
  tests/unit/test_phosphor_collector.py `
  tests/contract/test_observability_adapter_contract.py `
  tests/integration/test_observability.py
```

---

## 5. 관리 및 갱신 규칙 (다른 모델·작업자용)

1. 항목을 수정하면 표의 `상태`를 `미수정` → `수정완료(커밋 해시/날짜)`로 갱신하고, 실행한 pytest 결과(통과·실패·스킵 수)를 아래 이력에 남긴다.
2. 테스트를 실제로 실행하지 않고 `통과`로 표기하지 않는다.
3. 새로운 수집기 결함이나 테스트 공백이 발견되면 `CV-09`, `PT-05` 형식으로 이어서 추가한다.

### 검증 이력

| 날짜 | 작업자/모델 | 수행 내용 | 결과 |
|---|---|---|---|
| 2026-12-08 | 코드 검증 (정적 리뷰) | `connector/` 전체 및 `docs/v1.0.4/` 대조 검토, 초기 체크리스트 작성 (수정·pytest 미실행) | CV-01~08, DOC-01~03, PT-01~04 식별 |
| 2026-12-08 | 1단계 수정 (CV-01 · PT-01) | `local_agent_collector.py` 비허용 소스의 `tokens_cached` 및 `turns` 토큰 초기화, `test_cycle_suppresses_turn_usage_and_cached_tokens_for_unlisted_source` 추가 | pytest 6개 파일 **216 passed, 2 skipped**, `ruff check` 통과 |
| 2026-12-08 | 2단계 수정 (CV-02 · CV-03 · PT-02) | `_step_session_id`로 `run_step` `event_id`를 외부 세션 id 기준으로 통일, `_validate_batch_results` 공용화로 `_emit_steps` 개별 거부 롤백 추가, 비교 스크립트 `run_step` id 비교 보강, `test_run_step_rejected_in_200_rolls_back_and_retries` 추가 | pytest 8개 파일 **230 passed, 2 skipped**, `ruff check` 통과 |
| 2026-12-08 | 3단계 수정 (CV-05 · CV-06 · CV-07 · PT-03 · PT-04) | `codex_collector.py`: 일반 `.jsonl`에 24h mtime 상한(`_CODEX_JSONL_MAX_STALE_SECONDS`) 추가(catalog 조인은 제외), `_scan_rollout_ex`로 probe를 구분해 probe에 대응하는 catalog 행 스킵. `pc_collector.py`: `shutil.which("ps")` + `# noqa: S603`(S607 해소, ps 없으면 fail-open). PT-03 근본 원인은 `UsageHudCollector._detected()`가 호스트의 프로바이더 API 키 환경변수·키체인을 `detected`에 합치는 것 — `test_phosphor_collector.py`에 autouse 격리 픽스처 + 검증 테스트 2건, `test_codex_collector.py`에 PT-04 테스트 4건, `test_pc_collector.py`에 ps 부재 테스트 1건 + which 목 보강 | pytest 10개 파일 **291 passed, 2 skipped**, `ruff check` 통과. 실제 키 환경변수(`OPENAI_API_KEY`·`GEMINI_API_KEY`)를 설정한 상태에서 `test_ops_secrets`·`test_ops_backup_restore`·`test_phosphor_collector` 순서 실행 46 passed, 1 skipped. **미확인:** `tests/unit` 전체 일괄 실행은 약 2분간 진행이 멈춰 취소했다(원인 미조사, 이번 변경과 무관한 수집기 외 테스트 여부도 미확인). 또한 다른 작업자가 `connector/codex_collector.py`(Codex 프로세스 분류)와 `src/`·`web/`을 동시에 수정 중이어서 커밋 범위를 확인해야 한다 |

## T02 추가 결함·회귀 검사 — 고정 단계 이벤트 재전송 (2026-12-08)

| ID | 상태 | 대상 | 확인한 문제·검증 |
|---|---|---|---|
| CV-09 | 수정·Windows 데모 적용 완료 (2026-12-08, 미커밋) | collector_common.py, services/ingestion.py | 고정 run_step ID에 스캔 창 순번(attempt)·현재 세션 모델/제목이 섞여 재시작 때 충돌. 새 전송은 가변 세션 필드를 제외하고 attempt=null. 구형 기록은 같은 세션·Run·정규 단계 ID 및 같은 핵심 payload일 때만 duplicate 인정. 기존 DB 행·해시는 보존 |
| PT-05 | 통과 (2026-12-08) | test_codex_collector.py, test_observability.py 및 기존 Claude/Gemini 단계 검사 | 창 이동·재시작·모델/제목/프로젝트 변경 뒤 payload 동일, 구형/새 수집기 혼용, 상태/결과/시각/출처/알 수 없는 필드 변경 거부, 다른 세션/Run/이벤트 유형 거부, 저장 원본 불변 |

- `test_step_payload_stable_after_restart_window_and_model_change`와 `test_legacy_step_replay_ignores_only_volatile_metadata`를 추가했다. 기존 3종 단계 검사는 임의 순번 대신 attempt=null을 확인하도록 바꿨다. 원본 스캐너의 내부 순번은 남겨 키 생성 호환을 보존하지만 공통 전송 경로에서 재시도 횟수로 내보내지 않는다.
- 1차 관련 5개 파일: **221 passed, 3 skipped**. 추가 계약·관측·계층 검사 6개 파일: **51 passed**. 합계 **272 passed, 3 skipped**이며 전체 저장소 검사 결과는 아니다. Windows TEMP/TMP·basetemp를 프로젝트 data/test-runs로 지정하고 -p no:cacheprovider, python -X utf8 사용. 확장 검사 첫 명령은 두 파일을 integration 폴더로 잘못 지정해 실행 0건이었고 실제 unit 경로로 수정한 뒤 위 결과를 얻었다.
- 관련 변경 파일 Ruff check·git diff --check 통과. 웹 코드는 T02에서 수정하지 않았고 웹 검사는 다시 실행하지 않았다. 동시에 존재하던 web 스타일 변경은 다른 작업으로 보존했다.
- 실제 원본 가짜 전송 대조: Codex 기존 9건 및 Claude 기존 46건이 구형 호환 duplicate로 판정됐고 현재 표본의 잔여 충돌 0건, Claude 신규 1건이었다. 실제 운영 전송 없이 먼저 대조했다.
- 운영 적용·재시작·로그 실측과 한계는 [20번 T02 수정 기록](20_로컬수집기_demo_기능구현.md), 작업 상태는 [22번 T02](22_demo_TODO_list.md)에 기록한다. CV-02·03의 기존 완료 이력은 수정하지 않는다.

## T25 로그 순환 저장 — CV-10 / PT-06 (2026-12-08)

| ID | 상태 | 대상 | 내용 |
|---|---|---|---|
| CV-10 | 수정·Windows 적용 완료, 미커밋 | source_registry.py, register_windows_local_agent_task.ps1 | Windows Codex·Local Agent의 무제한 로그 기록에 5MiB·백업 3개 크기 기반 순환 적용. Codex 고정 파일 사용, 기존 날짜별 로그는 보존 |
| PT-06 | 통과 | tests/unit/test_source_registry.py | 실제 회전·최신 내용·백업 3개·재시작 append·UTF-8·Windows 고정 로그 기본값 검증 |

- 신규 검사: test_rotating_log_handler_bounds_retention_and_appends_after_restart, test_windows_codex_uses_fixed_rotating_log.
- 소스 표 16 passed. 이를 포함한 관련 3파일(source_registry, codex_collector, local_agent_collector) **150 passed, 2 skipped**. 전체 저장소 검사 결과가 아니며 16개를 별도로 합산하지 않는다.
- Ruff check·PowerShell Parser 구문 검사·git diff --check 통과. 운영 작업 정의의 rotating_log_handler 및 실제 고정 파일 기록을 재시작 후 확인했다.
- 실기 로그는 아직 5MiB 미만이다. 작은 상한을 이용한 실제 파일 회전 자동 검사로 보관 동작을 검증했고 장시간 운영 임계치 도달은 미검증이다. 기존 과거 로그·WSL·API·node 로그는 이번 범위 밖이다. 적용 근거·백업은 [20번 T25 기록](20_로컬수집기_demo_기능구현.md) 참조.

## T07 Claude·T08 Antigravity 네이티브 실행 판별 (2026-12-08)

| ID | 상태 | 대상 | 내용 |
|---|---|---|---|
| CV-11 | 구현·Windows 적용 완료, 일부 실측 미검증 | collector_common.py, claude_code_collector.py, source_registry.py, observability_ingest.py | Claude 앱·내장 Code·독립 네이티브 CLI 구분. 알려진 경로·부모 관계만 근거로 사용, 모호하면 unknown |
| CV-12 | 구현·Windows 적용 완료, 일부 실측 미검증 | gemini_collector.py와 공통 관측 경로 | Antigravity 앱·agy CLI·내부 서버 구분. T07 검사 후 진행 |
| PT-07 | 통과 | test_claude_code_collector.py, test_source_registry.py, test_observability.py | 앱·CLI·동시·내장·불완전 조사·접근 미상·순환 부모·관리형 버전 파일명·한 번의 프로세스 조회·서버 상태/만료 |
| PT-08 | 통과 | test_gemini_collector.py와 공통 서버 검사 | 앱·agy·동시·셸에서 시작한 앱·보조 서버·경로 미상·실제 agy --help 실행/종료 관측 |

- 최종 9파일: **276 passed, 3 skipped**. 파일: test_claude_code_collector, test_gemini_collector, test_source_registry, test_codex_collector, test_local_agent_collector, test_collector_foundation, test_observability_adapter_contract, integration/test_observability, architecture/test_layering. 전체 저장소 검사와 구분한다. T07 중간 81/1, T08 중간 184/3, 최종 직전 275/3은 이력이며 중복 합산하지 않는다.
- Ruff check·git diff --check 통과. 신규 .py 파일 없이 기존 검사 파일에 분기를 추가했다. Windows TEMP/TMP·basetemp를 data/test-runs로 지정하고 -p no:cacheprovider 및 -X utf8로 실행했다.
- 프로세스 조회는 Windows 네이티브 목록·실행 경로·부모 관계만 사용한다. 원본 경로·PID·인자·대화는 서버에 전송하지 않는다. 모호한 경로는 셸에서 시작됐다는 이유만으로 CLI라 확정하지 않는다. 실패·미지원 OS는 unknown이다.
- 실제 Claude Store 앱과 내장 Code를 별도 CLI로 오탐하지 않았다. 독립 Windows Claude CLI는 찾지 못해 실제 실행 실측은 미검증이다. agy 1.5.23의 --help를 실행해 CLI running→stopped, 앱 running 유지 확인(새 AI 요청 없음).
- 실제 API는 Windows Claude Desktop·Antigravity Desktop running이며 기존 Codex 판별 유지. 없는 CLI 에이전트 행은 생성하지 않았다. 사용 중인 앱 종료/재실행·다른 설치/래퍼·장시간·재로그인/재부팅·WSL 판별·브라우저 직접 대조는 미검증. [20번 상세](20_로컬수집기_demo_기능구현.md), [22번 인수인계](22_demo_TODO_list.md) 참조.

## T17 · T27 웹 UI 개편 및 세션 타이틀 실측 검증 기록 (2026-12-08)

| 구분 | 상태 | 대상 | 내용 |
|---|---|---|---|
| UI-T17·T27 | 구현·전체 웹 검사·정적 빌드 완료 (미커밋) | `web/index.html`, `web/src/styles/*.css`, `web/src/App.tsx`, `web/src/api/metrics.ts`, `web/src/components/{common,charts,KpiCards,WorkTable,MetricPanels}.tsx`, `web/src/features/{sessions,runs,usage}/*`, `web/src/i18n/{ko,en}.ts` | 매트 다크 슬레이트-틸 테마, 메인 3영역 심플화, `WorkTable` 모델 열 추가·데스크톱 표시명 개선(T17)·5행 고정 내부 스크롤, 사이드바 `세션 내역` 통합·정상 타이틀 매칭/오염 필터, 작업 상태 7종 통일, 차트 단위 명시·축 확대·`MM/DD` 날짜 포맷 |
| WT-01 | 통과 (2026-12-08) | `web/src/**/*.test.ts*` (전체 21개 파일) | 한·영 사전 키 대칭, `cleanSessionTitle`·`latestTitleBySession` 오염 문구 필터링, `MM/DD` 차트 날짜 라벨, 통일 상태 라벨 포함 **333 passed (실패 0)** |

- 정적 검사·빌드: `npx.cmd tsc --noEmit` 오류 0건, `npm.cmd run build`(`vite build` → `web/dist` 갱신) 통과, `git diff --check -- web/` 통과.
- 실측 발견(`CV-14`): 데모 DB 최근 30세션의 `events.payload.title` 감사에서 Antigravity(10/10)·Claude(7/8)는 정상이나 Codex(11건)가 `# AGENTS.md instructions...` 시스템 문구로 오염되어 있고 `/api/v1/sessions`가 `title`을 내리지 않음을 확인했다. `web/`에서는 `cleanSessionTitle` 필터와 `type=run_state_changed`·`session_started` 매칭으로 우선 방어했으며, 스캐너·서버 쿼리 보정은 `CV-14`로 관리한다.
- 백엔드(`src/`), 수집기(`connector/`), 운영 서비스는 일절 수정하지 않았다. `18_화면설계서_v1.0.4.md` 정합화(`DOC-04`)는 `1208-T24`에서 수행한다.

## T09 WSL/Linux CLI 실행 판별 — CV-13 / PT-09 (2026-12-08)

| ID | 상태 | 대상 | 내용 |
|---|---|---|---|
| CV-13 | 구현·WSL 적용·현재 실행 실측 완료 | process_snapshot.py, scanners/{codex,claude,gemini}.py, source_registry.py | /proc status/exe 단일 스냅샷·OS별 판별, Codex 독립 CLI/데몬 구분, Claude 버전 경로·agy CLI 확인, 데스크톱 추정 금지 |
| PT-09 | 통과 | 기존 4종 단위 검사와 관측 통합 검사 | 정상·미실행·불완전·접근 실패·임의 경로·프로세스 종료 경합·한 번의 목록·Windows/Linux 머신 상태 격리 |

- 최종 관련 9파일 **298 passed, 3 skipped**, Ruff check·git diff --check 통과. 중간 T09a 85/2, T09b 68/0, T09c 118/0은 겹치는 검사이므로 합산하지 않는다. 파일 범위는 Codex/Claude/Gemini/source_registry/local_agent/collector_foundation 단위 검사, observability_adapter_contract, integration/test_observability, architecture/test_layering이다.
- 실제 WSL Python 3.14.4에서 source와 배포 대상 코드를 각각 import해 codex·claude-code·antigravity running을 단언했다. Windows 데스크톱 세 개는 Linux 판별에서 unknown으로 유지한다. Windows 머신의 기존 running은 실제 API 및 통합 검사에서 보존됨을 확인했다.
- WSL 수집 서비스 2개만 재시작하고 실제 CLI 464·792·890 PID는 보존했다. API의 세 Linux CLI online/running, 기존 사용량 489행 불변, 조회 시점 새 7행은 Windows 활동임을 대조했다. 실제 CLI 종료는 하지 않아 미실행은 모형 검증이다.
- T26 구조 이관을 보존하고 새 scanners/와 호환 진입점을 포함해 WSL 10개 파일을 동기화했다. 백업·실측·상태 보존 근거는 [20번 T09](20_로컬수집기_demo_기능구현.md), 진행 상태는 [22번](22_demo_TODO_list.md)에 기록한다.
- 전체 저장소·실브라우저·장시간·재부팅·자동 시작·다른 설치/래퍼·macOS 검증은 이번 범위 밖이다. T14 잔여 검증은 완료로 변경하지 않는다.

### PT-09 후속 — 실제 CLI 종료 검증 (2026-12-08)

사용자가 WSL CLI 세 개를 종료한 뒤 17:44:05 KST 관측/API에서 codex·claude-code·antigravity 모두 stopped, 연결 online을 확인했다. /proc 재조회에서도 세 이름의 프로세스가 없고 배포 판별기는 stopped였다. 실제 브라우저의 WSL 머신 필터는 활성 에이전트 0(전체 머신 3, Windows 앱 유지)이었다. 따라서 실제 종료 전환 미검증은 이 범위에서 해소됐다. pytest 재실행·코드 변경은 없다. 종료 시각을 계측하지 않아 정확한 지연 시간은 미검증이다. 작업 표의 과거 Run 실행 중/세션 수는 남는 별도 표시 문제로 확인했고 자동 종결하지 않았다. 각 CLI 개별 카드의 미실행 문구를 확인한 것이 아니라 API 개별 상태와 화면 집계를 대조한 결과다.


## T03 전체 단위 검사 재현 조사·T05/CV-08 확인 (2026-12-08)

| 대상 | 결과 | 근거·남은 사항 |
|---|---|---|
| T03 과거 약 2분 정체 | 미재현·검토 대기 | 상세 진행·30초 스택 출력 설정으로 세 번 종료까지 실행. 과거 취소 원인은 확정하지 않음 |
| T03 현재 전체 unit | 통과 | 최종 1322 passed, 5 skipped / 70.08초 / 종료 코드 0 |
| Windows 경로·시간 경계 | 수정·unit 통과 | skill_actions 경로의 `..` 검사 Path.parts 사용, scanner 두 시간 제한을 >=로 변경 |
| 테스트 환경·시계 의존성 | 보완·unit 통과 | HOME/USERPROFILE 임시 경로, LF 바이트 고정, 두 버전 시각 명시, 0초 예산·동일 시계 값 검사 |
| T05 / CV-08 | 확인 완료·기본값 유지 | DevinSessionState와 SessionSnapshot 필드·동작 동일, 두 클래스로 종료 1회/연속 부재/재등장 검사 통과 |

- 이전 실행: 1차 4 failed/1317 passed/5 skipped(76.55초), 2차 2 failed/1320 passed/5 skipped(74.70초). 최종 실패 0. 이전 실패 및 과거 정체 이력은 삭제하지 않는다.
- 환경 Windows Python 3.12.10, HEAD e209966 + 공유 작업 트리. 원본 로그 `data/test-runs/t03-full-{1,2,3}.log`. 수정 8파일 Ruff check, git diff --check 통과. 통과 수를 실행별로 합산하지 않는다.
- 전체 unit 검사만 실행했다. 서비스 재시작·배포·커밋 없음. 운영 환경/WSL의 해당 수정과 integration·web 전체는 이번에 검증하지 않았다. Devin 전용 필드가 생기면 session_cls 재검토.
- 상세 변경·명령 조건은 [20번](20_로컬수집기_demo_기능구현.md), 담당과 후속은 [22번](22_demo_TODO_list.md).


## T03 수정 서비스 반영·정상 동작 확인 (2026-12-08)

- 사용자 승인: T03에서 수정한 서비스 코드 반영·정상 확인·문서/개인 위키 기록. T05는 기본 클래스 유지 결정이므로 추가 운영 코드 변경 없음. 현재 HEAD e209966 + 공유 작업 트리, 기존 다른 담당 변경 보존, 커밋 없음.
- 반영: 19:56 KST Windows 통합 수집기·API 8000/8001 재시작. Windows는 프로젝트 소스를 직접 사용한다. WSL 별도 배포 폴더의 connector/skill_actions.py 한 파일만 동기화하고 agentcenter-demo-collector.service를 재시작했다(실제 diff도 Path.parts 한 줄). scanner 시간 경계 수정은 Windows 서버 소스에 적용됐으며 WSL에는 서버가 없어 복사하지 않았다. 테스트 파일은 배포하지 않았다.
- 보존: Windows Codex 전용 PID 13412/23336, WSL Codex 전용 PID 402 유지. CLI·앱 종료 없음. 환경/사용량 기준선/자동 시작 정책 변경 없음. T03 과거 정체 미재현 상태는 이 배포로 해소된 것이 아니므로 검토 대기를 유지한다.
- 백업: 로컬 data/local-demo/evidence/t03-service-20261208/에 SQLite backup API로 만든 DB, 기존 usage 558행, API·Windows 상태 파일·소스 및 HEAD 사본 보존. WSL /home/playdata/.local/share/agentcenter-demo/backups/t03-service-20261208/에 실제 이전 파일·상태 사본·applied.diff·applied.json 보존. Windows 소스 현재 파일 사본과 HEAD 사본은 구분하며 HEAD가 실행 중이던 버전이었다고 단정하지 않는다.
- 코드 확인: Windows 실제 모듈 경로 확인, Windows 역슬래시의 상위 경로 거부 확인. WSL 실제 모듈 경로·Windows 원본과 SHA256 일치·상위 경로 거부 확인. 배포 skill_actions 지문 30c877fa57c307b78b2b45e67696d164d8f58ed5681c89924cc112871852c9b2. scanner 지문 4059ca754d355a4d196968a076569023ce53bcb55112693975ea20d438e1d030. 최종 원본 지문 재확인 통과.
- 검증: 두 주소의 /api/v1/health·/api/v1/agents?limit=200·/app/ 모두 HTTP 200. Windows·WSL 새 통합 수집기가 배치/하트비트 전송 재개, 확인한 배치 rejected=0. 실제 API에서 두 머신 연결 online, Windows 데스크톱 3종 running·WSL CLI 3종 stopped 유지. local-agent/codex-unknown의 unknown은 기존 미지원 상태로 보존했다.
- 사용량: 비교 시점 기존 558행 모든 필드 불변, 총 569행(신규 11행). 운영 활동 중 생긴 신규 행은 별도 usage-new-sample.json에 보존했다. 이 대조는 기존 값 보존 확인이며 신규 행 전체의 원본별 중복 검증을 수행했다는 뜻은 아니다.
- 검사: test_scan_policy.py·test_skill_actions_connector.py·test_devin_collector.py **70 passed / 3.05초**. 예산 0/동일 시계 값 검사는 임시 DB에서 수행했다. 앞선 전체 unit 1322 passed/5 skipped는 이전 단계 결과이고 이번에 다시 실행한 수치가 아니다.
- 일시 현상: Windows 수집기가 API보다 먼저 올라와 연결 거부 재시도 2회가 있었고 19:56:43 이후 정상 accepted/rejected=0 전송으로 회복했다. 새 API 로그 두 개에 Traceback/ERROR/CRITICAL/500 일치 0건. API 실행 스크립트 예약 작업 Ready는 시작 도우미 종료 상태이고 실제 API 두 프로세스는 실행 중이다.
- 한계: HTTP 페이지 응답과 API를 확인했으며 이번에 브라우저 화면을 직접 대조하지 않았다. 실제 스킬 설치/삭제·운영 스캔 작업은 발생시키지 않았고 해당 수정은 격리 검사로 검증했다. 별도 스캔 worker 프로세스는 실행 목록에서 확인되지 않았다. 장시간·재부팅은 미검증.
- 다음 제안(미착수): T04 Claude 기본 surface/evidence 표기 정합화. 신규 기본값 claude-cli와 기존 저장값 보존 정책을 사용자에게 확인한 뒤 수행한다. T06 실제 앱 종료·재실행은 사용자 협조가 필요하고 T15는 다른 담당 변경 종료 뒤 수행한다.

## T04 / CV-04 — Claude 출처 근거 없음과 충돌 구분 (2026-12-08, Codex)

- 사용자 결정·승인: 근거 없음은 unknown, CLI·데스크톱 근거가 함께 있으면 conflict. 기존 저장값 보존, 구현·검증·서비스 반영·20/21/22 및 개인 위키 기록 승인. 앞서 제안한 빈 출처를 claude-cli로 추정하는 방향은 채택하지 않았다.
- 입력→처리→결과: 로그의 entrypoint/clientPlatform에 명시된 근거만 읽는다. CLI와 Desktop 근거를 각각 확인한다. 둘 다 있으면 conflict, 둘 다 없으면 unknown으로 보낸다. 한 종류만 있으면 기존 CLI/Desktop 분류를 유지한다. 출처 판별과 프로그램 running/stopped는 별개다.

| 관측 근거 | client_name | surface | evidence |
|---|---|---|---|
| CLI만 | claude-code | claude-cli | claude-code-cli |
| Desktop만 | claude-desktop | desktop-app | claude-desktop |
| 없음 | claude-unknown | unknown | claude-local |
| CLI·Desktop 함께 | claude-conflict | conflict | claude-origin-conflict |

- 구조·선택: scanners/claude.py의 분류에서 conflict 분기를 분리했다. source_registry.py의 Claude 기본값도 claude-unknown/unknown/claude-local로 변경하고 어댑터가 claude-conflict를 보존하도록 했다. conflict를 별도 client로 둬 unknown과 같은 agent로 합쳐 표시되지 않게 한다. evidence=claude-local은 로컬 Claude 로그라는 근거이고 CLI라는 뜻이 아니다. 이 conflict는 동일 이벤트 ID 재전송 충돌과 다른 출처 판별 상태다. 서버 필드가 문자열을 지원하므로 서버 스키마·런타임 허용 키는 확장하지 않았다.
- 기존 값: DB 과거 출처를 일괄 수정하지 않았다. 상태 파일에서 비어 있지 않은 client_name/surface/evidence는 종료 이벤트 복원에도 보존한다. 비어 있는 값만 새 기본값으로 채운다. 새로 스캔한 기록은 현재 관측 근거로 분류하며 토큰 기준선은 초기화하지 않는다.
- 화면: WorkTable·세션 표시명·AgentStatus에 `unknown · 출처 확인 불가`와 `conflict · 출처 근거 충돌`을 구분해 표시한다. 한·영 사전 키 대칭. 원시 client_name 필드에도 claude-conflict가 유지된다. UI 변경은 출처 표시이며 runtime_state에 conflict를 넣지 않는다.
- 주요 파일: connector/scanners/claude.py(판별), connector/source_registry.py(기본값·어댑터 허용), web/src/components/{WorkTable,AgentStatus}.tsx·features/sessions/model.ts·i18n/{ko,en}.ts(표시). 기존 검사 test_claude_code_collector.py·test_source_registry.py·test_local_agent_collector.py·integration/test_observability.py·sessions/model.test.ts 확장. 새 .py 생성 없음. 다른 담당 변경 보존.
- 검사 환경: Windows Python 3.12.10, HEAD e209966 + 공유 작업 트리. 관련 Python/architecture **180 passed, 1 skipped / 9.76초**, adapter contract **3 passed / 0.35초**. 전체 unit **1331 passed, 5 skipped / 80.97초**. 서로 겹치는 검사는 합산하지 않는다. 웹 전체 **334 passed(21파일)**, TypeScript·Vite build 통과. Ruff 6파일·대상 diff 검사 통과.
- 검사 내용: CLI/Desktop/근거 없음/동일 항목 내 충돌/여러 항목 간 충돌을 스캔→이벤트 어댑터까지 검사했다. state 저장·재시작→종료 이벤트에서 옛 값 보존과 빈 값 unknown을 검사했다. 통합 수집기 출처 보존, 임시 DB/API에서 unknown/conflict 유지·옛 agent 불변·runtime_state와 분리, 화면 라벨 차이를 검사했다. 운영 DB에 가짜 conflict 이벤트를 넣지 않았다.
- 서비스: 20:28 KST Windows 통합 수집기와 WSL agentcenter-demo-collector.service만 재시작. WSL에는 source_registry.py와 scanners/claude.py 두 파일만 복사했고 이전 배포본과 diff가 이번 T04 변경만임을 확인했다. WSL PID 1498, Windows 본체 28540. Windows Codex PID 13412/23336·WSL Codex PID 402 유지. API는 코드 변경이 없어 재시작하지 않았고 웹 dist는 빌드 갱신. CLI·앱·환경·자동 시작 정책·사용량 기준선 변경 및 커밋 없음.
- 운영 확인: 두 API 주소 health·agents·app 모두 200. 실제 제공 JS/CSS 200 및 JS의 conflict 분류·한글 문구 포함 확인. 두 머신 online, Windows Desktop 3종 running·WSL CLI 3종 stopped 유지. 새 Windows host_metric accepted=1, WSL 배치 accepted=1/rejected=0 확인. 실제 스캔은 Windows Claude Desktop 1개·WSL Claude 세션 0개였고 실제 conflict 표본은 없어 모형/임시 API로 검증했다.
- 보존 대조: 백업 시 usage 610행은 비교 시점 616행 중 모든 필드 불변. 신규 6행은 별도 운영 활동으로 취급하며 원본별 전체 중복 검증을 했다는 뜻은 아니다. 기존 agent 10행의 client_name/surface/provider_family 불변 확인.
- 백업·증거: data/local-demo/evidence/t04-20261208/에 SQLite backup DB·사용량·상태·적용 소스 지문·API·로그·after.json. WSL /home/playdata/.local/share/agentcenter-demo/backups/t04-20261208/에 실제 이전 코드·상태·diff·applied.json. 검사 로그 data/test-runs/t04-final2.log 및 t04-unit-all.log. Windows 소스 사본은 적용할 코드이며 이전 실행본 사본으로 표기하지 않는다.
- 한계·후속: 실제 충돌 로그의 운영 전환·브라우저 직접 시각 대조·장시간·재부팅 미검증. UI 다른 담당 변경과 함께 현재 작업 트리 기준으로 빌드/검사했다. T03의 과거 정체 미재현 상태는 유지한다. 다음 TODO는 사용자 지정 후 수행한다.


## T01 — 실행·배포 기준 대조 (2026-12-08, 검사 재실행 없음)

- 사용자 승인: 읽기 전용 현황 확인과 문서/위키 기록만. 기준 브랜치 khj, HEAD `e209966a179c19a1dd37026c8f7df2dd19d882f6`, 20:35~20:38 KST. 53 수정+10 미추적=63파일. 관련 소스/산출물 376파일은 관찰 구간 내용 변화 0건.
- Windows API 본체 24152/25244, 통합 28540, 전용 Codex 23336. WSL 통합 1498/전용 402 active. 경로와 기동 시각·리스너를 확인했으나 메모리 내 모듈 지문을 확인한 것은 아니다.
- WSL Python 파일 42/42 일치. 아래 표는 현재 디스크의 Windows 원본/WSL 배포본 양쪽에서 같은 SHA256이다.
- node 본체 원본 SHA dbc537e289ddf96771bde3e34a0e4339a4be0f0652714a43af685faefee8e125, 배포 SHA 64ad9fabf837f4f6b692c61cc4c3a9099369b555ba7e2a6279f9a1d2021dd09b. 보조 verify_codex_appserver.mjs는 원본 3b6351a8ae31bf32f92b0108f518a1c78f57aa3d10e91e4de002859820a7b323, 배포 79becae2fb7aa657c8cdbad4e8c8706ac3ed0c15c1e134adec38776a48ee1ea6. 둘 다 줄바꿈 정규화 후 텍스트 일치. 모델 요청 허용/1440분 구성은 유지했다.
- 실제 /app/ index와 참조 JS/CSS는 프로젝트 web/dist와 바이트 일치. 재빌드/브라우저 시각 검사는 하지 않았다.
- T04의 1331 unit/334 web 통과 이후 일별 날짜 변경(usage.py, test_usage_local_day.py)이 추가됐다. 20번의 별도 5단위+1통합 통과 기록과 20:34 반영은 참고 근거이며 T01 재검증 결과가 아니다.
- CV-14는 사용자 확인에 따라 Antigravity 진행 중. 완료 인수인계와 코드 동결 뒤 최종 전체 검사가 필요하다. 과거 이력은 보존한다.

| 파일 | Windows 원본 = WSL 배포 SHA256 | 결과 |
|---|---|---|
| `connector/__init__.py` | `ed8dc4968daba7a2645c568a568cbeb071493fcdaecfcb920b99fa72a1fc24e9` | 일치 |
| `connector/adapters/__init__.py` | `014d1710cb781df25ff121499233f7467511cb22384842e3e7c66acc465ac0fc` | 일치 |
| `connector/adapters/claude_code.py` | `465d8ba7badce9fe5a3e541d5171acb715ac6b981778b0e84e410c8ec7b6314c` | 일치 |
| `connector/adapters/codex.py` | `6f8c8e6aa7da0534da187ed54fe12b13c7e4a6b7a45cf2c8ce4cd1622ec6b88b` | 일치 |
| `connector/adapters/devin.py` | `5d18ba87742c87352cbfad585e8a428924b2b41dbd671f43ad43915ebb018568` | 일치 |
| `connector/adapters/gemini.py` | `bc92d5c62a7682378944556d72890b88635b25b16f3dc5129e95dcf0477cf761` | 일치 |
| `connector/adapters/local_agent.py` | `65db132758305ebe9e1389c439c4b8e1883cc6f35825b3458138636414468a67` | 일치 |
| `connector/claude_code_collector.py` | `351c19872abc8c8fcaff32ee35248416728a27271321739e12e2e65c4cb6d02c` | 일치 |
| `connector/codex_collector.py` | `0e0cea50e8b91c0c924624bd88ed7f66ac466ae784c6dc96ec9e17992d31b8f0` | 일치 |
| `connector/collector_common.py` | `6707b8a99b9454eed4692654c1a8f976b1de3123ada91eff0bf8fd37e5b60e3f` | 일치 |
| `connector/devin_collector.py` | `79fa6440e2d46b670be32869118a7b7f0be45d85618062bf9c9b160ef9affa5d` | 일치 |
| `connector/gemini_collector.py` | `66b91f74335c6551bd09b55adb079f8c4b1909d637cdf61cebf6582a5cf99f76` | 일치 |
| `connector/local_agent_collector.py` | `dbc72b6b04e28c93a9c8c34616f11e88d59fd3dd236f10e1ff818b5bc8142aae` | 일치 |
| `connector/local_session_sources.py` | `30305607fb34c8e9ff0138c00b4fbc68ac06b323215e801dc7ff62c91f61f9c5` | 일치 |
| `connector/pc_collector.py` | `72cce4c4209e7d4e11c5c65a93937f170b9c64241236f7ce5e6f65182e549df5` | 일치 |
| `connector/pc_config.py` | `1dfd3d14ffc6dfd04f21b73beff0fe002b723bb027a12a71573942c44e222e67` | 일치 |
| `connector/phosphor/__init__.py` | `e5e618df0c3d1198a6771a7dc1ec38d862e3026aa0a916fc91213923940c7ff6` | 일치 |
| `connector/phosphor/_core.py` | `b0c75ffe111398969f50964f908337f0e6b9fe7f3c42ab6a0efe957405151f65` | 일치 |
| `connector/phosphor/accounts.py` | `bfbd990ce333734ed8056ec064d5da129bc0b1fcbfaf18b53df6cc3d0f6b7302` | 일치 |
| `connector/phosphor/authrefresh.py` | `6b7659dd2e1869277f99481cde16cb42815b5f4917375573e579216a52fe2b9a` | 일치 |
| `connector/phosphor/catalog.py` | `8dc673fbbe8a4ed9db680ebe190f7e513b2b240d4e01db310858aa4a483b2e6e` | 일치 |
| `connector/phosphor/collector.py` | `347af3a87f315ba91b10cef2f4a870f24a443f5dc586f9ea33698add4eb09ed1` | 일치 |
| `connector/phosphor/devstats.py` | `c84f2c11e3fc7c5c720102a02f1a6ed5bea04f492588b7c3b7feeaca40aca417` | 일치 |
| `connector/phosphor/extra_sources.py` | `03b7c2b4e3f650fd10e734be1396501bf4752169e9f84eddd3094a1dbf4643d8` | 일치 |
| `connector/phosphor/http.py` | `cd330c60a3258b47534c4f7e5387c701c67445efd8713ef0c1fe74b3606ff79c` | 일치 |
| `connector/phosphor/keychain.py` | `2f85021165917d02ea50c71d25b1fb0cb92e330879ebeeb548a8dcf3e4bfe21d` | 일치 |
| `connector/phosphor/logscanner.py` | `97a7c2b61e6ac1c89e887243eabb86664be6f8ad2bd3e3b437da46e21078f06b` | 일치 |
| `connector/phosphor/models.py` | `5dc16c12a4351e4947278f7121225a18c6f6c8571a3a4a6f2f44cc51f99d527c` | 일치 |
| `connector/phosphor/pricing.py` | `0783fc74e534f0b47483a1aa02e9e05ea72702ae81152f8ef12d43f73c044ecf` | 일치 |
| `connector/phosphor/registry.py` | `1e2a7ab6cd6fac22837988ee2e7a5aaa0249b928aab60c2375c9409599a47f71` | 일치 |
| `connector/phosphor/shell.py` | `693e5c2c95d7397b677007e3c5d6abac62bf647ebdb3eed001a3333afd52ef72` | 일치 |
| `connector/phosphor/sources/__init__.py` | `59261b1c02ad996f3394a84d46681a8dd47e3015821436bbf08a6899f0108de3` | 일치 |
| `connector/phosphor/sources/native.py` | `72c90b12d2b3cfbfb07f4a29f6ad21fd2b94ce5b20c29785c333b4ed62bc5189` | 일치 |
| `connector/process_snapshot.py` | `7da4cb822af5d0b6ca2f603b4928398321eda11fa0debb0e6615c89f279eb84d` | 일치 |
| `connector/scanners/__init__.py` | `f8591b3218e0776cf5fdebf2e4aed6ba794357574b4ddc616cfb692c3d14ec70` | 일치 |
| `connector/scanners/claude.py` | `2d737cab8aa46eebb6061980532325921a3d6fb612831021f47cb9eb6f5fb671` | 일치 |
| `connector/scanners/codex.py` | `c4ee7c2a6b24f6ebd9c957cf760e679a0057ae03c27eec9ff30c8c69a43ba9df` | 일치 |
| `connector/scanners/gemini.py` | `5c49bc698161615b3d3dcbf394d0a19148cfcfcbd1ffdd31b312d9b63d73b6ae` | 일치 |
| `connector/skill_actions.py` | `30c877fa57c307b78b2b45e67696d164d8f58ed5681c89924cc112871852c9b2` | 일치 |
| `connector/skill_inventory.py` | `44d29b22c753758d337f5aa9ffcad307f215cbf95ee9ce91d893d798127a149e` | 일치 |
| `connector/skill_ops.py` | `2298dd2f256f287a9f9ca9c01b1bde441d96afeb857467ceca56d45dc089caa0` | 일치 |
| `connector/source_registry.py` | `89439ffd8f6b319bb0f5331c1bee1e145c9a19370d6d1698ff7ef8ae0a6b80e2` | 일치 |

- 한계: 지문은 디스크 스냅샷이다. 실행 메모리의 동일성·향후 다른 모델 변경 없음·의존성/전 배포 환경 동일성·기능 정상 전체를 입증하지 않는다. 코드/서비스/상태/DB를 수정하지 않았고 검사도 실행하지 않았다. 상세 경로·담당·Git 목록은 [20번](20_로컬수집기_demo_기능구현.md), T15 선행 조건은 [22번](22_demo_TODO_list.md).


### CV-14 진행 기록 — 세션 타이틀 1단계 Claude (2026-12-08 20:44)

- 상태: CV-14는 계속 **진행 중**이다. Claude 부분(1단계)만 코드·단위 검사 완료, Codex·서버·화면은 미착수.
- 코드: `connector/scanners/claude.py`의 `_claude_custom_title()`이 custom-title.json과 로그의 마지막 `custom-title`을 첫 프롬프트보다 우선한다. 이름만 바뀐 옛 세션도 생존 판정에 포함된다.
- 자동 검사(PT): `tests/unit/test_claude_code_collector.py` 신규 3건(마지막 이름 우선·json 우선과 폴백·이름만 바꾼 옛 세션) 포함 관련 3파일 156 passed, ruff 통과. 전체 unit·웹 검사는 이번에 실행하지 않았다.
- 미검증: 실제 로컬 데이터 실측, 서비스 반영 후 `/api/v1/events` payload.title 및 화면 대조(재시작 승인 대기).
