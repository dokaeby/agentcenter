# 로컬 수집기 데모 기능 구현 및 검증 기록 (v1.0.4)

이 문서는 [v1.0.2 Windows 데모 진행 기록](../v1.0.2/20_Windows_데모_진행기록.md)의 당시 관측과 단계별 기록을 보존하고, 2026-12-07까지의 후속 구현을 위쪽에 덧붙인 것이다. 아래 과거의 날짜·경로·미완료 판정은 그 시점의 이력이다. 현재 상태는 원본 로그, Python v1 코드, 테스트 결과를 각각 대조해 판단한다.

## 다음 작업자 인수인계 — Claude 로컬 수집 1단계 (2026-12-07)

**작업 위치·상태:** `C:/TeamProject_2/agentcenter`, 브랜치 `khj`. 작성 시점에는 아래 코드·문서 변경이 작업 트리에만 있었고 **커밋·푸시하지 않았다**(사용자가 직접 수행). 이후 문서를 포함한 변경이 `5ccb9c1`로 커밋됐다(푸시 여부는 별도 확인). Python v1을 현행 기준으로 유지하고 Rust v2는 이 단계에서 수정하지 않았다. 개인 위키 Daily·Knowledge 갱신은 사용자가 승인했고 이후 완료했다(아래 "확인된 미해결" 참조).

**실측 완료:** Windows Claude Desktop **Code → Local**의 기존 표본을 현행 `scan_claude`로 읽어 `claude-desktop`/`desktop-app`, 입력 63,256·캐시 읽기 40,817·출력 4로 분류했다. 기존 Windows 커넥터 인증을 값 출력 없이 메모리에서 불러와 데모 API에 1회 전송했고 `accepted=3, rejected=0`; DB·사용량 API·관제 화면 `#usage`의 개별 입력·캐시·출력이 일치했다. 사용자가 2026-12-07 새 데스크톱 턴을 직접 보낸 뒤 원본 누적값이 입력 128,344·캐시 읽기 91,588·출력 8로 늘었다. 다시 1회 전송해 `accepted=2, rejected=0`; DB의 사용량 2행 합계와 **API의 개별 입력·캐시·출력 필드**가 정확히 이 누적값과 일치했다. 마지막 신규 턴의 브라우저 재대조는 아래 "배포·실측 확인"에서 수행했다. 증가분은 입력 65,088·캐시 읽기 50,771·출력 4다.

WSL Ubuntu Claude Code CLI에는 도구 없는 `OK` 새 턴을 만들었다. 현행 스캐너가 `claude-code`/`claude-cli`, 누적 입력 3,410·캐시 읽기 649·출력 4로 분류했다. WSL의 기존 커넥터 인증으로 1회 전송해 `accepted=3, rejected=0`; DB·사용량 API·관제 화면 `#usage`에 각각 해당 값이 표시됐다. WSL 로그는 수정 뒤 10분이 지나면 현재 스캔 대상에서 빠지므로 새 표본을 다시 만들 때 이를 고려한다.

**발견·수정:** 기존 `claude-code` 에이전트의 `surface`는 옛 수집기가 만든 `claude-code`로 남아 있었다. `src/agentcenter/services/ingestion.py`에서 명시적 새 출처 `claude-cli`로 **한 번 승격**하되, 계속 동작하는 오래된 WSL 보조 수집기가 보낸 `claude-code`가 이를 되돌리지 않도록 했다. `tests/integration/test_observability.py`에 옛 값→새 값→옛 값 순서 검사를 추가했다. 데모 API 8000·WSL 게이트웨이 8001을 이 코드로 재시작했고 양쪽 health 200, DB와 `GET /api/v1/agents`에서 `claude-code`/`claude-cli`, `claude-desktop`/`desktop-app`을 확인했다. 검사 `test_observability.py` + `test_claude_code_collector.py`: **50 passed, 1 skipped, 1 warning**. Ruff check와 `git diff --check` 통과. Windows 기본 임시 폴더 권한 문제로 테스트는 `TEMP`·`TMP`를 프로젝트 내부 `data/test-runs`로 지정하고 `-p no:cacheprovider`로 실행했다. 두 파일의 전체 Ruff format 검사는 기존 형식 차이까지 포함해 실패했으므로 전체 파일 자동 재서식은 하지 않았다.

**확인된 미해결:** `GET /api/v1/usage/summary`는 각 필드 자체는 맞지만 `total_tokens = input + output + cached`로 캐시 읽기를 중복 더한다. 첫 Desktop 표본의 실제 입력 63,256·출력 4에 대해 API/화면 총 토큰이 104,077로 보였다. 새 Desktop 누적값의 API 총 토큰도 219,940으로 같은 문제가 있다. CLI는 입력 3,410·출력 4인데 총 토큰 4,063으로 보였다. 이는 **2단계 서버·웹 집계 수정** 대상이었으며 코드·테스트 수정은 아래 "2단계 — 총 토큰이…" 절, 배포·화면 대조는 "배포·실측 확인" 절에 기록했다(해결 완료). 현재 Claude 검증은 수집기를 **수동 실행**한 결과이며 Windows/WSL Claude 상주 서비스·로그온 자동 시작을 설치한 것은 아니다. 개인 위키 기록 갱신(Daily 2026-12-07·Knowledge)은 완료했다. 문서 내 아래쪽 과거의 `미검증` 표현은 당시 이력으로 보존하며 현재 상태와 다르면 해당 절의 날짜를 기준으로 읽는다. 원본 대화·인증 값은 문서에 기록하지 않는다.

**다음 실행 순서:** ~~① 관제 화면 `#usage`의 새 데스크톱 누적 입력 128,344·캐시 91,588·출력 8을 대조한다~~ → "배포·실측 확인"에서 완료. ② 필요하면 Claude 전용 상주 수집기 설치 범위를 사용자에게 먼저 제시한다. ~~③ 승인된 개인 위키 `Daily/2026-12-07.md` 및 관련 `Knowledge/AgentCenter-실시간-관측과-화면표시.md`를 갱신한다.~~ → 완료. ④ Git diff와 링크를 검토하고 사용자에게 현재 완료·미완료를 보고한다.

## 2단계 — 총 토큰이 캐시를 두 번 세던 문제 수정 (2026-12-07)

**왜 필요했나:** 수집기가 보낸 입력·캐시·출력 값은 DB와 API에서 맞았지만, 화면의 "총 토큰"만 실제보다 크게 보였다. **무엇을 바꿨나:** 서버와 웹이 총 토큰을 `입력 + 출력`으로만 계산하게 했다. **무엇이 좋아졌나:** 총 토큰, 점유율, 일별 차트, 도넛이 원본 로그의 합계와 같은 기준을 쓴다. 코드와 자동 검사는 통과했다. 배포·브라우저 대조는 아래 "배포·실측 확인 (2026-12-07)"에서 완료했다.

| 용어 | 쉬운 뜻 | 이번 작업에서의 쓰임 |
|---|---|---|
| 캐시 읽기 토큰(`cached_tokens`) | 이미 처리한 입력을 재사용한 분량 | 입력 토큰 **안에 포함된** 일부이므로 총합에 다시 더하면 안 된다 |
| 총 토큰 | 한 번의 요청에서 모델이 처리한 입력과 출력의 합 | `입력 + 출력`으로 계산한다 |

**원리:** (1) Claude 수집기는 일반 입력·캐시 생성·캐시 읽기를 합친 전체 입력을 `input_tokens`로 보낸다. (2) 서버는 이 세 값(입력·출력·캐시)을 저장한다. (3) 이전 계산은 세 값을 모두 더해 캐시 읽기를 두 번 셌다. (4) 수정 뒤에는 입력과 출력만 더한다. 입력과 출력이 둘 다 비어 있을 때만 캐시 값을 대신 쓴다. 이 폴백이 없으면 캐시만 있는 행이 총합에서 사라진다.

**관측한 사례(이전 표시 → 수정 후 기대값):**

| 표본 | 입력 | 캐시 읽기 | 출력 | 이전 총 토큰 | 수정 후 총 토큰 |
|---|---:|---:|---:|---:|---:|
| Windows Desktop 첫 표본 | 63,256 | 40,817 | 4 | 104,077 | 63,260 |
| Windows Desktop 새 턴 누적 | 128,344 | 91,588 | 8 | 219,940 | 128,352 |
| WSL CLI | 3,410 | 649 | 4 | 4,063 | 3,414 |

"이전 총 토큰"은 문서에 기록된 화면·API 값이고, "수정 후"는 같은 입력·출력 값에 새 계산식을 적용한 값이다. 후자는 이후 "배포·실측 확인"에서 실행 중인 서버·화면 값으로 확인했다.

**수정한 곳과 역할:**

| 파일 | 역할 |
|---|---|
| `src/agentcenter/api/routers/observability/usage.py` | `_token_total()`을 도입해 전체·제공자별·모델별 총 토큰과 점유율, 일평균·월 추정 계산에 사용한다. 일별 제공자 차트 합산에서도 캐시를 더하지 않게 했다. |
| `web/src/features/usage/model.ts` | `tokenTotal()`을 `입력+출력`으로 바꿨다. 도넛은 신규 입력(입력−캐시)·출력·캐시 읽기로 나눈다. 세 조각이 겹치지 않아 합이 100%가 된다. |
| `web/src/components/MetricPanels.tsx` | 메인 관제 화면의 일별 처리량 차트가 같은 기준을 쓰게 했다. |
| `tests/integration/test_observability.py` | Desktop 표본(63,256 / 40,817 / 4)을 이벤트로 전송하고 `GET /usage/summary`의 총 토큰 63,260과 점유율, 일별 차트 합계를 검사한다. |
| `web/src/features/usage/model.test.ts` | 총합, 캐시 폴백, 도넛 비율(입력 100·캐시 60·출력 20이면 신규 입력 40·출력 20·캐시 60, 총 120)을 검사한다. |

`usage.py`의 `_token_total` 도입과 요약 집계 3곳 수정은 이 작업 시작 시점에 작업 트리에 이미 있었다. 이 작업에서는 일별 제공자 차트 합산, 웹 `tokenTotal`·도넛·메인 차트, 두 테스트를 추가·수정했다.

**선택 이유와 감수한 점:** 서버에서 고치면 API를 쓰는 모든 화면이 같은 값을 받는다. 웹의 합산은 서버와 별도로 계산하는 곳이 있어 함께 고쳤다. 대신 "캐시는 입력의 일부"라는 전제를 서버와 웹이 각각 갖게 된다. 캐시를 입력 밖의 별도 항목으로 보내는 수집기가 생기면 이 가정이 깨진다. 수집기에서 캐시를 빼고 보내는 대안은 추가 검토 후보이며 이번에 평가하지 않았다.

**검증 결과(2026-12-07):**
- `test_observability.py` + `test_claude_code_collector.py`: **51 passed, 1 skipped**. Ruff 통과. 새 서버 검사가 포함되어 있다.
- 웹 `src/features/usage`, `src/components`의 4개 파일: **49 passed**. 전체 웹 검사는 이번에 다시 돌리지 않았다.
- `tsc --noEmit`에서는 `three` 모듈을 찾지 못하는 오류만 보였다(`cylmatrix.tsx`, `graph3d.tsx`). 이 작업의 파일에서는 오류가 없다. 해당 의존성 미설치 문제인지는 확인하지 않았다.
- Windows에서는 시스템 임시 폴더 권한 때문에 `TEMP`·`TMP`를 `data/test-runs`로 지정하고 `--basetemp`를 새 경로로 줘야 한다.

**당시 확인하지 못했던 것(이후 해결):** 데모 API(8000)·WSL 게이트웨이(8001) 재시작과 웹 재빌드 → 아래 "배포·실측 확인"에서 수행하고 `#usage` 값까지 대조했다. Codex 등 다른 수집기의 `input_tokens`가 캐시를 포함하는지는 아래 "배포·실측 확인"의 계약 확인으로 코드 수준에서 확인했다(각 수집기의 실제 전송값 필드별 대조는 Codex 실측 기록이 이미 있다). 일별 제공자 차트에서 캐시만 담은 행은 합계에 기여하지 않는다. 비용 표시는 이번 수정 대상이 아니다.

## 배포·실측 확인 (2026-12-07)

위 2단계 수정의 배포와 원본→DB→API→브라우저 대조를 완료했다.

- **수집기 계약 확인:** `cached ⊂ input`이 모든 수집 경로에서 성립함을 코드로 확인했다. Codex는 `token_count.total_token_usage.input_tokens`에 `cached_input_tokens`를 포함해 보내고(실측 총량 = 입력+출력과 일치), Claude는 `input = 일반+캐시 생성+캐시 읽기` 합산, Devin은 어댑터 허용 필드에 `cached_tokens`가 있으나 `devin_collector.py`가 채우지 않고, Gemini/Antigravity는 `usage_reported` 미emit이다.
- **배포:** `web`의 `three` 의존성이 node_modules에 없어 `npm install` 후 `tsc --noEmit && vite build` 통과(신규 번들 `index-DseebnzF.js`). 데모 API 8000·WSL 게이트웨이 8001을 종료 후 `scripts/start_agentcenter_demo_api.ps1`로 재기동, 양쪽 health 200.
- **API:** `GET /api/v1/usage/summary?days=30`이 claude-desktop `total_tokens=128,352`(=128,344+8), claude-code `3,414`, 전체 `92,415,470`(=입력 92,072,738+출력 342,732), `providers_daily` 128,352·3,414로 정정됐다.
- **브라우저:** 헤드리스 Chrome으로 `#usage`를 렌더링해 "총 토큰 92.42M", claude-desktop 128.4K·claude-code 3.4K, 모델별·AI별 표·스택 차트가 API 값과 일치함을 확인했다. 이전 화면의 181.87M·219.9K·4.1K는 중복 합산 값이며, 저장된 `usage_records` 자체는 정확했다 — 과거 집계 표시만 잘못됐던 것이다. `model.test.ts` 23 passed, `ruff check` 통과.

- **개별 필드 화면 대조(후속 점검):** 로컬 데모 화면(`http://127.0.0.1:8000/app/?demo=0`)의 같은 로그인 세션에서 `GET /api/v1/usage/summary?days=1`을 다시 읽었다. claude-desktop은 입력 128,344·캐시 읽기 91,588·출력 8·총 128,352, claude-code는 입력 3,410·캐시 읽기 649·출력 4·총 3,414로 원본 누적값과 일치한다. 일별 제공자 차트 합계도 각각 128,352·3,414다. 이 값은 이번 점검에서 직접 읽었다.
- **메인 관제 화면(후속 점검):** 토큰 KPI "토큰 사용량 · 최근 1일"이 `–`가 아니라 91.94M(API 총 91,937,587과 일치)이고 LLM 요청수 253으로 표시된다. 이전의 `–`는 당시 빌드·데이터 상태의 관측이었던 것으로 보이나 원인을 재현해 확인하지는 않았다. 같은 화면에서 `집계 데이터 없음`은 "비용 추이 (USD)" 패널 하나만 남는다. 이 패널은 `usage_records`가 아니라 사용량 HUD(`/usage/hud/tokens`)의 `cost_usd`를 읽는다. 아래 "사용량 HUD 비용 경로" 절의 DB·API 조회 결과, HUD 토큰 행이 0건이라 빈 차트와 일치한다. 처리량·모델 패널에는 이 문구가 없다.

## Claude 상주 수집기 설치안 비교 — 1번 채택 (2026-12-07)

**상태: 1번(`local_agent_collector`)으로 결정했다(목적: 머신당 수집기 하나로 모든 에이전트 관제). 아래는 결정 전 비교 기록이며, 결정 근거와 진행 상태는 "수집 방식 결정 및 진행 계획"·"1~3단계" 절과 이 절 끝의 4단계 정리를 따른다.** 후보는 1번(`local_agent_collector`)과 2번(Claude 전용 수집기)이며, 팀원이 비교해 판단할 수 있도록 장단점과 흐름을 기록한다. 3번(기존 Windows Codex 작업에 Claude를 합치는 안)은 수집기가 별개 프로세스로 설계되어 코드 변경이 필요하고 검증된 Codex 수집에 위험을 얹어 후보에서 제외했다.

**전제(코드로 확인):** Claude 수집 코드는 이미 있다. `local_agent_collector.py`가 `claude` 소스를 내장하고(`AGENTCENTER_LOCAL_SOURCES`가 비면 전체 소스), `claude_code_collector.py`는 단독 실행 진입점(`main`, env 파일 `AGENTCENTER_CLAUDE_CONNECTOR_ENV`)을 가진다. 따라서 이 결정은 **수집 코드를 더 짜는 일이 아니라, Windows에서 무엇을 어떤 방식으로 상주시킬지의 설치·운영 결정**이다. WSL은 `agentcenter-demo-collector.service`가 `local_agent_collector`를 이미 상시 실행하고 있어 Claude CLI가 포함될 가능성이 높으나, 이 서비스가 Claude를 읽어 전송하는지는 로그로 확인하지 않았다. Windows에서 상시 실행되는 수집기는 현재 Codex 전용(예약 작업 `AgentCenter Windows Codex`)뿐이고, Windows Claude 데스크톱 값은 수동 1회 실행으로만 전송했다.

### 장단점

| 기준 | 1번: `local_agent_collector`를 Windows 예약 작업으로 | 2번: `claude_code_collector`를 별도 예약 작업으로 |
|---|---|---|
| 구조 | WSL 상시 서비스와 같은 수집기. 여러 도구를 한 프로세스가 읽는다 | Codex 전용 작업과 같은 방식. Claude만 읽는다 |
| 장점 | 도구를 늘려도 작업을 더 등록하지 않는다. PC 상태(호스트 지표) 수집이 함께 된다 | 작업량이 가장 작다. Claude만 읽어 이중 수집 위험이 없고, 장애가 Codex 수집에 영향을 주지 않는다. 로그·상태 파일을 분리해 원인 추적이 쉽다 |
| 단점 | **Windows에서 동작한 적이 없다.** 프로세스 스캔이 Linux `/proc` 또는 macOS식 `ps`를 가정해 Windows 호환 확인이 필요하다(코드 읽기 기준 추정, 미검증). `AGENTCENTER_LOCAL_SOURCES=claude`로 제한하지 않으면 Windows Codex가 기존 수집기와 이중 수집될 수 있다. 한 프로세스가 죽으면 모든 소스가 멈춘다 | 도구가 늘 때마다 작업·설정·자격증명이 하나씩 늘어난다. 프로세스가 늘어 관리가 번거롭다. 호스트 지표는 생기지 않는다 |
| 작업량 | 중 | 작음 |
| Windows 검증 상태 | 없음 | Codex 작업과 같은 방식(Codex 쪽 재로그인 검증은 미완료) |
| 실패 시 대안 | 2번으로 전환 | 1번으로 전환 |

### 수집 흐름 (공통)

```
Claude 로그 (~/.claude/projects/**/*.jsonl, 읽기 전용)
  → 스캔: entrypoint·clientPlatform으로 CLI / 데스크톱 / unknown 분류,
          입력 = 일반+캐시 생성+캐시 읽기, 캐시 = 캐시 읽기, 출력
  → 상태 파일과 비교해 달라진 것만 이벤트화 (session / run_state / usage 델타)
  → POST /api/v1/events/batch + POST /api/v1/heartbeats (커넥터 토큰)
     (거부·누락 시 상태 확정을 되돌리고 같은 이벤트 ID로 재시도)
  → 서버: agents(client_name·surface별) → runs → usage_records
  → 관제센터 카드·작업 표·#usage
```

### 방식별 실행 흐름

```
[1번] Windows 로그온 → 예약 작업 → python -m connector.local_agent_collector
      (AGENTCENTER_LOCAL_SOURCES=claude, 자격증명 env 파일은 접근 권한 제한)
      → claude 소스 스캔 + 호스트 지표 → 한 배치로 전송 (세션 키는 claude:<세션ID>)

[2번] Windows 로그온 → 예약 작업 → python -m connector.claude_code_collector
      (AGENTCENTER_CLAUDE_CONNECTOR_ENV, 상태 디렉터리는 Claude 전용)
      → Claude 로그만 스캔 → 전송
```

### 검증 흐름 (두 방식 공통 순서, 1번은 ①에서 호환성도 확인)

```
① 예약 작업 등록 전, 단독 실행으로 한 사이클: 에러 없음, 로그 accepted>0·rejected=0
   (1번은 Windows 호환 실패 시 여기서 2번으로 전환)
② 원본 대조: Claude 로그의 입력·캐시·출력 합계 ↔ 수집기 계산값
③ 서버 대조(읽기 전용): usage_records / GET /api/v1/usage/summary의 개별 필드 일치
④ 화면 대조: 카드(claude-desktop, claude-code), #usage 표시값
⑤ Codex 영향 없음: Codex 사용량·카드가 이 작업 때문에 늘거나 바뀌지 않았는가
   (1번은 LOCAL_SOURCES 제한이 이중 수집을 막는지 확인)
⑥ 예약 작업 등록 후: 작업 Running → 중지·재시작 → 상태 파일 이어서 동작
⑦ 재로그인(사용자 직접): 로그아웃·로그인 후 자동 시작
```

**제안(미확정):** 선택이 어려우면 위 ①단계(예약 작업 등록 없이 Windows에서 `local_agent_collector`를 `AGENTCENTER_LOCAL_SOURCES=claude`로 단독 실행)를 먼저 해 본다. 읽기와 전송만 하고 설치하지 않아 부담이 작으며, 통과하면 1번, 실패하면 2번으로 정할 수 있다.

**공통 한계:** 재로그인 자동 시작은 사용자 직접 확인이 필요하다. 각 대조는 표본 단위이며 전체 계정 사용량의 검증이 아니다. Claude 청구 비용은 로컬 토큰만으로 확정할 수 없다. 자격증명 값은 문서에 적지 않는다.

## 사용량 HUD 비용 경로 — 코드 대조 (2026-12-07)

토큰 사용량을 서버에 올리는 경로가 **둘**이다. 이 문서의 앞쪽 내용은 첫 번째만 다룬다.

| 구분 | `usage_records` 경로 | 사용량 HUD 경로 |
|---|---|---|
| 보내는 쪽 | 에이전트별 수집기(Codex·Claude 등)가 `usage_reported` 이벤트로 전송 | PC 수집기 `pc_collector.py`가 `AGENTCENTER_USAGE_HUD_SECONDS`(기본 180초)마다 `token_daily`를 전송 |
| 원본 읽기 | 각 수집기의 로그 파서 | `connector/phosphor/logscanner.py` |
| 저장 | `usage_records`(입력·출력·`cached_tokens`·`estimated_cost`) | `usage_token_daily`(입력·출력·`cache_read_tokens`·`cache_write_tokens`·`logged_cost`) |
| 비용 | 수집기가 보내지 않는다. 전달된 값만 합산 | 서버가 LiteLLM 정가표(하루 1회 수신, `usage_price_table`)로 계산. 가격이 없는 행은 `unpriced`로 두고 비용을 0이 아닌 null로 둔다 |
| 화면 | `#usage`, 메인 화면의 토큰 KPI·처리량·모델 패널 | `#usage` HUD 탭, 메인 화면의 예상 비용 KPI·"비용 추이 (USD)" 패널 |

**주의:** HUD의 `logscanner.py`는 OpenAI·Gemini 계열에서 캐시를 입력에서 **뺀** 값(신규 입력)으로 세고 캐시 읽기·쓰기를 따로 둔다. `usage_records`의 `input_tokens`는 캐시를 **포함**한 전체 입력이다. 두 경로의 "입력"은 의미가 다르므로 합계를 섞어 비교하면 어긋난다.

**이번 점검에서 확인한 것(코드 읽기 + DB·API 조회):** 두 경로의 구조와 열, 가격표 수신 코드, 가격이 없는 행을 null로 두는 처리, 메인 화면 비용 패널이 HUD API를 읽는 것은 코드로 확인했다. 같은 날 데모 DB와 API를 직접 조회한 결과: `usage_token_daily` **0행**, `usage_price_table` **1행**(가격표는 2026-12-07T06:32:39Z에 수신됨), `GET /api/v1/usage/hud/tokens?days=30`의 summary가 `tokens=0, cost_usd="0", unpriced_tokens=0`이고 `daily`가 비어 있다. Windows에서 실행 중인 수집 프로세스는 `connector.codex_collector`와 uvicorn뿐이며 `pc_collector.py`(HUD `token_daily` 송신 주체)는 떠 있지 않다.

**확인된 결론:** 메인 화면 "비용 추이 (USD)"의 `집계 데이터 없음`은 HUD 토큰 데이터 부재와 일치한다 — `pc_collector`가 실행되지 않아 `usage_token_daily`가 비어 있고, HUD API도 모든 구간 0을 반환한다. `usage_records` 경로의 토큰·총량 표시와는 별개 경로이므로 앞의 수정과 무관하다.

**남은 확인:** HUD 경로를 데모에서 실측하려면 `pc_collector.py`를 실행해 `token_daily`가 `usage_token_daily`에 쌓이는지와 가격표 적용 비용을 대조해야 한다. `cost_usd`가 행 없음에서 "0"으로 반환되는 표기(0원과 미수집의 구분)는 필요하면 별도 검토한다.

## 현재 구현 범위와 남은 확인 (2026-12-07)

| 대상 | 구현 및 관측 | 남은 확인 |
|---|---|---|
| Python v1 로컬 수집기 | `connector/`를 기준으로 Codex CLI·데스크톱과 Claude Code CLI·데스크톱 Local의 원본 로그를 읽고, 출처별 `client_name`·`surface`와 토큰 사용량을 정규화한다. Codex와 Claude의 수동 전송은 데모 DB까지 실측했다. Claude의 첫 CLI·Desktop 표본은 API·`#usage` 화면의 개별 토큰까지 대조했다. | Claude 전용 상주 수집기 설치·자동 시작은 남았다(방식은 1번 채택, "Claude 상주 수집기 설치안 비교" 절). 마지막 데스크톱 신규 턴의 화면 재대조는 "배포·실측 확인"에서 끝냈다. |
| Antigravity | 현재 `gemini_collector.py`는 Antigravity CLI의 대화 DB와 presence 파일을 읽고, 2026-12-07부터 `gen_metadata`에서 응답 모델 id를 읽어 `response_model`로 보낸다(아래 "Antigravity CLI 모델 수집" 절). | 서버 DB까지 모델 저장을 확인했다(아래 절). 카드 화면 표시와 새 대화에서의 읽기는 남았다. 데스크톱 앱 전용 원본·출처 판별·토큰 필드는 확인되지 않았다. |
| Rust v2 | `v2/collector/` 코드는 유지한다. | Python v1과 기능 동등성은 확보되지 않았다. 코드 대조(2026-12-07): Python `codex_collector.py`는 `.jsonl.zst`(시스템 `zstd` 필요)·턴·캐시 토큰·originator 분류를 처리하지만, Rust `codex.rs`는 `total_token_usage`의 입력·출력만 읽고 `zst`·캐시 일치가 없으며 `claude.rs`에는 `entrypoint`·`clientPlatform` 분류가 없다. 이 차이를 기준으로 추후 이식한다(일치 건수 검색 결과이며 다른 파일의 구현 가능성은 배제하지 못했다). |
| 토큰 표시·비용 | 원본 토큰을 수집하고 서버의 사용량 저장 경로가 있다. 비용은 확인된 가격·과금 방식이 있을 때만 단순 추정 대상으로 본다. | 캐시 재합산은 코드·테스트에서 수정했고(2단계 절), 서버 재시작·웹 재빌드 뒤 원본→DB→API→화면 대조도 "배포·실측 확인"에서 끝냈다. 실제 청구 비용은 미확인이다. |

**동작 원리:** 원본 로그에서 클라이언트 출처와 사용량 필드를 읽는다. 출처가 명시되면 CLI와 데스크톱을 다른 에이전트로 보내고, 출처가 없거나 충돌하면 `unknown`으로 둔다. Claude 사용량은 일반 입력·캐시 생성 입력·캐시 읽기 입력을 합쳐 전체 입력으로 보낸다. 서버와 화면이 그 값을 다시 합산하지 않아야 원본과 같은 총량이 된다.

## Claude Code CLI·데스크톱 Local 표본과 구현 (2026-12-07)

Windows Claude Desktop의 **Code → Local** 세션과 WSL Claude Code CLI 세션의 로컬 기록을 읽기 전용으로 확인했다. 데스크톱의 `local_*.json` 인덱스는 프로젝트 아래 transcript JSONL을 가리키며, 양쪽 모두 `~/.claude/projects` 기록이 수집 원천이다. 이 절의 숫자는 각각 확인한 **표본의 사용량 필드**이며 전체 계정 사용량이나 서버 전송 결과가 아니다. 사용자 대화 본문과 인증 정보는 문서에 옮기지 않았다.

| 표본 | 원본 출처 필드 | 일반 입력 | 캐시 생성 입력 | 캐시 읽기 입력 | 출력 | 수집기의 전체 입력 / 캐시 입력 |
|---|---|---:|---:|---:|---:|---:|
| WSL CLI | `entrypoint=cli` 또는 `sdk-cli` | 2 | 2,580 | 649 | 4 | 3,231 / 649 |
| Windows Desktop Local | `clientPlatform=desktop_app`, `entrypoint=claude-desktop` | 2 | 22,437 | 40,817 | 4 | 63,256 / 40,817 |

Claude 로그의 `input_tokens`는 캐시 생성·읽기 입력을 제외하므로, 수집기의 `input_tokens = input_tokens + cache_creation_input_tokens + cache_read_input_tokens`로 전체 입력을 만든다. `cached_tokens = cache_read_input_tokens`, `output_tokens = output_tokens`다. **캐시 입력은 전체 입력의 일부**이므로 서버·웹에서 총합을 구할 때 다시 더하면 중복 계산이다. `cached_tokens`는 캐시 읽기만 나타내며, `usage_records`에는 캐시 생성 토큰의 별도 열이 없어 이 문서의 표본처럼 과금 구간을 분리해 저장하지 못한다(사용량 HUD의 `usage_token_daily`에는 `cache_write_tokens` 열이 있다. 아래 "사용량 HUD 비용 경로" 절). Claude의 청구액은 로컬 토큰만으로 확정하지 않는다.

`connector/claude_code_collector.py`는 명시적 `entrypoint`·`clientPlatform`으로 `claude-code`/`claude-cli`와 `claude-desktop`/`desktop-app`을 구분하고, 출처가 없거나 충돌하면 `claude-unknown`/`unknown`을 사용한다. `connector/adapters/claude_code.py`는 이 분류를 세션·Run·단계 이벤트까지 유지한다. `tests/unit/test_claude_code_collector.py`에 표본 형식, 출처 구분, 토큰 계산 및 어댑터 전송 검사를 반영했다.

**검증:** 변경 당시 선택된 Python 검사에서 `119 passed, 3 skipped, 1 warning`; Ruff 검사·형식 검사와 `git diff --check` 통과(`python -X utf8` 사용). Windows 기본 인코딩으로 실행한 아키텍처 검사의 `UnicodeDecodeError`는 UTF-8 실행에서 재현되지 않았다. 이 검증은 코드·테스트 및 원본 파일 표본 대조이며, Claude 수집기를 재시작해 새 기록을 데모 서버와 브라우저에서 끝까지 대조한 결과는 아니다. 이 절에서 확인한 표본과 구현 상태를 기존 Windows 데모의 완료 항목으로 소급하지 않는다.

**다음 작업:** (1) Claude CLI·데스크톱의 신규 턴을 원본→서버 DB→사용량 API→관제 화면으로 대조, (2) 캐시 재합산 오류와 비용 미확인 표시 정리, (3) Antigravity 데스크톱 원본 표본 확인, (4) Python v1의 검증된 기능을 기준으로 Rust v2 이식 순서 확정. 실제 수집기 재시작과 배포 시점은 별도 확인한다.

## 현재 로컬 파일 위치 (2026-12-07)

- 데모 데이터베이스: `C:/TeamProject_2/agentcenter/data/local-demo/agentcenter_demo.db`
- 데모 서버 로그: `C:/TeamProject_2/agentcenter/logs/local-demo/`
- Windows·WSL 등록 정보: `C:/TeamProject_2/agentcenter/data/local-demo/secrets/`
- 1·2단계 실측 증거: `C:/TeamProject_2/agentcenter/data/local-demo/evidence/` (`codex_stage1_evidence.json`, `codex_stage2_probe.json`)
- 테스트 임시 자료와 12월 6일 위키 작업 자료: 각각 `data/test-runs/`, `data/archive/wiki-20261206/`
- 아래의 `C:/AI4_02` 경로는 당시 실행 이력이다. 현재 시작 스크립트는 프로젝트 내부 경로를 사용한다.
- 서버 재시작 시 로그 파일 이름에 시작 시각을 넣어 기존 로그를 덮어쓰지 않는다. 2026-12-07 최초 경로 변경 직후 재시작에서는 기존 이름의 local·WSL 로그가 초기화되어, 이동 전 전체 로그는 보존되지 않았다. DB 무결성·Run 조회와 두 API의 health 200은 별도 확인했다.

## 공통 수집 오류 보완 (2026-12-07, 2단계)

문제: 같은 턴을 먼저 `running`으로 보낸 뒤 완료 기록을 읽어도 `turns_sent`가 턴 ID만 기억해 완료 상태를 보내지 않았다. 세션 총량을 먼저 보낸 후 턴 사용량을 읽으면 같은 토큰을 다시 보냈다. 배치 일부가 거부돼도 전체 스냅샷을 확정했다.

원리: 수집 원본의 작업 ID·상태·토큰을 읽는다. 마지막 전송 상태가 달라지면 새 상태를 보낸다. 이미 전송한 세션·턴 사용량과 새 원본값을 비교해 남은 총량 안에서만 추가 사용량을 보낸다. 서버 응답에서 거부·누락이 있으면 상태 확정을 되돌리고 같은 이벤트 ID로 재시도한다. 서버가 이미 수용한 항목은 중복으로 처리할 수 있다.

수정 파일: `connector/collector_common.py`(공통 전송·상태 저장), `tests/unit/test_codex_collector.py`(세 입력 순서의 회귀 검사). 상태 파일에 `turn_status`와 `turn_seen_usage`를 추가했다. 구버전 상태 파일은 기존 필드를 읽으며 새 필드가 없으면 기본값을 사용한다. 이 수정은 앞으로 보낼 사용량의 중복을 막으며 이미 서버에 중복 기록된 과거 값을 자동으로 되돌리지는 않는다. 거부가 지속되면 같은 배치를 반복 재시도하므로 원인 제거 전에는 해당 세션의 진전이 멈출 수 있다. 이는 거부 항목을 수용한 것으로 잘못 확정하는 것보다 보수적인 선택이다.

검증: 새 회귀 검사 3건은 수정 전 모두 실패하고 수정 후 통과했다. Codex 및 다른 주요 수집기·어댑터 계약·관측 통합 검사 121 passed, 3 skipped, 1 warning. Ruff 통과. 더 넓은 Windows 실행에서는 185 passed, 3 skipped, 3 failed였으며 실패 3건은 `test_local_agent_collector.py`의 `os.symlink`가 현재 점검 계정의 Windows 권한 부족으로 실패한 사례다. 실제 설치본 재배포와 신규 CLI·데스크톱 작업의 서버·화면 대조는 아직 수행하지 않았다.

## Codex 데스크톱 파일 수집 연결 (2026-12-07)

실제 Windows `~/.codex/sessions`에서 `session_meta.originator`의 `Codex Desktop`, `codex_exec`, `codex-tui` 값을 확인했다. `source=vscode`는 데스크톱 기록에도 있어 단독 분류 근거로 사용하지 않는다. 명시적 originator가 `Codex Desktop`이면 `client_name=codex-desktop`, `surface=desktop-app`으로, `codex_exec`·`codex-tui`이면 기존 `codex`·`codex-cli`로 전송한다. 그 밖에는 `codex-unknown`·`unknown`으로 남긴다. 서버는 머신과 client_name별로 에이전트를 찾으므로 데스크톱과 CLI가 별도 에이전트가 된다. 관제센터 에이전트 카드·작업 표도 이 구분을 표시한다.

Windows용 Python 파일 수집기를 `AgentCenter Windows Codex` 사용자 로그온 예약 작업으로 설치했다. 기존 Windows 데모 커넥터 등록 정보에서 자격증명을 읽어 프로젝트 내부 `data/local-demo/secrets/windows_codex.env`에 접근 권한을 제한해 저장한다. Python 수집기를 작업의 직접 실행 대상으로 등록해 작업 중지 시 수집기 프로세스도 종료됨을 확인했다. 상태 파일은 `data/local-demo/windows-codex/`, 로그는 `logs/local-demo/`에 있다. Codex 원본 기록은 Codex 앱의 사용자 홈 경로에서 읽기만 한다.

실측: 수정한 스캐너는 최근 Windows 세션 2건을 데스크톱으로 분류했다. 설치한 수집기의 실제 배치 수용 후 데모 DB에 `codex-desktop`/`desktop-app` 에이전트 1개, 연결 Run 7개(완료 4·유휴 2·진행 1), 사용량 행 12개를 조회했다. 이 수치는 2026-12-07 점검 시점의 기존·진행 중 기록이며 새 모델 요청의 단일 턴 원본 대조 결과는 아니다. 웹 검사 227 passed, TypeScript·Vite build 통과, `/app/` HTTP 200. Python 관련 124 passed, 3 skipped, Ruff 통과. 브라우저에서 해당 행의 실제 표시를 눈으로 확인하는 일과 데스크톱 새 턴의 원본·서버 필드별 대조는 남았다. Codex 웹 작업은 이 로컬 파일 수집 경로의 검증 대상이 아니다.

추가 점검(2026-12-07): 실제 데스크톱 rollout 한 건에서 파일 수정 시각이 마지막 JSONL 이벤트보다 약 65분 과거로 남아 있어, 기존 수정 시각 기준의 활성 파일 필터가 완료 턴 하나를 건너뛰었다. 스캐너가 일반 JSONL의 처음과 끝에서 유효한 이벤트 시각을 읽어 파일 수정 시각과 함께 최신 활동 시각으로 사용하도록 수정했다. 압축된 과거 `.zst` 파일에는 비용을 줄이기 위해 종전 수정 시각 선별을 유지한다. 수정 전 5개 완료 턴 중 1개가 서버에 없었고, 수집기 재시작 후 실제 데스크톱 세션 2건의 완료 턴 10개 모두에서 원본과 DB의 상태·모델·입력·출력·캐시 토큰이 일치했다. Chrome의 기존 AgentCenter 창에서 `Codex · 데스크톱 앱` 에이전트 카드와 작업 행도 실제 표시됨을 확인했다. 이 대조는 해당 시점의 로컬 기록에 한정하며 Codex 웹 수집이나 Windows 재로그인 자동 시작의 검증은 아니다. 관련 Python 단위·Run 투영·관측 통합 검사 62 passed, 3 skipped, 1 warning; Ruff 및 `git diff --check` 통과. 단, 작업 스케줄러 상태 조회는 현재 점검 세션의 CIM 접근 거부로 재확인하지 못했다.

## 토큰 사용량·예상 비용의 표시 요구와 현재 차이 (2026-12-07)

수집기는 Codex 턴의 입력·출력·캐시 입력 토큰을 관제센터 서버의 `usage_records`에 저장한다. 캐시 입력은 입력 토큰의 일부다. **설명용 예시**로 입력 100(캐시 60 포함)·출력 20이면 새 입력은 40, 총 토큰은 `100+20=120`이다. 캐시 60을 총합에 다시 더하면 180으로 중복된다. 실제 Windows Codex 데스크톱 완료 턴 10건에서 원본과 DB의 세 필드 일치는 위에서 확인했다. 이는 서버 저장 확인이며 전체 화면의 합계 정확성 확인과는 구분한다.

비용은 단가·모델·통화가 확인된 직접 API 사용량에 한해 `(입력−캐시 입력)×일반 입력 단가 + 캐시 입력×캐시 입력 단가 + 출력×출력 단가`로 **단순 추정**할 수 있다(단가가 100만 토큰당 가격이면 각 토큰 수를 100만으로 나눈다). 캐시 쓰기 등 별도 과금 구간, 할인·구독·무료 한도·공급자 청구 조정은 이 식만으로 반영할 수 없다. 따라서 토큰값만으로 실제 청구액을 확정할 수 없으며 Codex 데스크톱 앱의 로컬 사용량에 API 가격을 그대로 적용해 실제 결제 금액이라고 표시하지 않는다. `usage_records` 경로에서는 Codex·Claude 수집기가 `estimated_cost`를 보내지 않고 서버는 전달된 비용만 통화별로 합산한다. 별도의 사용량 HUD 경로는 서버 가격표로 비용을 계산한다(아래 "사용량 HUD 비용 경로" 절). 단가·가격표 버전·과금 방식이 검증되지 않은 비용은 `–`(미확인)로 둔다. 계산 기준과 출처는 [당시 화면설계서 §3.15](../v1.0.2/18_화면설계서_v1.0.2.md)를 따른다.

관제센터 서버의 실제 사용량은 `GET /api/v1/usage/summary`를 통해 `#usage` 화면과 메인 관제센터 화면의 토큰 KPI·차트에 표시해야 한다. **현재 상태**: `#usage`는 저장된 토큰을 집계하는 경로가 있지만 실제 Chrome 화면의 숫자 표시를 끝까지 검증하지 못했다. 이 절은 수정 전 요구와 관측을 기록한 것이다(당시 메인 화면은 토큰 KPI `–`, 차트 `집계 데이터 없음`이었고 총합·구성비는 캐시를 입력에 다시 더해 과대 표시할 수 있었다). 중복 계산은 2026-12-07 2단계에서 고쳤고 배포 후 `#usage`까지 대조했다. 메인 화면은 "배포·실측 확인"의 후속 점검에서 다시 확인했다.

## Antigravity CLI 모델 수집 (2026-12-07)

**왜 필요했나:** 관제센터 "에이전트 실시간 상태"에서 antigravity만 "모델 미확인"이었다. 한도 소진이 아니라 수집기가 모델을 읽지 않았기 때문이다(`gemini_collector.py`에 모델 처리가 없었다).

**원본에서 확인한 것(WSL, 읽기 전용):** `~/.gemini/antigravity-cli/conversations/*.db`의 `gen_metadata` 테이블(생성 호출당 1행, 행 크기 수백 KB의 protobuf)에 모델이 있다. 필드 1(메시지) 안의 **필드 19 = 모델 id**(`gemini-4-hydrogen`, 61행 중 60행), **필드 21 = 표시명**(`Gemini 4 Hydrogen (High)`, 61행 전부)이다. 같은 값이 `~/.gemini/antigravity-cli/log/*.log`의 `Propagating selected model override ... label="..."`에도 나온다. `executor_metadata`에는 설정 후보(`gemini-4-hydrogen-tiered-high` 등)가 있어 실제 응답 모델로 쓰지 않았다. 마지막 행에 모델 id가 없는 경우가 있어 최근 3행에서 id를 찾고, 없으면 표시명을 쓴다. 토큰 수로 보이는 필드는 찾지 못했다(필드 11·12의 정수쌍은 용도 미확인이며 토큰으로 가정하지 않았다).

**바꾼 것:** `connector/gemini_collector.py`에 `_gemini_model()`을 추가하고 `scan_gemini()`가 스냅샷의 `model`을 채우게 했다. `steps` 파싱이 실패해도 모델은 읽는다. 모델 id 형식(영숫자·`.`·`_`·`-`)이 아닌 값은 버려 본문 조각이 새지 않게 했다. `local_agent_collector`가 `scan_gemini`를 그대로 사용하므로 WSL 서비스에도 적용된다.

**검증:** `tests/unit/test_gemini_collector.py` 신규 6건(id 읽기, 마지막 행 id 없음 대체, 표시명 대체, 비모델 문자열 무시, 테이블 없음, 수집기 `response_model` 전송)을 포함해 파일 전체 통과, Ruff 통과. 실제 WSL 대화 DB 2개에 `_gemini_model()`을 읽기 전용으로 실행해 둘 다 `gemini-4-hydrogen`을 얻었다. 같은 실행의 `local_agent_collector` 관련 3건은 기존 Windows symlink 권한 실패다.

**배포:** WSL의 설치본 `~/.local/share/agentcenter-demo/connector/gemini_collector.py`를 교체(원본은 `gemini_collector.py.bak-20261207`로 보관)하고 `agentcenter-demo-collector.service`를 재시작했다. 재시작 후 active이며 배치 `accepted=2, rejected=0`을 확인했다.

**서버 반영 확인(2026-12-07 16:52):** 수집기는 DB 본체뿐 아니라 `-wal` 파일 수정 시각도 활동 근거로 쓴다. Antigravity를 열면서 `-wal`이 16:48에 갱신되어 두 기존 대화가 활성 창에 들어왔고(대화 DB 본체의 마지막 수정은 12월 5~6일), 재시작 직후 스캔에서 두 세션이 `rest` 상태·`model='gemini-4-hydrogen'`으로 잡혔다. 데모 DB를 읽기 전용으로 조회해 antigravity 에이전트의 Run 2개에 `response_model='gemini-4-hydrogen'`, `model_evidence='observed'`가 저장된 것을 확인했다(마지막 관측 16:52:32). 이는 기존 대화에서 읽은 값이다.

**아직 확인하지 못한 것:** 관제센터 카드에 "최근 수집 모델"이 실제로 표시되는지(화면은 직접 보지 못했다), 새 Antigravity 대화(새 DB 파일)에서도 모델이 읽히는지. 요청 모델, 토큰 사용량, 데스크톱 앱 수집은 여전히 미구현이다.

## Antigravity 데스크톱 앱 수집 가능 범위 확인 (2026-12-07)

현재 `connector/gemini_collector.py`와 `connector/local_agent_collector.py`의 Antigravity 항목은 기본적으로 `~/.gemini/antigravity-cli/conversations/*.db`, 대화 요약 DB, `presence/*.lock`을 읽는 **Antigravity CLI용** 경로다. CLI에서는 세션 시작·종료와 파일 시각에 따른 `running`/`idle` 관측을 만들 수 있지만, 대화 DB의 누적 토큰 필드를 확인하지 못해 `usage_reported`를 보내지 않는다. step payload의 일부 문자열은 최선 노력 방식이며 정확한 작업 내용이라고 보장하지 않는다.

현 데모 DB의 Antigravity 에이전트 1개도 `client_name=antigravity`, `surface=antigravity-cli`다. 이 행은 **데스크톱 앱의 작업이나 토큰이 수집됐다는 증거가 아니다.** 현재 코드에는 Antigravity 데스크톱 앱 전용 원본 경로·출처 판별·수집기 등록과 실환경 원본→서버 대조가 없다. 따라서 지금은 데스크톱 앱의 세션·모델·입출력·캐시 토큰을 자동 수집할 수 있다고 판정하지 않는다. 데스크톱 앱 원본 형식과 접근 가능 필드를 확인한 뒤 CLI와 구분되는 `surface` 및 실측 검증을 설계해야 한다. Codex 데스크톱에 적용한 분류·수집 결과를 Antigravity 데스크톱에도 적용된 것으로 확대하지 않는다.

## 현재 상태 요약 (2026-12-04)

- 1단계: Windows Codex App Server의 실제 턴에서 요청·관측 모델, 완료 상태, 입력·출력·캐시 토큰과 수집 시각을 대조했다. 해당 조합의 실측은 완료했으며 전체 클라이언트·모델 조합을 검증한 것은 아니다.
- 2단계: Windows 로컬 수집기와 동의·등록 설치 스크립트, 로그인 시 시작 예약 작업, 재시도 대기열·중복 방지, 모델 수동 등록 및 요청·관측 모델 표시를 구현했다. 실제 설치본의 서버 전송·재시작을 확인했다.
- 3단계: WSL Ubuntu에 호스트 수집기와 Linux Codex 수집기를 사용자 systemd 서비스로 설치했다. 기존 세션 관측 후 **새 Linux Codex CLI 요청**을 실행해 모델과 입력·출력·캐시 토큰이 관제센터 기록과 일치함을 확인했다. 캐시 토큰 수집 누락은 수정했다.
- 직접 체험: 로컬 시작 주소 `http://127.0.0.1:8002/`가 실제 데이터 화면으로 연결된다. 데모 조직 operator 계정으로 Run 4건 조회까지 확인했다. 이 주소는 개발용 서버 실행 중에만 유효하다.
- 남은 검증·기능 차이: 실제 Windows 로그아웃·재로그인(수집기·API 자동 시작 트리거의 실측), WSL 배포판 자동 시작, macOS 실기기 검증은 완료하지 않았다. API 서버 로그인 자동 시작은 예약 작업 `AgentCenter Demo API`로 구성했다(실제 재로그인 동작은 미검증). Codex 파일 수집기는 프로젝트 이름만 전송하고 전체 실행 경로는 관제 이벤트에 보내지 않는다. 요청 모델은 `thread_settings_applied`에서, 턴 완료는 `run_id=turn_id` 턴 Run으로 각각 보완됐다(세션 Run은 재개 단위로 `idle` 유지).

아래는 단계별 **당시 관측과 이후 보완**을 시간순으로 기록한 내용이다. 이전 단계의 결측이나 미완료 판정은 이후 절에서 해결됐을 수 있다.

## 1단계 — 실측 데이터 확정

점검일: 2026-12-04. 대상: Codex CLI 0.173.0, Windows NT 10.0.26300.0. 상태: 단일 조합 실측 대조 완료.

## 확보한 증거

- `C:\AI4\agentcenter\verification_logs\20261203T034419Z-fd281df6.txt`: Codex App Server 호출 1건. 요청 모델과 관측 모델 `gpt-6.2-sol`, 상태 `completed`, 입력 19,205, 출력 5, 캐시 입력 15,488, 합계 19,210.
- `uv run --python 3.12 --extra dev pytest -q tests/unit/test_codex_collector.py tests/unit/test_run_projection.py`: 26 passed, 2 skipped.
- `tests/integration/test_observability.py::test_codex_verified_turn_replay_preserves_observed_fields`: 1 passed. 위 검증 로그의 모델·상태·토큰 값을 테스트용 SQLite 서버의 `POST /events/batch`로 재전송하고 `GET /runs/{id}`에서 대조했다. 이 검증은 기록된 수치를 재전송한 결과다.
- 현재 Windows의 `~/.codex/sessions`에 대해 `scan_codex`를 실제 실행했다. 반환된 최근 세션 1건은 `status=rest`, `project=TeamProject_2`였고 모델·요청 모델·입출력 토큰은 비어 있었다. 이 원천만으로 모델 일치와 사용량을 확정할 수 없다.
- `scripts/verify_codex_appserver.mjs`로 실제 Codex App Server 턴을 실행했다. 원본 증거는 `C:\AI4_02\codex_stage1_evidence.json`에 저장했다. 요청 모델과 로컬 rollout `turn_context`의 관측 모델은 `gpt-6.2-sol`로 일치했다. 턴은 `completed`, 입력 19,225, 출력 5, 캐시 입력 15,488, 합계 19,230이었다. 원본 완료 시각은 `2026-12-04T07:13:02.086Z`, 수집 시각은 `2026-12-04T07:13:02.160Z`였다.
- 위 실측 증거 파일을 읽는 `test_codex_live_turn_evidence_reaches_run_view`가 `POST /events/batch`→`GET /runs/{id}`의 모델·상태·토큰·원본 시각을 대조하고 서버 수신 시각이 별도로 기록됨을 확인했다. 실측 대조와 기존 로그 재전송 테스트 2 passed. 이 테스트는 격리된 SQLite 관제센터를 사용했다.

## 코드 대조 결과

- `connector/codex_collector.py`는 로컬 세션의 모델·상태·입출력 토큰을 읽는다. 현재 생성하는 `SessionSnapshot`에는 `requested_model`이 없어 `collector_common.py`가 전송하는 요청 모델은 비어 있다.
- 수집기는 프로젝트 이름을 추출한다. 전체 실행 경로는 현재 관측 이벤트에 보내지 않는다.
- 1단계 당시 App Server 검증 로그의 캐시 입력 토큰은 Codex 로컬 수집기의 `SessionSnapshot` 및 사용량 이벤트에 연결되지 않았다. 캐시 입력 토큰은 3단계 Linux 실검증 후 연결했다.
- 1단계 당시 파일 기반 Codex 수집기는 요청 모델과 캐시 입력 토큰을 수집하지 않았다. 이번 T048 대조는 App Server 검증 스크립트가 수집한 단일 턴 증거로 수행했다. 설치본의 백그라운드 상시 전송은 2단계에서 검증했다.

## 1단계 판정과 2단계 연결

T048의 한 조합(Codex CLI 0.173.0, Windows NT 10.0.26300.0, 모델·상태·사용량 이벤트)에 대해 원본 필드와 서버 조회 필드를 대조했다. 증거 참조는 위 JSON 파일, 확인 시각은 2026-12-04T07:13:02.160Z다. 테스트 서버는 FastAPI `TestClient`와 임시 SQLite로 격리했다. 운영 커넥터 등록과 설치본을 통한 자동 전송은 수행하지 않았다. 따라서 capability 전체를 `verified_auto`로 승격하지 않는다.

이후 같은 날 Codex CLI 0.174.0(WSL)·0.173.0(Windows) 파일 수집 경로와 턴 단위 Run·catalog 조인까지 실측 대조를 확장해 `specs/005-agent-observability/verification_record.md` 결과란에 필드별 증거·판정을 기록하고 `tasks.md` T048을 완료 처리했다. Claude Code·ChatGPT·Gemini 등 나머지 조합은 미실측으로 manual/unknown을 유지한다.

2단계는 실제 설치본에 App Server 수집·전송을 연결하고, 같은 턴의 파일 기반 관측과 사용량 중복을 차단하며, 모델 불일치·결측을 UI에 표시하는 작업이다. 설치본 인수 검증에서 실제 서버 등록과 자동 재전송을 대조한다.

## 2단계 — Windows 설치본과 권한 흐름

Windows 데모 설치 및 실제 전송 확인. 구현·설치일 2026-12-04.

- `scripts/windows_demo_collector.mjs`: 30초 heartbeat, 사용자가 허용한 주기의 App Server 모델 점검, 턴 ID 기반 이벤트 ID, 디스크 대기열·중복 전송 방지·재시도, 중복 실행 잠금. 기본 모델 점검 간격은 24시간이며 설정으로 변경 가능하다.
- `scripts/install_windows_demo.ps1`: 최초 실행 시 로컬 Codex 메타데이터 읽기와 주기적 모델 호출 동의를 각각 요청한다. 일회용 enrollment token으로 커넥터를 등록하고 사용자별 설정 파일의 접근 권한을 제한하며 로그인 시 자동 시작 작업을 등록한다. `dist/agentcenter-windows-demo.zip`에 설치 스크립트와 실행 파일을 묶는다.
- `connector/codex_collector.py`: App Server 점검 턴의 표식이 로그 앞부분 또는 뒷부분에 있으면 파일 수집에서 제외한다. 실제 생성한 점검 턴이 스캔 목록에서 제외됨을 확인했다. 첫 사용자 메시지에 AGENTS 지침이 들어오는 Codex 로그도 처리한다.
- 대시보드 `#monitor`에 모델 수동 등록 폼을 추가했다. 자동 확인에 동의하지 않거나 확인에 실패하면 사용자가 머신과 모델을 지정해 `/manual-agents`로 등록할 수 있다. `#runs` 상세에는 요청·관측 모델과 일치 여부를 표시한다.

검증: Node 대기열 재시도·중복 방지 테스트 1 passed. Codex 수집기와 관제센터 기존 테스트 21 passed, 2 skipped. Ruff, PowerShell 구문 파서, Node 구문 검사, 웹 TypeScript·Vite build 통과. 실제 App Server 점검 턴의 모델·토큰 수신과 파일 수집기 중복 제외도 확인했다.

Node.js와 npm으로 설치한 Codex CLI가 있어야 자동 모델 점검을 수행하며, 해당 실행 파일이 없으면 수동 등록 화면을 사용한다. 사용자 승인에 따라 이 PC의 `127.0.0.1:8000` 로컬 관제센터에 데모 조직·머신을 만들고 일회용 토큰으로 수집기를 등록했다. 설치 위치는 `%LOCALAPPDATA%/AgentCenter/DemoCollector`, 작업 스케줄러 항목은 `AgentCenter Demo Collector`다. 로컬 정보 읽기와 주기적 모델 호출 동의를 승인된 설치 옵션으로 전달했다.

설치 직후 예약 작업은 Running이며, App Server 원본과 관제센터 `GET /runs/{id}` 결과가 `completed`, 요청·관측 모델 `gpt-6.2-sol`, 입력 19,217, 출력 5, 캐시 입력 15,488로 일치했다. 로컬 대기열 0건, 전송 완료 1건이다. 예약 작업을 중지 후 다시 시작해 Running, 대기열 0건, 전송 완료 1건, 관제센터 agent online 및 Run 1건을 확인했다. 실제 Windows 로그아웃·재로그인은 수행하지 않았으며, 로그인 시 트리거 자체의 실측은 3단계 인수 검증에 남긴다. 서버 단절 시 대기열 재전송은 Node 통합 테스트로 검증했다.

설치 방법: ZIP을 같은 폴더에 풀고 PowerShell에서 `./install_windows_demo.ps1 -BaseUrl http://127.0.0.1:8000`을 실행한다. 관제센터가 다른 머신에 있으면 HTTPS 주소를 지정한다. 콘솔에서 동의와 enrollment token을 입력한다.

### API 서버 로그인 자동 시작 (2026-12-04 추가)

데모 API는 그동안 개발용 터미널 프로세스라 재로그인·터미널 종료 시 죽는 문제가 있었다. `scripts/start_agentcenter_demo_api.ps1`을 추가해 두 uvicorn 인스턴스(`127.0.0.1:8000` 로컬 UI/API, `172.21.32.1:8001` WSL 게이트웨이)를 숨김 프로세스로 기동한다. 같은 데모 DB `C:\AI4_02\agentcenter_demo.db`를 공유하고, health 200이면 기동을 건너뛰는 멱등 구조다. WSL 게이트웨이 주소가 아직 없으면 최대 60초 기다린 뒤 없으면 8001만 건너뛴다. 로그는 `C:\AI4_02\agentcenter_api_{local,wsl}.{out,err}.log`다. `scripts/register_demo_api_task.ps1`로 사용자 로그온 트리거 예약 작업 `AgentCenter Demo API`를 등록했다.

검증: 수동 프로세스를 내린 뒤 스크립트 실행으로 두 인스턴스 health 200 확인, 예약 작업 수동 실행 결과 0·State Ready·중복 프로세스 없음(멱등)을 확인했다. WSL 수집기는 API 교체 틈을 재시도로 흡수해 `accepted` 흐름이 끊기지 않았다. 실제 Windows 로그아웃·재로그인에서의 트리거 동작은 사용자 재로그인 시 최종 확인이 필요하다.

## 3단계 — 설치본 인수 검증 및 OS 확장

WSL Ubuntu 경로 검증. 점검일 2026-12-04. macOS 실기기 검증은 하드웨어 부재로 보류.

- Windows 예약 작업은 계속 Running이다. 127.0.0.1:8000 API를 약 35초 중지 후 재실행했다. 다음 heartbeat 이후 Windows agent가 다시 online이 됐고 Codex Run은 1건으로 유지됐다. 실제 Windows 로그아웃·재로그인은 수행하지 않았다.
- WSL Ubuntu 26.04에서 Python 3.14.4, `/proc`, systemd 동작을 확인했다. Linux용 `scripts/install_linux_demo.sh`는 사용자 동의 후 커넥터를 등록하고, Python 수집기를 사용자 systemd 서비스로 설치한다. 묶음은 `dist/agentcenter-linux-demo.tar.gz`다.
- WSL은 Windows의 127.0.0.1 API에 접속되지 않아 WSL 전용 가상 네트워크 주소 `172.21.32.1:8001`에 동일한 데모 API를 추가로 실행했다. WSL에서 `/api/v1/health` 응답 200을 확인했다.
- `agentcenter-demo-collector.service`는 active·enabled다. 서비스 재시작 후에도 관제센터에 Linux `local-agent` agent/Run이 각각 1건이고 연결은 online이다. Run 상태는 idle, 이벤트는 `custom:host_metric`와 `run_state_changed`다. WSL 호스트 수집기는 호스트 지표와 로컬 상태를 전송한다. 이 시점에는 Linux Codex CLI 연결 전이어서 이 수집 경로의 LLM 모델·토큰은 관측하지 못했고 사용량 행은 0건이었다. 이후 별도 Linux Codex 수집기를 연결했다.
- WSL user systemd 서비스는 배포판 시작 후 재실행됐다. WSL 배포판 자체의 Windows 로그인 시 자동 시작은 설정·검증하지 않았다. 현재 WSL 가상 네트워크 주소는 재시작 또는 네트워크 재구성 시 바뀔 수 있으므로 고정 주소를 배포 설정으로 사용하기 전 재확인이 필요하다.
- 현재 Windows 관제센터 API 두 인스턴스는 개발용 터미널 프로세스다. Windows 재로그인 후 서버 자동 시작은 구성하지 않았다. Linux/Windows 설치본의 로그인 자동 기동을 최종 판정하려면 서버 상시 실행 구성과 실제 재로그인 검수가 필요하다.

### Linux Codex CLI 연결 검증

2026-12-04 WSL Ubuntu에서 `/home/playdata/.local/bin/codex`의 `codex-cli 0.174.0`과 ChatGPT 로그인 상태를 확인했다. 기존 실제 Linux 세션 1건을 `scan_codex`가 읽었으며, 모델 `gpt-6.2-sol`, 누적 입력 169,642, 출력 1,743을 반환했다. `connector.codex_collector`가 이 세션의 이벤트 3건을 관제센터에 수용시켰고 `GET /runs/{id}`에서도 관측 모델·입출력 토큰이 일치했다.

`scripts/enable_linux_codex_collector.sh`로 `agentcenter-demo-codex.service`를 사용자 systemd에 등록했다. 서비스는 active·enabled다. 재시작 후에도 WSL 머신의 Codex Run 1건, 사용량 행 1건으로 유지됐다. 기존 Linux 세션에는 독립적인 요청 모델과 캐시 입력 토큰이 없어 해당 필드는 결측이다. 이 검증은 기존 실제 세션 관측이며 신규 모델 요청은 실행하지 않았다.

### Linux 신규 모델 요청 실검증 보완

사용자가 기존 세션 관측만으로는 데모 실검증이 부족하다고 지적해 2026-12-04 WSL의 Linux Codex CLI 0.174.0에서 `codex exec --json --skip-git-repo-check -m gpt-6.2-sol`로 `OK` 응답을 요구하는 새 턴을 실행했다. CLI는 `thread_id=01a24014-36c5-78e2-9807-620ee457145b`, 응답 `OK`, `turn.completed`, 입력 17,208, 캐시 입력 13,696, 출력 5를 보고했다. 원래 Codex 세션의 파일은 읽기 전용으로 스캔했다.

Linux 전용 Codex 수집기가 이 신규 턴을 서버로 보냈고 `GET /runs/{id}`에서 관측 모델 `gpt-6.2-sol`, 입력 17,208, 출력 5가 일치했다. 수집기의 `cached_input_tokens` 누락을 고쳐 `collector_common.py`의 영속 상태·델타 전송에 `tokens_cached`를 추가했다. 재배포 후 캐시 입력 13,696도 서버에 기록돼 원본과 일치했다. 기존 사용량 행에 캐시 전용 델타 행 1건이 추가된 형태이며 합산값은 중복되지 않는다. 관련 전용 수집기 테스트는 88 passed, 2 skipped, Ruff 통과.

CLI의 `turn.completed`는 서버 Run에 `idle`로 표시된다. 현재 로컬 파일 수집기는 재개 가능한 세션 상태로 투영하며 턴별 종료 상태를 별도 Run으로 만들지 않는다. 요청 모델은 CLI 명령의 `-m` 인수로 확인했지만 수집기가 읽는 원본 파일에는 독립적인 요청 모델 필드가 없어 Run에는 결측이다. 신규 요청·응답과 모델·입출력·캐시 토큰의 원본 대조는 완료했으며, 턴별 상태 모델링과 요청 모델 자동 수집은 남은 기능 차이다.

대시보드의 **유휴(idle)**는 수집기가 해당 세션에서 현재 진행 중인 작업을 관측하지 못했다는 뜻이다. 오류나 요청 미완료를 뜻하지 않는다. 위 Linux 신규 요청은 CLI에서 `turn.completed`로 끝났고 응답과 토큰도 실측했지만, 대시보드가 재개 가능한 **세션 단위** Run으로 표현해 `idle`로 보인다. 따라서 이 데모의 `idle`만으로 개별 요청의 성공·완료 여부를 판단해서는 안 된다. 향후 턴별 완료 상태를 별도 기록·표시해야 이 차이가 해소된다.

### 턴 단위 Run 모델링 (2026-12-04 구현)

위 잔여 차이를 해소하기 위해 파일 수집기에 턴 단위 Run emit을 추가했다. rollout의 `turn_context`(turn_id·시작)와 `event_msg/task_complete`(turn_id·completed_at·last_agent_message)를 추적해 `run_id=turn_id`의 `run_state_changed`를 보낸다 — App Server 데모 수집기(session_id=thread, run_id=turn)와 동일 계약이며 세션 Run은 재개 가능 단위로 `idle`을 유지한다. 완료 이벤트를 놓친 중간 `turn_context`는 running으로 오인하지 않도록 가장 마지막 turn_context만 running 후보다(head+tail 스캔 절단 대응). `SessionTrack.turns_sent`(최근 500개)로 중복 emit을 막고, 상태 영속은 기존 seq 롤백 경로를 그대로 사용한다.

검증: `test_codex_collector.py`에 턴 스캔·emit 1회성 회귀 테스트를 추가해 27 passed, 2 skipped, Ruff 통과. Windows CLI 0.173.0 신규 턴(`01a240fa-…`, `-m gpt-6.1-sol`)의 rollout에서 turn 1건 `completed`·요청=관측 모델을 실측 확인했다. WSL `agentcenter-demo-codex.service`에도 재배포·재시작했다. head+tail 중간 구간 턴 누락은 남은 한계다.

### 턴 Run 서버 반영·턴별 사용량 (2026-12-04 검증·구현)

WSL codex 수집기가 재기동된 뒤 `heartbeats`/`events/batch`가 network timeout을 반복하는 장애를 확인했다. 원인은 WSL 가상 스위치 재생성으로 WSL IP가 `172.21.32.x`→`172.21.42.x` 대역으로 바뀐 뒤 Windows 측 API 프로세스(개발용 터미널 기동)가 종료된 것이었다. Windows API를 `127.0.0.1:8000`과 WSL 게이트웨이 `172.21.32.1:8001` 두 인스턴스로 `AGENTCENTER_DB_PATH=C:\AI4_02\agentcenter_demo.db`로 재기동해 복구했다(두 인스턴스는 같은 데모 DB 공유 — SQLite 파일 경로 기준). WSL collector.env의 `AGENTCENTER_BASE_URL=http://172.21.32.1:8001`은 게이트웨이 주소라 WSL IP 대역 변경과 무관하게 유효함을 확인했다.

터치한 WSL rollout(`01a24014-36c5-…`) 재스캔으로 `session_started`+턴 `run_state_changed`가 서버에 수신됐고, `runs` 테이블에 `external_run_id=01a24014-3cde-…`(rollout 내 turn_id와 일치)·`status=completed`·요청=관측 `gpt-6.2-sol`인 턴 Run이 실제 생성됨을 DB로 확인했다. 세션 Run은 `idle`을 유지한다.

턴별 사용량: rollout의 `token_usage_record`(event_msg가 아닌 최상위 레코드)에 `turn_id`·`turn_token_usage`(턴 내 누적, 응답마다 갱신 — 실측에서 `Σusage == 마지막 turn_token_usage` 확인)가 있음을 확인하고 수집에 추가했다. `TurnSnapshot.tokens_*`에 턴 누적을 싣고, `collector_common`이 턴 run에는 `usage_reported`(run_id=turn_id, 누적 델타 — `SessionTrack.turn_usage`로 추적)를, 세션 run에는 `total_token_usage` 누적 − 관측 턴 합계의 잔여만 보낸다. 잔여는 스캔 창 밖 턴과 집계 오차(대용량 rollout 1건에서 Σ턴=108,328,358 vs 세션 총량=107,876,522, 약 +0.4%)를 흡수하며 baseline은 단조 증가로 유지해 이중 집계·재emit 부풀림을 막는다. 턴 토큰이 없는 수집기는 잔여=총량이라 기존 동작과 동일하다.

검증: `test_codex_collector.py` 29 passed, 2 skipped(턴 토큰 스캔·세션 잔여+턴 usage emit·델타 회귀 추가), Ruff 통과, 수집기 테스트 160 passed(기존 Windows symlink 권한 실패 3건 제외). 65턴 실측 rollout에서 스캔 창 내 5턴의 토큰이 턴 스냅샷에 정상 부착됨을 확인했다. WSL `agentcenter-demo-codex.service` 재배포·재시작 완료.

### 직접 조작할 수 있는 로컬 화면

2026-12-04 현재 빌드된 웹 화면은 Windows 로컬 API의 `http://127.0.0.1:8000/app/`에서 제공한다. `scripts/demo_browser_login.mjs`를 Windows loopback의 `http://127.0.0.1:8002/`에서 실행해 기존 로컬 데모 세션을 브라우저 쿠키로 전달하고 실제 데이터 모드(`/app/?demo=0`)로 이동시킨다. 세션 토큰은 URL이나 로그에 출력하지 않는다. 데모 사용자 역할은 로컬 데모 DB에서 operator로 설정해 관제 화면의 모델 수동 등록을 직접 시험할 수 있다.

접속 검증: 시작 URL의 최종 화면 HTTP 200, 같은 브라우저 쿠키로 `/api/v1/me` HTTP 200(데모 조직 operator), `/api/v1/runs` HTTP 200 및 Run 4건을 확인했다. 화면에서 `실행`, `세션`, `모니터`, `사용량` 메뉴를 눌러 Windows/WSL 수집 결과를 볼 수 있다. 이 주소는 현재 Windows PC에서만 접속 가능하며, 개발용 API 프로세스와 로컬 시작 프로세스가 실행 중이어야 한다.

### catalog 스레드 모델·토큰 결측 보완

1단계에서 `scan_codex`가 반환한 세션의 모델·토큰 공란은 rollout 부재가 아니라 `~/.codex/sqlite/codex.db`의 `local_thread_catalog`(Codex Desktop/VSCode 스레드)에서 생성된 행이었다. catalog 스키마에는 모델·토큰 컬럼이 없으므로 결측이 구조적이었다.

2026-12-04 `connector/codex_collector.py`를 수정했다. rollout 파싱을 `_scan_rollout`으로 분리하고, catalog 행에 대응하는 rollout이 스캔 생존 창 밖이어도 `thread_id`(rollout 파일명 UUID와 동일)로 조인해 모델·토큰·상태·제목을 보강한다. rollout이 없거나 probe이면 기존처럼 제목·프로젝트만 보낸다. head 읽기 범위도 64KB→256KB로 늘려 `session_meta.base_instructions`가 큰 세션에서 첫 `turn_context`를 더 잘 포착한다. 실제 `~/.codex` 데이터로 catalog 세션에 모델 `gpt-6.2-sol`과 누적 토큰이 채워짐을 확인했다. `tests/unit/test_codex_collector.py`에 조인·미조인 회귀 테스트 2건을 추가해 23 passed, 2 skipped, Ruff 통과.

파일 기반 수집의 요청 모델: rollout의 `event_msg/thread_settings_applied`가 `thread_settings.model`에 `-m`·`/model` 등 적용 설정값을 기록함을 2026-12-04 실측으로 확인했다(CLI 0.173.0, `codex exec -m` 3개 모델). `_scan_rollout`이 이를 `requested_model`로 수집하며 세션 중 변경 시 마지막 값을 취한다. 해당 이벤트가 없는 구버전 rollout은 결측으로 남는다.

같은 날 Windows Codex CLI 0.173.0에서 `codex exec --skip-git-repo-check -m <model>`로 모델별 실측을 추가했다(작업 디렉터리 `C:\AI4\codex_model_test`). `gpt-6.1-sol`(session `01a24042-29c3…`), `gpt-6-luna`(`01a24042-662e…`), `gpt-6-astra`(`01a24042-a8b6…`) 각각 `OK` 응답·`turn.completed`를 반환했고, `scan_codex`가 요청·관측 모델 일치와 `token_count.total_token_usage` 원본값(입력 17,733/17,898/18,525, 캐시 13,824/13,184/13,824, 출력 5)을 정확히 읽었다. 사용 모델 목록은 `~/.codex/models_cache.json`(12종)이다. 이 실측은 Windows 파일 수집 경로 기준이며 App Server 경로의 모델별 대조는 별도다.

## Windows Claude 수집기 연속 전송 검증 (2026-12-07)

`python -m connector.claude_code_collector`를 Windows에서 약 100초 포그라운드로 실행했다(폴링 15초, 하트비트 30초, 상태 파일 `data/local-demo/windows-claude/state.json`로 Codex 상태와 분리, 기존 Windows 데모 커넥터 자격증명 재사용). 첫 사이클은 세션 1건에 이벤트 4건을 전송해 모두 수용됐고(`accepted=4 rejected=0`), 이후 사이클은 변경분만 수용됐다. 서버에서 `claude-desktop`/`desktop-app` 에이전트가 online이며 마지막 수신 시각이 실행 시점과 일치했다.

한계: 설치·자동 시작(상주)은 이 검증에 포함하지 않았다. 100초 포그라운드 실행이며 장시간·재부팅 동작, WSL의 Claude 수집, Claude CLI 새 세션의 같은 경로 확인은 남았다. 전송 후 `claude-desktop` 에이전트의 서버 기록은 기존 수동 전송 기록과 이어진 것이므로 중복 계상 여부(첫 사이클 usage=1)는 `#usage`에서 별도로 대조해야 한다.

사용량 중복 대조(같은 날): 수집기 상태 파일의 세션별 누적 전송값 합(입력 84,912,122·출력 407,004·캐시 83,893,558)이 서버 `GET /api/v1/usage/summary`의 `claude-desktop` 합계(3건)와 세 필드 모두 일치했다. 수동 전송분과 겹치는 중복은 없었다. 이후 원본은 현재 대화가 이어져 계속 늘어나며(입력 86,165,186), 수집기를 다시 켜면 차이만 델타로 전송된다. 서버 개별 행 3건의 값은 직접 열람하지 않았다(데모 DB 파일 경로 미확인).

### WSL Claude CLI 새 세션 수집 검증 (2026-12-07)

WSL Ubuntu의 Claude Code 2.1.337(`~/.local/bin/claude`)로 새 세션을 실행했다(`claude -p`, 모델 `claude-sonnet-5-5`). CLI 자체 보고값은 일반 입력 2·캐시 생성 11,756·캐시 읽기 9,444·출력 4이며, 수집기 계약상 기대 전송값은 입력 21,202(=2+11,756+9,444)·출력 4·캐시 9,444다.

발견 1 — **WSL 상시 서비스(`local_agent_collector`)는 Claude 세션·상태만 보내고 토큰은 보내지 않는다.** 이 수집기는 전용 수집기와의 이중 계상을 막으려고 `usage_reported`를 내지 않는다. 상태 파일의 `claude:*` 세션 3건에도 토큰이 비어 있었다. 따라서 이 시점에는 "Claude 상주 수집기 설치안 비교"의 1번(`local_agent_collector`)을 택하면 Claude 토큰은 수집되지 않았다. 이후 `AGENTCENTER_LOCAL_USAGE_SOURCES=claude` 허용으로 1번에서도 토큰을 계량하게 됐다(아래 "1단계 구현 — 소스별 usage 허용" 참조).

발견 2 — **WSL에 배포된 `connector/` 사본이 저장소보다 오래돼 있었다.** 첫 전송은 입력 2·캐시 없음으로 올라갔고(분류 코드도 없었다). 사본을 저장소 기준으로 교체한 뒤(백업 `connector.bak-20261207b`) 같은 수집기를 다시 실행하자 상태 파일이 입력 21,202·출력 4·캐시 9,444, 분류 `claude-code`/`claude-cli`로 갱신됐다.

서버 대조: `claude-code` 사용량이 입력 3,410→24,612(+21,202), 출력 4→8(+4), 캐시 649→10,093(+9,444)로 늘어 기대값과 정확히 일치했다. 첫 전송의 잘못된 값은 델타로 보정돼 합계에 중복이 남지 않았다.

한계: 수집기는 포그라운드로 각 약 40~50초 실행했고 상주 서비스로 등록하지 않았다. 대화형 CLI 세션(`-p`가 아닌)과 장시간 동작은 확인하지 않았다.

## Codex와 Claude 검증 수준 비교 (2026-12-07)

두 도구는 검증 깊이가 다르다. Codex는 독립 정답을 만들어 여러 단계로 검증했고, Claude는 표본 대조와 전송 확인 수준이다. 아래는 이 문서의 기록 기준이며 코드를 새로 확인한 내용은 아니다.

| 항목 | Codex | Claude |
|---|---|---|
| 정답 기준 | App Server 스크립트로 요청 모델·토큰을 직접 얻고 증거 JSON을 저장했다. CLI `turn.completed` 보고값도 있다. | 도구 자체 보고값과 원본 transcript. WSL 새 세션은 CLI가 출력한 usage를 정답으로 썼다. Windows는 원본 표본을 화면 개별 토큰까지 대조했으나, 오늘의 Windows 대조는 수집기 상태 파일↔서버 비교라 전송 정확성만 보여 주고 원본 값의 정확성과는 별개다. |
| 새 턴 시험 | Windows·WSL에서 모델을 바꿔 새 턴 여러 번, 데스크톱 완료 턴 10건을 원본↔DB 대조 | WSL CLI 새 세션 1건. Windows 쪽은 진행 중인 대화 세션을 읽었고 Windows에는 Claude CLI가 없어 새 CLI 세션을 못 돌렸다. |
| 모델 | 요청 모델(`thread_settings_applied`)과 관측 모델을 따로 수집·대조 | 관측(응답) 모델만. 요청 모델은 수집하지 않으며 원본에 있는지도 미확인 |
| 작업 단위 | 턴마다 Run(`run_id=turn_id`)과 완료 상태 대조 | 세션 단위만. 턴 Run·완료 상태 없음 |
| 서버 자동 검증 | 증거 파일을 `POST /events/batch`→`GET /runs/{id}`로 대조하는 통합 테스트(T048) | 수집기 단위 테스트와 수동 대조뿐. 실측 증거 재생 통합 테스트 없음 |
| 상시 동작 | 서비스 설치·재시작·장애 복구 확인(로그아웃·재로그인은 미검증) | 포그라운드 40~100초만. 상시 동작 증거 없음 |
| 분류 | `originator`로 데스크톱·CLI 분리·실측 | `entrypoint`·`clientPlatform` 분류 코드와 표본 확인 |

Claude를 Codex 수준으로 올릴 후보: 요청 모델이 원본에 있는지 확인, 턴 단위 Run 도입 여부 결정, 실측 증거 재생 통합 테스트 추가. 어디까지 맞출지는 미결정이다(1번 방식으로의 이행은 이 결정과 별개로 진행했다).

## 수집 방식 결정 및 진행 계획 (2026-12-07)

목적은 하나의 프로그램으로 모든 AI 에이전트를 관제하는 것이다. 이에 따라 머신당 수집기 하나(`local_agent_collector`, 1번)로 가기로 정했다. 지금은 Claude만 1번으로 옮기고 Codex는 전용 수집기를 유지한다(Codex 검증은 코드가 바뀌지 않아 재검증하지 않는다). ~~Codex 합치기는 요청 모델·캐시·턴 Run 로직(현재 `local_agent_collector.py`에 없음)을 옮겨야 하는 별도 작업이다.~~ 정정: 그 로직은 공용 엔진과 스캐너에 있어 옮길 필요가 없다(아래 "전용 수집기와 `local_agent_collector` 동등성 비교" 참조).

1. `local_agent_collector`에 소스별 usage 허용(Claude만, 예: `AGENTCENTER_LOCAL_USAGE_SOURCES=claude`)과 Codex 억제 회귀 테스트 추가
2. WSL에서 Claude 토큰 수집 검증(세션 키가 `claude:` 접두어로 바뀌므로 상태 파일·데모 데이터 정리 선행)
3. Windows에서 `local_agent_collector` 동작 확인(안 되면 프로세스 스캔 호환 수정)
4. 합쳐지면 Claude 전용 수집기를 임시 수단에서 제외

### 1단계 구현 — 소스별 usage 허용 (2026-12-07)

`connector/local_agent_collector.py`에 환경변수 `AGENTCENTER_LOCAL_USAGE_SOURCES`(쉼표 목록, 예: `claude`)와 `LocalAgentCollector(usage_sources=...)`를 추가했다. 기본값은 비어 있어 기존처럼 모든 소스의 토큰·요청·도구 카운터를 None으로 내려 `usage_reported`를 억제한다. 목록에 적은 소스만 카운터를 유지해 이 수집기가 계량한다. 알 수 없는 이름은 경고 후 무시한다.

테스트 3건 추가: 목록 소스만 카운터 유지(claude 유지·codex 억제), 환경변수 파싱, 사이클에서 claude만 `usage_reported` 발생. `test_local_agent_collector.py` 67 passed, Ruff 통과. 실패 3건은 `os.symlink` Windows 권한 부족으로 이전부터 있던 것이다.

정정: 앞서 "세션 키가 `claude:` 접두어로 바뀌어 서버에서 새 세션이 된다"고 설명했으나 틀렸다. 접두어는 내부 상태 키뿐이고 서버로 보내는 `session_id`/`run_id`는 원래 키로 복원되어 전용 수집기와 같다. 실제 중복 위험은 **상태 파일이 별개**라는 점이다 — local-agent 상태에는 Claude 누적 전송값이 없어 처음 켜면 현재 누적 전체를 델타로 다시 보낸다. 전환 전에 전용 수집기가 이미 보낸 누적값을 이어받거나(상태 이식) 해당 데모 데이터를 정리해야 한다.

미수행: WSL 배포 사본 갱신·검증(2단계), Windows 동작 확인(3단계).

### 2단계 — WSL에서 `local_agent_collector`의 Claude 토큰 계량 검증 (2026-12-07)

WSL 배포 사본의 `local_agent_collector.py`를 저장소 최신으로 교체했다(백업 `connector.bak-20261207c`). 상시 서비스를 잠시 멈추고 서비스 상태의 복사본(`~/.agentcenter-lac-test/state.json`)으로 `local_agent_collector`를 약 100초 실행했다(`AGENTCENTER_LOCAL_SOURCES=claude`, `AGENTCENTER_LOCAL_USAGE_SOURCES=claude`). 중복을 막으려고 시작 전에 전용 수집기가 이미 보낸 세션(`8e28b36b…`)의 누적 전송값(입력 21,202·출력 4·캐시 9,444)을 이 상태의 해당 세션에 옮겨 넣었다. 실행 중 WSL Claude Code 2.1.337로 새 세션(`2368e0e5…`)을 만들었다. CLI 보고값은 일반 입력 2·캐시 생성 8,033·캐시 읽기 11,450·출력 4이며 기대 전송값은 입력 19,485·출력 4·캐시 11,450이다.

서버 `claude-code` 사용량이 입력 24,612→44,097(+19,485), 출력 8→12(+4), 캐시 10,093→21,543(+11,450)으로 늘어 기대값과 정확히 일치했다. 이식한 기존 세션(`8e28b36b…`)은 다시 보내지 않았지만, 아래 3단계에서 드러난 대로 상태 이식은 `tokens_*`가 아니라 `resid_in/out/cached`를 옮겨야 효력이 있다. 이 세션은 스캔 창 안에서 변하지 않아 우연히 재전송되지 않았을 가능성이 크므로 "이식으로 중복을 막았다"는 결론은 확정하지 않는다. 확인 후 상시 서비스를 다시 시작했고(active), 서비스 환경과 상태는 바꾸지 않았다.

주의: 이번 검증은 복사본 상태로 돌렸으므로 실제 서비스 상태에는 새 세션 `2368e0e5…`의 전송 기록이 없다. 상시 서비스에서 Claude usage를 켤 때(`collector.env`에 `AGENTCENTER_LOCAL_USAGE_SOURCES=claude` 추가)는 서비스 상태에 이 기록을 이식해야 같은 세션이 한 번 더 계량되지 않는다. 아직 상주 설정은 바꾸지 않았다(설치 영역). 상태에 없는 과거 세션 3건(`c3f874d6…` 등)의 이전 전송분은 확인하지 못했다.

### 3단계 — Windows에서 `local_agent_collector` 동작과 분류 버그 (2026-12-07)

Windows에서 `python -m connector.local_agent_collector`(소스 `claude`, usage 허용 `claude`)가 크래시 없이 돌고 이벤트가 수용됐다(`rejected=0`). 프로세스 스캔의 Linux 가정은 이 실행에서 문제가 되지 않았다(호스트 지표 `keys=2`만 전송). 다만 두 가지 문제가 확인됐다.

- **분류 덮어쓰기(코드 수정):** `_record`가 소스 기본 identity(`claude-code`/`claude-cli`)로 스캐너가 세션별로 분류한 `client_name`·`surface`·`evidence`를 덮어써 Windows 데스크톱 세션이 `claude-code`/`claude-code` 새 에이전트로 올라갔다. 스캐너 분류가 있으면 유지하고 없을 때만 소스 기본값을 쓰도록 고치고 회귀 테스트를 추가했다(`test_local_agent_collector.py` 68 passed, Ruff 통과, 이전부터 있던 symlink 권한 실패 3건 제외). Codex의 데스크톱/CLI 분류 합치기에도 필요한 수정이다.
- **상태 이식 필드(운영 교훈):** 새 상태 파일은 `tokens_*`만 옮겨서는 baseline이 되지 않고 `resid_in/out/cached`가 전송 baseline이다. 처음에는 이를 옮기지 않아 `claude-desktop`의 누적 102,276,800이 다시 계량됐다.

데모 DB 정리(백업 `data/local-demo/agentcenter_demo.db.bak-20261207-pre-clean`): 첫 실행이 만든 오분류 에이전트 2개(`claude-code`/`claude-code`, Windows `local-agent`)와 딸린 세션 2·Run 2·사용량 1행을 삭제했고, 두 번째 실행이 만든 중복 사용량 1행(102,276,800)을 삭제했다. 정리 직후 서버 합계는 정상(claude-desktop 84,912,122)으로 돌아왔다.

재검증: `windows-claude` 상태의 `resid_*`/`tokens_*`를 새 상태에 옮기고 다시 실행했다. 소스 누적 입력 103,439,332에서 이전 전송분 84,783,778을 뺀 델타 18,655,554만 전송돼 서버 `claude-desktop`이 84,912,122→103,567,676(+18,655,554), 출력 407,004→515,682, 캐시 83,893,558→102,410,685로 계산과 일치했다. 에이전트도 `claude-desktop`/`desktop-app`으로 귀속됐다.

한계: 포그라운드 약 40~60초 실행이고 상주 등록은 하지 않았다. Windows 새 Claude CLI 세션은 Windows에 CLI가 없어 시험하지 못했다. 현재 Windows `claude-desktop` 카드는 전용 수집기 시험과 local-agent 시험의 기록이 이어진 상태다.

### 4단계 — Claude 전용 수집기의 위치 정리 (2026-12-07)

- **운영 경로:** Claude는 `local_agent_collector`가 계량한다. 상주 서비스에서 켤 때는 `AGENTCENTER_LOCAL_USAGE_SOURCES=claude`를 환경에 넣고, 서비스 상태의 `claude:<세션 id>` 항목에 전용 수집기 상태의 `resid_in/out/cached`·`tokens_*`·`requests`·`tool_calls`를 옮긴 뒤 시작한다(안 옮기면 현재 누적 전체가 다시 계량된다). 설치·환경 변경은 운영 담당 영역이라 이번에 바꾸지 않았다.
- **동시 실행 금지:** 같은 머신에서 `claude_code_collector`와 `local_agent_collector`(Claude usage 허용)를 함께 돌리면 이중 집계다. 전용 수집기는 상주 서비스로 등록하지 않았고 시험은 모두 포그라운드로 끝냈다.
- **코드 유지:** `connector/claude_code_collector.py`는 삭제하지 않는다. `scan_claude`가 두 경로의 공용 스캐너이고, 단독 실행은 `local_agent_collector`를 쓸 수 없는 환경의 대체 수단이다.
- **시험용 상태 폴더:** `data/local-demo/windows-claude/`(전용 수집기 시험), `data/local-demo/windows-lac/`(local-agent 시험, 이후 상주 이식의 기준 상태), WSL `~/.agentcenter-claude-collector/`·`~/.agentcenter-lac-test/`는 시험 흔적이며 삭제하지 않았다.
- **남은 일:** 상주 서비스 usage 허용 적용과 상태 이식, 장시간·재부팅 동작, Windows 새 Claude CLI 세션, Codex를 `local_agent_collector`로 합치는 별도 작업(요청 모델·캐시·턴 Run 이식과 재검증).


## Antigravity 데스크톱 앱·토큰 조사 (2026-12-07)

조사 범위는 이 Windows PC의 읽기 전용 점검이다(파일 구조·SQLite 스키마·protobuf 필드 번호·로그 키워드). 대화 내용은 읽지 않았다.

**1. 데스크톱 앱의 원본 위치를 찾았다.** Antigravity 데스크톱 앱(`AppData/Local/Programs/Antigravity/Antigravity.exe`, Electron, 실행 중)은 `~/.gemini/antigravity/`에 기록한다. 이 폴더에 `conversations/*.db` 5개(오늘 10:37·14:05 수정 포함), `presence/*.lock`, `conversation_summaries.db`가 있다. CLI는 별도 폴더 `~/.gemini/antigravity-cli/`를 쓰며 마지막 수정이 12월 4일이다.

**2. 형식은 CLI와 같다.** 데스크톱 대화 DB의 테이블(`trajectory_meta`, `steps`, `gen_metadata`, `executor_metadata` 등)이 CLI와 동일하고, 현재 `scan_gemini`를 이 폴더에 그대로 실행하면 세션 3건(제목·작업 상태·모델 `gemini-4-hydrogen`)이 읽힌다(활성 창 안의 것만). 즉 읽는 코드는 새로 만들 필요 없이 **폴더만 추가하면 된다.**

**3. 지금은 수집되지 않고, 수집돼도 CLI로 분류된다.** 수집기 기본 폴더가 `antigravity-cli/conversations`뿐이어서 데스크톱 폴더는 읽지 않으며, Windows에는 Antigravity 수집기 자체가 돌고 있지 않다. 폴더를 지정해 읽더라도 `gemini_collector.py`의 `surface`가 `antigravity-cli`로 고정이라 데스크톱이 CLI로 보인다. 구분 근거는 폴더(`antigravity` vs `antigravity-cli`)이고, 보조로 `conversation_summaries.db`의 `source`가 데스크톱 행은 빈 값, CLI 행은 `CORTEX_TRAJECTORY_SOURCE_CLI`다(다만 데스크톱 폴더 요약 DB에 CLI 출처 행 16개도 섞여 있어 단독 근거로는 쓰지 않는다).

**4. 토큰은 두 환경 모두에서 찾지 못했다.** `gen_metadata`를 protobuf 필드 단위로 디코딩해 전 행의 숫자 필드를 비교했으나 호출마다 변하는 토큰 수 필드가 없다(고정값 1525 등 설정값뿐). `steps.metadata`·`step_payload`·`executor_metadata`·`trajectory_metadata_blob`에서 `token`/`usage` 문자열이 나온 곳은 대화 내용(사용자가 작업한 코드·문서)이었고 구조화된 사용량 필드가 아니다. 앱 로그(`language_server.log`, `main.log`)의 token 줄도 인증 토큰 관련이다. 따라서 현재 로컬 파일만으로는 Antigravity 토큰을 수집할 수 없다 — 기획서의 "토큰·비용 nullable, null≠0"에 따라 null로 둔다. 서버 쪽 호출 기록이나 앱 내부 API가 있는지는 확인하지 못했다(비공개 API 호출은 기획상 허용하지 않는다).

**5. 확인하지 못한 것.** 이 폴더가 데스크톱 앱 전용인지(앱 안에서 CLI를 쓰는 경우 섞이는지), 사용자가 앱에서 만든 새 대화가 이 폴더에 즉시 생기는지(오늘 대화 3건이 기존 기록이라 새 대화 시험은 하지 않았다), 다른 OS의 데스크톱 앱 경로, 필드 번호가 앱 업데이트로 바뀌는지.

**판정:** Antigravity 데스크톱 앱의 세션·상태·모델·제목은 **수집 가능**하다(폴더 추가 + 출처 분류 + 새 대화 실측 필요). 토큰은 **수집 불가(null 유지)**다.

### Antigravity 데스크톱 앱 수집 구현 (2026-12-07)

- **분류:** `connector/gemini_collector.py`의 `scan_gemini`가 대화 폴더의 상위 폴더로 출처를 나눈다. `~/.gemini/antigravity`는 `client_name=antigravity-desktop`·`surface=desktop-app`·`evidence=antigravity-desktop`, 그 밖(CLI `antigravity-cli`·사용자 지정 폴더)은 기존 `antigravity`/`antigravity-cli` 기본값이다. `run_step`도 세션별 분류를 따른다.
- **두 폴더 동시 스캔:** `scan_gemini_all`이 CLI 폴더와 같은 `.gemini` 아래 데스크톱 폴더를 함께 읽는다(없으면 건너뜀, 사용자 지정 폴더면 그 폴더만). 전용 `GeminiCollector`와 `local_agent_collector`의 `gemini` 소스가 이 함수를 쓴다. 상태 파일은 기존과 호환된다.
- **테스트:** 분류, 두 폴더 스캔, 폴더 없음·사용자 지정 경로, `local_agent_collector`에서 데스크톱 identity 유지 4건 추가. 수집기 관련 단위 테스트 173 passed, 2 skipped(이전부터 있던 symlink 권한 실패 3건 제외). 변경 파일 Ruff 통과(`pc_collector.py`의 기존 S607 1건은 이번 변경과 무관).
- **Windows 실측:** `local_agent_collector`를 `gemini` 소스로 약 40초 실행해 서버가 전부 수용했다(`rejected=0`). 데모 서버에 `antigravity-desktop`/`desktop-app` 에이전트가 이 PC 머신으로 생겼고(CLI 에이전트 `antigravity`/`antigravity-cli`는 WSL 머신), Run 3개가 모델 `gemini-4-hydrogen`·`observed`로 저장됐다. 사용량 행은 0건이다(토큰 필드 없음, null 유지).
- **한계:** 이번 3개는 오늘 생긴 기존 대화이고 앱에서 새 대화를 만들어 즉시 반영되는지는 시험하지 않았다. 웹 표 `WorkTable`은 `codex-desktop`만 라벨을 바꾸므로 `antigravity-desktop`은 원문 client 이름으로 보인다(화면 정리는 UI 단계). WSL 배포 사본은 갱신하지 않았다(WSL에는 데스크톱 앱이 없어 영향 없음). 상주 등록은 하지 않았다.

## 전용 수집기와 `local_agent_collector` 동등성 비교 (2026-12-07)

목적: 도구(Codex·Claude·Antigravity)마다 코드를 늘리지 않고 한 수집기(`local_agent_collector`)로 처리할 수 있는지 확인한다. 같은 로컬 데이터를 두 경로(전용 수집기 / `local_agent_collector`)에 넣고 서버로 갈 이벤트를 비교하는 스크립트 `scripts/compare_collector_equivalence.py`를 추가했다(가짜 HTTP, 읽기 전용). 이 PC의 실제 `~/.codex`, `~/.claude`, `~/.gemini`를 대상으로 했고, 활성 창 밖의 과거 세션은 파일 수정 시각 기준 시계로 스캔했다. 호스트 세션 이벤트와 시각 필드는 비교에서 제외했다.

**결과: `run_step`을 제외한 모든 이벤트가 동일했다.**

| 도구 | 전용 | local_agent | 동일 | 한쪽에만 있는 이벤트 |
|---|---|---|---|---|
| Codex | 59 | 43 | 43 | 전용 쪽 `run_step` 16 |
| Claude | 32 | 3 | 3 | 전용 쪽 `run_step` 29 |
| Antigravity | 141 | 8 | 8 | 전용 쪽 `run_step` 133 |

세션 시작, 상태 변경, 사용량(토큰·캐시), 요청/관측 모델, 턴 단위 Run(Codex 21건 중 상태 변경 포함)은 필드까지 같았다. 따라서 앞서 "Codex를 합치려면 요청 모델·캐시·턴 Run 로직을 `local_agent_collector`로 옮겨야 한다"고 한 것은 틀렸다. 그 로직은 공용 엔진과 스캐너에 있다. 남은 차이는 `run_step`(도구 호출 단계 기록)뿐이고, 이는 전용 수집기 세 곳의 `_emit_steps`에만 있는 중복 코드다.

**비교로 발견해 고친 버그 2건**
1. `LocalAgentCollector._record`가 엔진이 넘기는 `run_id`·`doing` 인자를 받지 못해 **턴 스냅샷이 있는 소스(Codex)를 돌리면 `TypeError`로 중단**됐다. 인자를 받도록 고쳤고, 세션 Run은 원래 키를 유지하되 턴 Run은 `turn_id`를 그대로 보낸다. 회귀 테스트 추가.
2. 전용 `GeminiCollector`가 데스크톱 세션의 `client_name`을 `antigravity`로 덮어써 `surface=desktop-app`과 어긋났다. `GeminiAdapter`가 분류된 `client_name`을 유지하도록 고쳤다. 회귀 테스트 추가.

**테스트·린트:** 관련 단위 테스트 238 passed, 3 skipped(이전부터 있던 symlink 권한 실패 3건 제외), 변경 파일 Ruff 통과(`pc_collector.py`의 기존 S607 1건 제외).

**한계:** 서버 반영이 아니라 서버로 보낼 이벤트를 비교했다. Codex를 실제 상주로 합치는 일은 하지 않았다. 사용량은 `local_agent_collector`에서 `usage_sources`로 허용해야 비교와 같게 나온다(기본은 억제). `run_step`은 아직 `local_agent_collector`가 보내지 않는다.

**다음 후보:** `run_step`을 공용 엔진으로 올려 세 전용 수집기의 중복을 없애고 `local_agent_collector`에서도 단계 기록을 보낸다(검증된 Codex 경로의 엔진 변경이라 이번 비교 스크립트로 회귀를 확인한다).

### run_step 공용화 (2026-12-07)

`run_step`(도구 호출 단계 기록) 전송을 공용 엔진(`CollectorEngine`)으로 올렸다. 스냅샷에 `steps` 목록이 있는 소스는 도구와 무관하게 같은 코드로 보낸다.

- **엔진:** `cycle()`이 세션 이벤트 배치(`_cycle_states`) 뒤에 `_emit_steps()`를 실행한다. event_id는 `step:<세션 키>:<step_key>`로 안정적이고, 세션 시작 배치가 확정되기 전(seq==0)에는 미루며, 전송 실패 시 할당한 seq를 되돌린다. identity(`client_name`·`surface`·`evidence`)는 `_record`가 세션 스냅샷 기준으로 채우므로 `local_agent_collector`의 접두어 복원도 그대로 적용된다. `steps` 속성이 있는 스냅샷이 없으면 반환 카운트에 `steps` 키를 넣지 않는다.
- **제거한 중복:** Claude·Codex·Antigravity 전용 수집기의 `_emit_steps`·`cycle` 재정의·`__init__` 상태 필드, 각 파일의 `_step_event_id`, Claude 전용 `_StepPassthroughAdapter`. 세 수집기는 `_scan_sessions`만 구현한다. 순 변경은 약 60줄 감소(공용 엔진 +70줄, 전용 수집기 −130줄 안팎).
- **동작 변화(의도):** (1) Codex·Antigravity 데스크톱 세션의 `run_step`이 이제 세션 분류(`codex-desktop`·`antigravity-desktop`)를 따른다 — 이전에는 수집기 기본값(CLI)으로 보냈다. (2) Claude `run_step` payload가 단계 필드 + 3개 identity에서 Codex·Antigravity와 같은 형태(title·doing·project 등 포함)로 통일됐다.
- **동등성 재검증:** 비교 스크립트 결과가 세 도구 모두 **전용과 `local_agent_collector`가 완전히 같아졌다**(Codex 59/59, Claude 30/30, Antigravity 141/141 동일, 한쪽에만 있는 이벤트 0). `run_step` 때문에 있던 차이가 사라졌다.
- **테스트:** 수집기 관련 단위 테스트 334 passed, 3 skipped. 신규 1건(`local_agent_collector`가 `run_step`을 원래 identity로 보내고 재사이클에서 중복 전송하지 않음). 실패 4건은 모두 수정 전에도 같은 조합에서 실패한 것이다(Windows symlink 권한 3건, 다른 테스트의 환경변수 누출로 인한 `test_phosphor_collector.py::test_payload_shape` 순서 의존 1건 — 단독 실행은 통과).
- **서버 확인:** Windows에서 `local_agent_collector`를 약 35초 실행해 수용됐다(`rejected=0`, 단계 전송 실패 경고 없음). 서버가 새 payload 형태(Codex와 같은 superset)를 거부하지 않았다.
- **한계:** 상주 중인 수집기에는 반영하지 않았다 — Windows Codex 예약 작업은 다음 재시작부터 새 코드를 쓰고, WSL 배포 사본(`~/.local/share/agentcenter-demo/connector`)은 갱신하지 않았다. 서버 화면에서 단계 기록 표시는 확인하지 않았다.

## 전용 수집기 정리 범위 검토 — C안 채택·구현 완료 (2026-12-07)

**상태: C안 채택, 구현·검증 완료(아래 "도구 표 도입" 절 참고).** 아래는 채택 전 검토 내용이다. `run_step` 공용화 뒤 전용 수집기에 남은 중복과 사용처를 코드로 확인하고 선택지를 비교했다(코드 읽기 기준이며 `pc_collector`는 실행해 보지 않았다).

**남은 규모:** 전용 수집기 클래스는 도구마다 약 17줄, `main()`은 36~47줄이다. 도구 하나를 추가할 때 손대는 곳은 (1) 스캐너 (2) 어댑터 클래스(14~45줄) (3) 전용 수집기 클래스와 `main()` (4) `local_agent_collector` 소스 표 한 줄 (5) 표와 전용 클래스가 같은지 맞추는 미러 테스트 (6) `pc_collector` 등록 한 줄이다. 모델 추가는 코드가 필요 없다.

**삭제가 단순하지 않은 이유(사용처)**
- `connector/pc_collector.py`: 설정 채널로 소스를 켜고 끄는 또 하나의 통합 수집기이며 `ClaudeCodeCollector`·`CodexCollector`·`GeminiCollector`·`DevinCollector`를 엔진 스레드로 직접 쓴다. 클래스를 없애면 이 파일을 먼저 고쳐야 한다.
- 실제 상주: Windows Codex 예약 작업(`scripts/register_windows_codex_task.ps1`, `-m connector.codex_collector`), WSL Codex 서비스(`scripts/enable_linux_codex_collector.sh`)가 전용 `main()`을 쓴다.
- 방향: 19번 문서 기준 운영자 원클릭 설치 대상은 Rust v2 수집기이고, Python 수집기는 데모·기준 구현이며 Rust와 동등성은 확보되지 않았다. Python 정리의 가치에는 상한이 있다.

**선택지**

| 안 | 내용 | 장점 | 단점 |
|---|---|---|---|
| A. 유지 | 현 구조 그대로 | 위험 0, 검증된 Codex 경로 보존 | 도구 추가 시 위 6곳을 계속 수정 |
| B. `main()` 통합 | 4개 `main()`을 공통 함수로, 환경변수 이름·Windows 기본 경로만 도구별 | 약 100줄 감소, 진입점 유지 | 클래스와 소스 표의 이중 정의 잔존 |
| C. 소스 표에서 클래스 생성 | 도구 정의(이름·분류·환경변수 폴더·스캐너·허용 `client_name`)를 소스 표 한 곳에 두고 전용 클래스·어댑터를 생성, 기존 이름은 별칭 유지 | 새 도구 = 스캐너 + 표 한 줄, 미러 테스트 불필요, `pc_collector`도 표에서 엔진 생성 | `pc_collector`·어댑터 3개·테스트 수정 필요, 동등성 스크립트로 회귀 확인 |
| D. 전용 진입점 삭제 | `local_agent_collector` 하나만 사용 | 진입점 하나 | 예약 작업·서비스 이전, 상태 이식·usage 허용 설정 필요(설치·운영 영역) — 지금은 부적합 |

**제안:** C안을 진행하고 D안은 설치 담당과 조율한 뒤로 미룬다. B안은 C안 안에서 따라온다. C안 단계: ① 소스 표 항목에 허용 `client_name` 추가, 표에서 어댑터·전용 클래스 생성 ② 기존 클래스 이름은 별칭으로 유지 ③ `pc_collector` 엔진 등록을 표 기준으로 변경 ④ 동등성 비교 스크립트와 단위 테스트로 이벤트 동일성 확인.

## 도구 표 도입 — C안 구현·검증 (2026-12-07)

**방식:** 새 코드를 옆에 먼저 만들고 → 기존 코드와 이벤트가 같은지 검증 → 기존 코드를 지웠다(strangler).

**구현:** `connector/source_registry.py`에 도구 정의 `ToolSpec` 표(`TOOL_SPECS`: claude·codex·gemini·devin)를 두고 여기서 전용 수집기 클래스, 어댑터, `main()`(`run_main`)을 생성한다. 스캐너는 `"모듈:함수"` 문자열로 가리켜 순환 import를 피했다. 기존 클래스 이름(`ClaudeCodeCollector` 등)은 별칭으로 유지하고, 4개 `*_collector.py`·어댑터 3개는 표 참조 몇 줄로 줄었다. `local_agent_collector` 소스 표와 `pc_collector` 엔진 등록도 같은 표에서 만든다. 새 도구 = 스캐너 함수 + 표 한 줄이며, 모델은 로그 문자열을 그대로 쓰므로 모델 추가에는 코드가 필요 없다.

**검증 결과**
- 동등성 비교(`scripts/compare_collector_equivalence.py`, 실제 로컬 데이터): 전용 수집기 대 `local_agent` — Codex 59/59, Claude 26/26, Gemini 141/141 동일. 표에서 생성한 클래스(`--generated`)도 동일했고(Claude 27/27 포함), 전환 뒤 기본 모드도 동일.
- 단위 테스트 `tests/unit/test_source_registry.py` 추가(identity, 허용 `client_name`, 세션·usage·turn·`run_step` emit, `run_main` 자격증명 검사, 소스 표 일치).
- 진입점 4개: 자격증명 없으면 종료 코드 2, Codex는 상주 수집기 락 때문에 3.
- 전체 테스트: 이 시점 기록은 **1472 통과·6 실패**였으나, 이후 Windows Python 3.12.10 환경 재측정에서는 **1467 통과·10 실패·6 스킵**으로 달라졌다. 실패 10건 중 일부는 Windows 환경 차이(cp949, symlink, `HOME`/`USERPROFILE`)지만, 자산·인벤토리 최신순 tie-break, 사용량 비용 숫자 문자열 검증, 스킬 경로 `..` 가드처럼 코드·테스트 결함으로 봐야 하는 항목도 포함된다. 전역 테스트 수치와 실패 목록은 `21_demo_verified_test.md`에서 관리하고, 이 문서에서는 특정 시점의 기록으로만 남긴다.
- ruff: 변경 파일에서는 `pc_collector.py`의 기존 S607만 남았다.

**한계·미반영**
- 상주 수집기(Windows Codex 예약 작업, WSL 서비스)와 WSL 배포 사본은 옛 코드 그대로다. 재시작·재배포는 설치·운영 영역이라 건드리지 않았다.
- D안(전용 진입점 삭제, `local_agent_collector` 하나로 일원화)은 예약 작업 이전과 상태 이식(`resid_*`)이 필요해 보류.
- 백업 `data/connector-backup-pre-registry`는 전환 직전 `connector/` 복사본이며 아직 지우지 않았다.
- 미해결: Antigravity 토큰 수집 불가(null), 새 Antigravity 데스크톱 대화 확인은 2026-12-08 완료, Windows Claude CLI 세션(CLI 미설치).

## 결정·용어·남은 일 정리 (2026-12-07)

**결정: 백업 폴더 유지.** `data/connector-backup-pre-registry`는 C안 전환 직전 `connector/` 전체 복사본이다(실행에는 쓰이지 않음). 이 결정 당시에는 변경이 전부 미커밋이라 git에 전환 전 기준점이 없고 Antigravity 새 데스크톱 대화 확인도 끝나지 않았으므로 지우지 않았다. **삭제 조건:** ① 변경을 커밋한다(커밋은 사용자가 한다) ② Antigravity 새 대화 확인이 끝난다. ②는 2026-12-08 확인으로 충족됐고, 남은 조건은 ①이다. 커밋할 때 이 폴더가 포함되지 않게 주의한다.

**용어: 상주 수집기.** 한 번 실행하고 끝나지 않고 PC가 켜져 있는 동안 계속 돌며 전송하는 수집기를 이 문서에서 이렇게 부른다. 현재는 Windows Codex 수집기(예약 작업)와 WSL의 수집기 서비스들이다. 파이썬 프로세스는 시작할 때 코드를 읽으므로 **파일을 바꿔도 재시작 전에는 반영되지 않는다.** 그래서 새 구조(도구 표)는 데모 확인용 수동 실행에서만 검증됐고, 상주 수집기와 WSL 배포 사본은 옛 코드로 돌고 있다. 반영하려면 재시작(WSL은 재배포 포함)이 필요하며 설치·운영 영역이라 건드리지 않았다. `state.json`의 `resid_*` 기준선을 잘못 옮기면 토큰이 두 번 합산될 수 있다.

**비용 KPI 표시 정책 — 선택지(미결정).** 원인은 위 "사용량 경로" 절에 정리했다(HUD 경로의 `pc_collector` 미실행으로 `usage_token_daily`가 비어 있음).

| 선택지 | 장점 | 단점 |
|---|---|---|
| `pc_collector`를 띄워 HUD 경로를 채움 | 기존 설계 그대로 | 상주 프로세스 추가, 두 경로의 입력 토큰 정의가 달라 합계가 어긋날 수 있음 |
| `usage_records`에서 서버가 비용을 계산해 표시 | 수집기 하나, 숫자 일치 | 서버 코드 변경 필요 |
| 두고 "HUD 수집기 미실행"을 화면에 안내 | 작업 최소 | 비용은 계속 비어 있음 |

기획서 우선순위(수집 기능 → 비용 → UI)에 따라 수집 검증이 끝난 뒤에 정한다. 데모 기준 권고안과 계산 조건은 아래 "4개 기능 적용 계획" 1)에 정리했으며, 최종 선택은 아직이다.

**남은 일 (우선순위 순)**

| 구분 | 항목 | 비고 |
|---|---|---|
| A 수집 검증 | 1. 새 Antigravity 데스크톱 대화 확인 | **완료(2026-12-08)** — Gemini·Claude 모델 2건과 다턴 1건 확인. 아래 "Antigravity 데스크톱 새 대화 실측" 참조 |
| | 2. Claude 토큰 수집 상주화 | usage 허용(`usage_sources`) + `resid_*` 이식. 운영 조율 필요 |
| | 3. Codex를 `local_agent_collector`로 통합 | 표 도입으로 작은 작업. 급하지 않음 |
| | 4. Windows Claude CLI 세션 | CLI 미설치로 보류 |
| B 동기화 | 상주 수집기·WSL 사본을 새 코드로 | 설치·운영 영역 |
| C 이후 | 비용 KPI 표시 정책, UI 라벨(`WorkTable`의 `antigravity-desktop`) | 수집 검증 뒤 |
| D 정리 | 전용 진입점 삭제(D안), 백업 폴더 삭제 | D안은 설치 조율 필요. Antigravity 토큰은 수집 불가(null) |

이 표는 2026-12-07 시점의 남은 일이다. 이후 네 기능(비용·provider/model·승인·중간 표시)의 현재 판정과 다음 순서는 아래 2026-12-08 "4개 기능 적용 계획" 절로 분리했다.

## 로컬 수집기 코드 구조 정리 (2026-12-08)

`connector/`가 로컬 수집기 코드다. 다만 `skill_actions.py`·`skill_inventory.py`·`skill_ops.py`(스킬 관리)는 수집 본류가 아니다.

**파일 역할**

| 구분 | 파일 | 역할 |
|---|---|---|
| 핵심 엔진 | `collector_common.py` | `CollectorEngine`: 스냅샷 비교, 이벤트 생성, 전송, seq·상태 파일 관리. 도구와 무관한 공통 처리 |
| 도구 정의 | `source_registry.py` | `ToolSpec` 표(`TOOL_SPECS`)와 수집기 클래스·어댑터·`main()` 생성 |
| 도구별 스캐너 | `claude_code_collector.py`, `codex_collector.py`, `gemini_collector.py`, `devin_collector.py` | 원본 로그를 `SessionSnapshot`으로 변환 |
| 추가 세션 소스 | `local_session_sources.py` | 전용 수집기가 없는 opencode·goose·crush(SQLite)와 omp(JSONL) 스캐너. `local_agent_collector`가 사용 |
| 통합 실행 | `local_agent_collector.py`, `pc_collector.py` | 세션 단위 다도구 수집 / PC 단위 통합(프로세스 스캔, HUD `token_daily`) |
| 변환 | `adapters/` | 수집 레코드를 서버 이벤트 봉투로 정규화 |
| 기타 | `phosphor/`(HUD 토큰 스캔 `logscanner.py`), `pc_config.py` | HUD·PC 설정 |

**실행 흐름:** 진입(`run_main`: env 로드, 자격증명 확인 → 없으면 종료 2, 상태 파일 락 → 이미 실행 중이면 종료 3) → 표에서 클래스 생성 → 주기 반복(기본 30초, 하트비트 60초): ① 스캔 ② 직전 스냅샷과 서명 비교 → `session_started`·`run_state_changed`·`usage_reported`·`run_step` ③ 어댑터로 정규화(`client_name`은 허용 목록 안에서만 세션별 분류 유지) ④ `/events/batch` 전송, 성공 시 `state.json` 갱신, 실패 시 seq 롤백 후 재시도 → 서버가 (org, machine, `client_name`)으로 에이전트를 식별.

**`local_session_sources.py` (이번에 코드를 읽고 확인)**
- opencode: `opencode.db`의 `session_v2`(없으면 `session`) 표. goose: `sessions/sessions.db`(서브에이전트·보관 세션 제외). crush: `projects.json`이 가리키는 프로젝트별 `crush.db`. 모두 `mode=ro` 읽기 전용 연결.
- omp: `sessions/<프로젝트>/*.jsonl`. 심볼릭 링크를 따라가지 않고 파일 수·바이트 상한을 두고 최근 순으로 읽음.
- 표·컬럼 존재를 먼저 확인하고 없으면 빈 목록을 반환해 도구 버전 변화가 다른 소스에 영향을 주지 않는다. 토큰은 DB 컬럼이 있을 때만 채우고 없으면 `None`.
- 한계: 이 4개 도구의 실제 수집 동작은 이번 세션에서 실행해 확인하지 않았다(코드 읽기 기준).

**설계 판단**
- 스캐너 통합: 원본 형식이 다르므로(JSONL: Claude·Codex·omp, SQLite: Antigravity·opencode·goose·crush) 도구별 스캐너는 필요하다. 읽은 뒤의 처리는 이미 공용 엔진이 맡는다. 형식별 공용 스캐너 + 표 규칙은 같은 형식의 도구를 코드 없이 추가할 수 있으나 필드 의미 차이 때문에 규칙이 복잡해진다. SQLite는 이미 공용 헬퍼를 공유한다.
- 통합 실행 파일이 2개인 이유: `local_agent_collector`는 세션 관측(여러 도구, usage는 허용한 도구만), `pc_collector`는 PC 상태·HUD 비용 경로를 맡는다. 개발 흐름이 달랐던 것으로 보이며 설계 의도를 직접 확인하지는 않았다. 같은 도구를 둘이 동시에 돌리면 이중 보고 위험이 있다(둘 다 같은 표를 쓰게 한 이유). 어느 쪽으로 합칠지는 미결정이며 설치·운영과 이어진다.

## Antigravity 데스크톱 새 대화 실측 — Gemini·Claude 모델 (2026-12-08)

**목적:** 앞선 "남은 일" A-1(새 Antigravity 데스크톱 대화 확인)을 수행하고, Antigravity가 Gemini와 Claude 모델을 모두 쓸 수 있을 때 수집·분류가 어떻게 되는지 확인한다. 사용자가 데스크톱 앱에서 서로 다른 세션 두 개를 만들었다(하나는 Gemini 모델, 하나는 Claude 모델, 각각 도구 호출 없이 `OK`만 출력하도록 요청). 대화 본문은 읽지 않고 제목·상태·모델 필드만 확인했다.

| 단계 | 결과 |
|---|---|
| 원본 파일 | `~/.gemini/antigravity/conversations/`에 새 DB 2개(`148dbd06…`, `2a08b3e6…`)가 14:20~14:21에 즉시 생겼다. 앱에서 만든 새 대화는 이 폴더에 바로 기록된다. |
| 읽기 전용 스캔 | `scan_gemini`가 2건 모두 `client_name=antigravity-desktop`, `surface=desktop-app`, `evidence=antigravity-desktop`으로 분류했다. 상태는 대화 직후라 `working`이었다. |
| 모델 | Gemini 대화 `gemini-4-neon-h`, Claude 대화 `claude-sonnet-5-5-medium`. 둘 다 `gen_metadata` 필드 19(모델 id)에서 읽혔고 코드 수정이 필요하지 않았다. 제목은 각각 "No Tool Call Confirmation", "Do Not Call Tools"였다. |
| 서버 전송 | `local_agent_collector`(소스 `gemini`, 상태 파일 `data/local-demo/windows-lac-gemini/state.json`, Windows 데모 커넥터 인증)를 약 45초 포그라운드로 실행했다. 첫 배치 `sessions=3 emitted=3 accepted=8 rejected=0`, 이후 사이클 `accepted=3 rejected=0`, 호스트 지표 `accepted=1`이다. |
| 서버 DB | 읽기 전용 조회로 Run 2건이 각각 위 모델·`model_evidence=observed`·`idle`로 저장된 것을 확인했다. 에이전트는 `antigravity-desktop`/`desktop-app` 하나(CLI 에이전트 `antigravity`/`antigravity-cli`는 별도)다. |
| 토큰 | `usage=0`. 원본에 토큰 필드가 없으므로 null 유지(기획서 "null≠0")이다. |

**모델이 달라도 데이터 구조는 같다.** 두 대화 DB의 테이블은 7개로 같고, `gen_metadata` 안의 필드 번호도 `[1, 2, 3, 4, 8, 9, 10, 11, 12, 16, 17, 19, 20, 21]`로 동일하다. `steps`도 둘 다 2행이다. 기록은 모델 제공자가 아니라 Antigravity 앱이 자기 형식으로 남기므로 모델에 따라 바뀌는 것은 필드 19·21의 값뿐이다. 그래서 모델별로 에이전트를 나누지 않고 모델은 Run 속성으로 둔다(Codex가 모델을 속성으로 다루는 방식과 같다). Claude 모델을 써도 Antigravity 토큰은 생기지 않는다. 토큰이 남는지는 모델이 아니라 거친 앱(Claude Code 등)이 정한다.

**관찰한 점(원인 미확인):** 모델 id에 등급 접미사(`-medium`, `-h`)가 붙고 어제 표본 `gemini-4-hydrogen`과 형태가 다르다. 모델 카탈로그·가격표와 이름을 맞춰야 하는 단계(비용 계산)에서는 정규화가 필요할 수 있다. 한 대화 안에서 모델을 바꾸면 최근 3행만 보므로 마지막 값만 남는다(턴별 모델은 턴 Run 도입 전까지 미지원).

**한계:** 대화가 각각 1턴(OK 한 줄)이며 도구 호출·여러 턴의 대화는 시험하지 않았다. 필드 번호의 존재 여부만 비교했고 값 전체를 대조하지 않았다. 어느 세션이 어느 모델인지는 제목으로만 구분했다. 관제센터 카드·작업 표에서 모델이 실제로 보이는지와 Claude 모델이 붙은 `antigravity-desktop` 카드의 제공자 표시는 화면을 보지 않았다. 상주 등록은 하지 않았고 이 실행은 수동이다. 상태 `working`→`idle` 전이의 시간 조건도 확인하지 않았다.

**정리:** 백업 폴더 삭제 조건 ②(Antigravity 새 대화 확인)는 충족됐다. 조건 ①(커밋)은 사용자가 수행하며, 폴더 삭제 판단도 사용자에게 맡긴다. 남은 일 표의 A-1은 완료로 본다.

### 화면 표시 확인 (2026-12-08, 같은 날 후속)

로컬 데모 화면(`http://127.0.0.1:8000/app/?demo=0`)을 브라우저로 열어 관제센터 메인·"전체 에이전트"·`#runs`를 읽었다(로그인 안 한 상태이며 콘솔에 401 1건이 있었으나 원인은 확인하지 않았다).

| 화면 | 관측 |
|---|---|
| `#runs` 실행 내역 | 두 Run이 `antigravity-desktop`으로 각각 `claude-sonnet-5-5-medium`(세션 `2a08b3e6…`), `gemini-4-neon-h`(세션 `148dbd06…`)와 함께 표시된다. **Run 단위로는 모델이 정확히 보인다.** |
| 메인 "에이전트 실시간 상태 (9)" | 카드는 5개만 먼저 보이며 `antigravity-desktop` 카드는 여기에 없다. `antigravity` 카드(WSL, CLI)만 보이고 모델은 `Gemini 4 Hydrogen (High)`(12-07 17:03)이다. |
| "전체 에이전트 보기" | `antigravity-desktop` 카드가 있고 **"최근 수집 모델: claude-sonnet-5-5-medium · 14:22:31"** 한 줄만 보인다. Gemini 모델(`gemini-4-neon-h`)은 카드에 나타나지 않는다. |
| 작업 명세 표 | 두 세션이 `antigravity-desktop · Windows demo host`, 단계 `대기`, 상태 `시작`으로 보인다. 표에 모델 열은 없다. |

**원인(코드 확인, 2026-12-08):** 카드는 서버가 내려 준 `last_observed_model` 하나를 그대로 출력한다(`web/src/components/AgentStatus.tsx:81`). 서버는 `store.latest_observed_model_for_agent`(`src/agentcenter/store/observability/agents.py:259`)로 이 값을 만든다. 이 함수는 에이전트의 세션에 속한 Run 중 `model_evidence='observed'`이고 모델이 비어 있지 않은 것을 `last_observed_at DESC, id DESC`로 정렬해 **1건만(`LIMIT 1`)** 돌려준다. 따라서 카드는 설계상 에이전트당 "가장 최근 관측 모델" 하나다. 이번 두 Run은 관측 시각이 10ms 차이(Gemini 14:22:31.567, Claude 14:22:31.577)여서 Claude가 선택됐다. 버그가 아니라 의도된 동작이며, 시각이 정확히 같으면 `id` 내림차순(무작위 16진수 id)이라 어느 쪽이 보일지 정해져 있지 않다(이번에는 해당하지 않음, 실제 발생은 확인하지 않음). 카드에서 여러 모델을 보이려면 이 함수와 응답 필드(`last_observed_model`)를 목록 형태로 확장해야 하므로 서버·웹을 함께 바꾸는 UI 단계 작업이다.

**제공자 라벨:** 카드 제목은 `antigravity-desktop` 원문이고 제공자(Gemini/Claude)를 추정해 붙이지 않는다. Claude 모델이 붙어도 "Gemini"로 잘못 표시되는 문제는 관측되지 않았다.

**후속 후보(미결정):** 에이전트 카드에 최근 모델 여러 개를 보이거나 "모델 N개" 표시, 메인 카드 5개 제한에서 데스크톱 카드가 가려지는 것, 작업 표에 모델 열 추가, `WorkTable`의 `antigravity-desktop` 라벨. 모두 UI 단계 과제로 분류한다. 구체적인 적용 범위는 아래 "4개 기능 적용 계획" 1)의 UI 후보에서 다룬다.

### 도구 호출이 있는 여러 턴 대화 실측 (2026-12-08, 후속)

사용자가 Antigravity 데스크톱에서 작업 중이던 실제 대화(`6fb6f62b…`, 제목 "Connector 코드 검증 및 계획 수정", 프로젝트 `agentcenter`)를 읽었다. 대화 본문·명령 내용은 읽지 않았고 분류·상태·모델·단계 종류와 건수만 확인했다. 14:47 기준 `steps` 118행·`gen_metadata` 31행이던 DB가 14:49에는 단계 91건·모델 호출 35행으로 늘었다(대화가 진행 중).

| 항목 | 관측 |
|---|---|
| 분류 | `antigravity-desktop`/`desktop-app`, 프로젝트 `agentcenter` |
| 도구 단계 | 처음 스캔한 81건 모두 `kind=tool`·`status=completed`·오류 없음. 이름별 `read_file` 33, `run_command` 22, `edit_file` 10, `update_steps` 9, `update_focus` 4, `write_file` 3 |
| 서버 전송 | `local_agent_collector`(소스 `gemini`) 약 45초 실행, `accepted=7`(첫 배치)·`3`(이후), `rejected=0` |
| 서버 이벤트 | 이 세션의 `run_step` **87건**, `session_started` 1, `run_state_changed` 1이 저장됐다. 단계 payload에 `name`, `kind`, `status`, `started_at`, `ended_at`, `duration_ms`, `attempt`, `step_key`(도구 호출 id)가 들어 있다. `result_summary`는 비어 있다. |
| 토큰 | `tokens_in/out`·`requests`·`tool_calls`가 모두 `None` — 이 대화에서도 토큰은 수집되지 않는다. |
| 상태 | 서버 Run `running`(대화 진행 중이라 맞음). 앞서 의문이던 `working`→`idle` 전이의 시간 조건은 이번에도 확인하지 못했다. |

**한 대화 안에서 모델이 바뀐 실제 사례:** `gen_metadata`를 호출 순서대로 읽으니 호출 0~30은 `gemini-4-neon-h`, 호출 31부터는 `claude-sonnet-5-5-medium`이다. 사용자가 대화 도중 모델을 바꾼 것이다. 수집기는 최근 3행에서 모델을 읽으므로 처음 스캔 때는 `gemini-4-neon-h`, 14:49 이후에는 `claude-sonnet-5-5-medium`이고, 서버 Run에는 마지막 값만 저장된다(응답 모델 `claude-sonnet-5-5-medium`, `observed`). 즉 앞의 31회 Gemini 호출은 이 세션의 모델 이력에서 사라진다. 앞서 한계로 적은 "한 대화 안 모델 변경 시 마지막 값만 남음"이 실제로 확인됐다. 모델별 사용 이력이 필요하면 Codex처럼 호출·턴 단위로 모델을 보내야 하며 별도 설계가 필요하다.

**제공자 필드:** 단계 payload의 `provider_family`가 Claude 모델인데도 `google`이다. 이 값은 모델이 아니라 도구 표(`source_registry.py`)의 Antigravity 항목에 고정된 도구 제공사 값이다. `usage.py`가 `provider_family`로 제공사별 집계를 하므로(`usage.py:135`) 토큰이 있다면 Claude 모델 사용이 `google`로 집계될 수 있다. Antigravity는 토큰이 null이라 지금은 집계에 들어가지 않는다. 토큰이 생기거나 비용을 다룰 때는 모델 기준 제공사 판별이 필요하다(미결정). 이 판단의 설계 선택지는 아래 "4개 기능 적용 계획" 2)에 정리했다.

**한계:** 사용자의 실제 작업 대화 하나를 읽었으므로 통제된 시험이 아니다. 도구 호출 `result_summary`·`error`가 채워지는 경우와 `edit_file` 같은 쓰기 도구가 실패한 경우는 보지 못했다. 카드·작업 표에서 이 단계 기록이 어떻게 보이는지는 화면을 다시 열어 확인하지 않았다. 수집기는 수동 실행이다.

## 상주 수집기 현황 조사와 이식 절차안 (2026-12-08)

**범위:** 남은 일 B(상주 수집기·WSL 사본 동기화)와 A-2(Claude 토큰 상주화)를 위한 **읽기 전용 조사**다. 서비스·예약 작업·설정·상태 파일은 바꾸지 않았다. 환경 파일의 값(토큰 등)은 출력하지 않고 키 이름만 확인했다.

### 현재 상주 구성

| 위치 | 대상 | 상태 | 비고 |
|---|---|---|---|
| Windows | 예약 작업 `AgentCenter Windows Codex` (`python -m connector.codex_collector`) | **실행 중**, 시작 14:52:43, 로그온 트리거 | 코드 파일의 마지막 수정(14:48)보다 늦게 시작해 **새 코드(도구 표 포함)로 동작**한다. 프로세스 2개는 venv 런처와 실제 파이썬이다. |
| Windows | `AgentCenter Demo API` | 준비됨, 마지막 실행 13:44 결과 0 | 8000(로컬)·8001(WSL 게이트웨이) uvicorn 정상 |
| Windows | `AgentCenter Demo Collector`(node) | 준비됨(실행 안 함), 마지막 결과 `3221225786`(= 0xC000013A, 강제 종료) | Python Codex 수집기가 대신하는 구형 경로로 보인다. 정리 여부는 미결정. |
| Windows | **Claude·Antigravity 상주 수집기** | **없음** | 지금까지 모두 수동 실행(45~100초) |
| WSL | `agentcenter-demo-collector.service` (`local_agent_collector`) | 실행 중, 13:53 시작 | 환경 파일에 `LOCAL_SOURCES`·`USAGE_SOURCES` 없음 → 모든 소스 수집, **usage 전부 억제** |
| WSL | `agentcenter-demo-codex.service` (`codex_collector`) | 실행 중, 13:53 시작 | 위와 같은 환경 파일(`~/.config/agentcenter/collector.env`) 공유 |

- 두 WSL 서비스는 `Restart=on-failure`, 재시작 0회다. **`Linger=no`** 이므로 사용자 세션이 없으면 사용자 서비스가 멈출 수 있고, WSL 배포판 자동 시작도 구성하지 않았다(기존 미검증 항목과 같음).
- 환경 파일의 키는 `AGENTCENTER_BASE_URL`, `AGENTCENTER_CONNECTOR_TOKEN`, `AGENTCENTER_LOCAL_NOTIFY`, `AGENTCENTER_LOCAL_ACTIVITY` 네 개뿐이다.

### WSL 배포 사본은 옛 코드다
`~/.local/share/agentcenter-demo/connector/`에는 **`source_registry.py`와 `phosphor/` 폴더가 없다**. 공통 파일 17개 중 11개(어댑터 3, 수집기 6, `pc_collector.py` 등)의 내용 해시가 저장소와 다르다(줄바꿈 차이 가능성은 배제하지 않았다. 파일 부재는 확실). 서비스는 시작 시점의 코드를 메모리에 올려 두므로 파일을 바꿔도 재시작 전에는 반영되지 않는다. 이전 백업 폴더 `connector.bak-20261207b/c`가 남아 있다.

### 상태 파일(`resid_*`) 현황
상태 폴더는 WSL이 4개(`.agentcenter-local-collector` = **서비스가 쓰는 것**, 갱신 15:05; `.agentcenter-codex-collector` = Codex 서비스; `.agentcenter-lac-test`·`.agentcenter-claude-collector` = 시험 흔적)이고 Windows는 `data/local-demo/windows-{codex,claude,lac,lac-gemini}/`다.

서비스 상태의 `claude:*` 5건은 usage가 억제돼 `resid_in/out/cached`가 **전부 비어 있다**. Claude usage를 켜면 이 세션들의 현재 누적 전체가 다시 전송되므로 기준선(baseline)을 먼저 채워야 한다. 서버가 이미 가진 값(`usage_records` 합계)과 상태 파일을 대조했다.

| 세션 | 서버 합계 입력/출력/캐시 | 서비스 상태 | 다른 상태 폴더 | 필요한 조치 |
|---|---|---|---|---|
| WSL `2368e0e5` | 19,485 / 4 / 11,450 | 비어 있음 | `lac-test`에 동일 값 | 기준선 이식 |
| WSL `8e28b36b` | 21,202 / 4 / 9,444 | 비어 있음 | 전용 수집기 상태에만(`lac-test`에는 없음) | 기준선 이식 |
| WSL `f8a39cea` | 3,410 / 4 / 649 | 비어 있음 | **어디에도 없음** | 서버 합계로 기준선 생성 |
| WSL `c3f874d6`, `4aaccf2d` | 사용량 행 없음 | 비어 있음 | 없음 | 조치 불필요(서버에 없으므로 처음 계량이 정상) |
| Windows `ce334428` | 135,378,871 / 656,642 / 134,062,748 | — | `windows-lac`에 **동일 값** | 이미 맞음 |
| Windows `47896f9f` | 128,344 / 8 / 91,588 | — | `windows-claude`에만 있음(`windows-lac`에는 없음) | 기준선 이식(재활성 시 재전송 방지) |
| Windows `5308d7a9` | 서버에 없음 | — | 없음 | 조치 불필요. 지금 활성 세션(입력 약 2,877만)이며 처음 계량이 정상 |

**원칙:** 기준선은 상태 폴더끼리 복사하기보다 **서버 `usage_records` 세션별 합계**를 기준으로 채운다. 서버에 실제 반영된 값이 곧 "이미 보낸 값"이기 때문이다.

### 이식 절차안 (미실행, 승인 필요)
1. **사전 백업:** 데모 DB(`data/local-demo/agentcenter_demo.db`)와 WSL 서비스 상태·`connector/`를 복사한다. 작업 전 세션별 사용량 합계를 기록해 둔다(기준값).
2. **WSL 코드 교체:** 서비스를 멈추고 `connector/`를 저장소 최신으로 교체(`source_registry.py`·`phosphor/` 포함)한 뒤 `__pycache__`를 정리한다.
3. **WSL 기준선 이식:** 서비스 상태 `claude:2368e0e5…`, `claude:8e28b36b…`, `claude:f8a39cea…`의 `resid_in/out/cached`·`tokens_*`를 위 서버 합계로 채운다.
4. **복사본으로 시험 실행:** 서비스 상태를 복사해 `AGENTCENTER_LOCAL_SOURCES=claude`, `AGENTCENTER_LOCAL_USAGE_SOURCES=claude`로 약 100초 실행하고 서버 합계가 늘지 않는지 확인한다(이전 2단계와 같은 방식).
5. **서비스 적용:** `collector.env`에 `AGENTCENTER_LOCAL_USAGE_SOURCES=claude`를 추가하고 서비스를 시작한다. 새 코드는 Codex 서비스도 재시작해야 반영되므로 함께 처리하되, Codex는 상태·환경을 바꾸지 않는다.
6. **Windows:** 새 예약 작업(예: `AgentCenter Windows Local Agent`, 로그온 트리거)을 만들어 `local_agent_collector`를 `SOURCES=claude`(필요 시 `gemini` 추가), `USAGE_SOURCES=claude`, 상태 폴더 `windows-lac`로 실행한다. 이 작업에 `codex`를 넣지 않는다(기존 Codex 작업과 중복 방지). 먼저 `windows-lac`에 `47896f9f` 기준선을 추가한다.
7. **검증:** (a) 서버 세션별 합계가 기준값과 같고(중복 0), (b) 새 사용량이 생기면 델타만큼만 늘며, (c) 같은 도구를 전용 수집기와 통합 수집기가 동시에 돌리지 않는지 프로세스를 확인하고, (d) 재시작·로그오프 뒤 동작은 사용자가 직접 확인한다.

### 위험과 결정 필요 사항
- **중복 집계:** 기준선을 잘못 채우면 세션 누적 전체가 다시 합산된다. 단계 1의 백업과 단계 4의 복사본 시험이 안전장치다. 잘못 들어간 사용량 행은 이전처럼 백업에서 정리할 수 있다.
- **동시 실행 금지:** 같은 머신에서 Claude를 전용 수집기와 통합 수집기가 함께 계량하면 이중 집계다. WSL 서비스 쌍(Codex 전용 + 통합)은 통합 쪽 usage가 억제돼 지금은 안전하다.
- **코드가 계속 바뀌고 있다:** `collector_common.py`(14:48)·`local_agent_collector.py`(14:44)가 오늘 수정됐고 코드 검증 문서가 생겼다(`21_demo_verified_test.md`). 배포 전에 그 수정이 끝났는지 확인하고 마지막 상태로 교체해야 한다.
- **자동 시작:** WSL `Linger=no`와 배포판 자동 시작 미구성, Windows 재로그인 자동 시작은 직접 확인이 필요하다.
- **결정 필요:** (1) 구형 `AgentCenter Demo Collector`(node) 작업 정리 여부, (2) Windows 새 예약 작업에 `gemini`(Antigravity)를 포함할지, (3) WSL Codex를 통합 수집기로 합칠지(지금은 전용 서비스 유지), (4) 실행 시점과 코드 동결 시점.

**한계:** 서비스 로그·실제 전송 이력은 열어 보지 않았고, 상태 대조는 값 비교(세션 키·숫자)이며 대화 내용은 읽지 않았다. WSL의 활성 Claude 세션이 현재 없어(10분 창) 새 코드의 전송은 시험하지 않았다. 해시 비교는 줄바꿈 차이를 구분하지 않았다.

### WSL 적용 실행 기록 (2026-12-08 15:0x~15:13)

위 절차안의 1~5단계(WSL)를 사용자 승인 후 실행했다. Windows 새 예약 작업(6단계)은 아직 하지 않았다.

| 단계 | 수행 내용 | 결과 |
|---|---|---|
| 사전 점검 | 수집기 단위 테스트 5개 파일 | **211 passed, 2 skipped** (코드 파일 최종 수정: `collector_common.py` 14:48, `codex_collector.py` 14:50) |
| 백업 | 데모 DB(`data/local-demo/agentcenter_demo.db.bak-20261208-pre-wsl-usage`, 무결성 ok), 세션별 사용량 기준값(`data/local-demo/evidence/usage_baseline_20261208_pre_wsl.json`), WSL의 `connector.bak-20261208`·`.agentcenter-local-collector.bak-20261208`·`.agentcenter-codex-collector.bak-20261208`·`collector.env.bak-20261208`(권한 600) | 완료 |
| 코드 교체 | 두 서비스 정지 → `__pycache__` 정리 → 저장소 `connector/`를 복사(`source_registry.py`, `phosphor/` 포함) → WSL에서 `local_agent_collector`·`source_registry`·`codex_collector`·`pc_collector` import | `import ok` |
| 기준선 이식 | 서비스 상태 `claude:2368e0e5…`, `8e28b36b…`, `f8a39cea…`의 `resid_in/out/cached`·`tokens_*`를 **서버 합계**로 채움: (19,485 / 4 / 11,450), (21,202 / 4 / 9,444), (3,410 / 4 / 649). `requests`·`tool_calls`는 비워 둠(비어 있으면 첫 전송에서 제외되어 중복 위험 없음, 코드 `collector_common.py:1191~1202`로 확인) | 완료 |
| 시험(가짜 전송) | 서비스 상태 복사본 + 가짜 HTTP로 세션별 시계를 맞춰 실행(서버 무변경) | 기준선을 채운 상태: 3건 모두 **usage 0건**. **대조군**(기준선 이식 전 백업 상태): 같은 3건이 서버 합계와 정확히 같은 양으로 전량 재전송됨. 즉 이식이 중복 방지에 효력이 있음을 확인 |
| 서비스 적용 | `collector.env`에 `AGENTCENTER_LOCAL_USAGE_SOURCES=claude` 추가(키 이름만 확인) → 두 서비스 시작 | 둘 다 active, `NRestarts=0`, 로그 `rejected=0` |
| 서버 대조 | 적용 후 `usage_records` 세션별 합계를 기준값과 비교 | 전체 행 321→324. **Claude 세션은 하나도 변하지 않음.** 변한 것은 `codex-desktop` 세션 `01a25410…` 하나(6,427,504→7,594,437 입력 등) — 오늘 사용 중인 Codex 데스크톱의 정상 증가분이며 이 작업과 무관 |

**기준선 원칙 검증:** 서버 `usage_records` 세션별 합계로 채운 값이 중복 방지에 충분했다(상태 폴더끼리 복사하지 않음).

**남은 것·주의**
- **새 코드로의 Claude 전송은 아직 실제로 일어나지 않았다.** 서비스 시작 뒤 WSL에서 활성 Claude 세션이 없어 `usage=0`이다. 다음에 WSL Claude를 쓸 때 증가분만 `usage_reported`로 가고 서버 합계가 델타만큼만 늘어야 한다(미확인).
- **기준선 없는 세션 `4aaccf2d`:** 서버에 사용량이 없고 원본 누적은 입력 3,231·출력 4·캐시 649다. 이 세션이 다시 활성이 되면 이 값이 **처음으로 한 번 전송**된다(서버에 없던 값이라 정상이지만 합계가 3,231 늘어난다). `c3f874d6`은 원본 usage가 0으로 읽혀 전송이 없었다.
- **코드 동결:** 배포한 코드는 14:50 기준이다. 이후 `connector/`가 바뀌면 WSL 사본과 달라지므로 같은 방식(서비스 정지 → 복사 → 시작)으로 다시 맞춰야 한다. 상태 형식이 바뀌면 복사본 시험부터 다시 한다.
- 시험 스크립트: `data/test-runs/wsl_trial.py`, `wsl_trial2.py`, `wsl_trial2_control.py`(저장소 밖 비추적 영역, 삭제해도 무방).
- **되돌리기:** 서비스 정지 → `connector.bak-20261208`을 `connector`로 되돌림 → `.agentcenter-local-collector.bak-20261208`을 `.agentcenter-local-collector`로 되돌림 → `collector.env.bak-20261208`로 환경 복원 → 시작. 서버에 잘못 들어간 사용량 행이 생기면 DB 백업과 기준값 파일로 대조해 정리한다.
- 자동 시작: WSL `Linger=no`와 배포판 자동 시작, 재부팅 뒤 동작은 확인하지 않았다.

## 4개 기능 적용 계획 — UI·provider/model·승인·중간 표시 (2026-12-08)

이 절은 앞선 구현·실측 기록을 바탕으로, 다음 단계에서 논의할 네 기능을 **현재 코드 기준**으로 판정한 것이다. 상태 라벨은 다음 의미로 쓴다.

| 라벨 | 의미 |
|---|---|
| `현재 가능` | 코드·API·화면이 이미 동작하며 데모에서 보여 줄 수 있다. |
| `부분 가능` | 일부 경로만 동작하거나, 수집은 되지만 집계·표시가 안 된다. |
| `미구현` | API·커넥터·화면 경로가 없다. |
| `정책 결정 필요` | 구현 전에 수집 범위·비용 기준·보존 정책을 정해야 한다. |

| # | 기능 | 판정 | 한 줄 요약 |
|---|---|---|---|
| 1 | UI 개선·비용 계산 | `부분 가능` + `정책 결정 필요` | UI 라벨·모델 열은 가능. 비용은 `usage_records`에 값이 없고 HUD 경로도 비어 있다. |
| 2 | provider·model 일괄 처리 | `부분 가능` | 한 수집기가 provider+model을 함께 보낼 수는 있으나, 모델별 제공자 귀속·집계는 안 된다. |
| 3 | 승인·대기 인터랙션 | `미구현` | 변경 작업 승인만 동작. 에이전트 실행 승인/답변은 표시 전용이다. |
| 4 | 작업 중간 내용·답변 표시 | `부분 가능` | `run_step` 단계는 보인다. 어시스턴트 답변 전문은 수집·표시하지 않는다. |

### 1) UI 개선·비용 계산 — `부분 가능`, 비용은 `정책 결정 필요`

**현재 경로가 둘로 갈라져 있다.**

1. `usage_records` → `GET /api/v1/usage/summary` → `UsagePage`
   - 수집기가 보낸 토큰을 집계한다.
   - 비용은 수집기가 넣은 `estimated_cost`를 합산한다. 서버가 모델 가격표로 다시 계산하지 않는다.
2. HUD 경로: `pc_collector` → `usage_token_daily` → `usage_price_table` → `/usage/hud/*`
   - LiteLLM 가격표로 비용을 계산하는 경로다.
   - 현재 `pc_collector`가 상주하지 않아 `usage_token_daily`가 비어 있고, 화면의 비용 패널도 빈 상태다.

**2026-12-08T05:52Z 조회 기준:** `usage_records` 311행 중 `estimated_cost`가 채워진 행은 0행, `usage_token_daily` 0행, `usage_price_table` 1행(LiteLLM)이었다. `usage_records` 311행은 모두 `runs`와 조인되어 모델이 있었고, `claude-sonnet-5-5`·`gpt-6.1-sol`·`gpt-6.2-sol`·`claude-opus-5-5`는 가격표 조회가 됐지만 `claude-sonnet-5-5-medium`·`gemini-4-neon-h`·`codex-auto-review`는 `None`이었다.

**권고:** 데모에서는 **서버가 `usage_records` + `runs.response_model` + `usage_price_table`로 비용을 계산**하는 안(기존 선택지 2)이 가장 단순하다. 상주 프로세스를 늘리지 않고, `usage_records` 한 경로로 숫자를 맞출 수 있다. 조건은 다음과 같다.

- `usage_records` 행의 Run 모델을 조인해 가격표를 조회한다. 모델이 없거나 가격표에 없으면 `0`이 아니라 `null`(미상)로 둔다.
- `input_tokens`에 캐시가 포함되어 있으므로 비용 계산 시 `cache_read`와 중복 계산하지 않는다. 현재 `usage_hud.pricing.PriceTable.cost()`는 `input * input_price + cache_read * cache_read_price` 구조라, `usage_records.input_tokens`가 캐시 포함 총량이면 그대로 쓰면 안 된다.
- 모델 ID 접미사(`-medium`, `-h`, `-sol`, `codex-auto-review`)를 정규화하거나 별도 가격 매핑을 둔다. 지금은 일부 모델이 `None`이 된다.

비용을 계산하지 않을 경우에는 **기존 선택지 3**(“HUD 수집기 미실행” 안내)을 유지하고, 비용 KPI에 숫자를 넣지 않는다. 두 경로를 동시에 켜면 입력 토큰 정의가 달라 합계가 어긋날 수 있으므로, 데모에서는 한 경로만 쓴다.

**UI 개선 후보(비용과 분리):**
- `WorkTable`에 모델 열 추가. 현재 단계·상태만 보인다.
- `antigravity-desktop` 원문 대신 `Antigravity · 데스크톱`처럼 표시.
- 에이전트 카드의 `last_observed_model` 1개 제한을 “최근 모델 N개” 또는 “모델 N개”로 확장.
- 메인 카드 5개 제한에서 데스크톱 카드가 가려지는 문제.
- **도넛 범례 버그:** `UsagePage.tsx` L225는 `totals.input_tokens`(캐시 포함)를 표시하지만, `model.ts`의 도넛 세그먼트는 `input - cached`인 신규 입력을 쓴다. 범례를 신규 입력 기준으로 고치거나, 세그먼트를 총 입력 기준으로 바꿔야 한다. `18` L261의 “input/output/cached 비중” 문구도 함께 정리 대상이다.

### 2) provider·model 일괄 처리 — `부분 가능`

**“한 수집기에서 provider와 model을 한 번에 처리할 수 있나?”**를 두 계층으로 나눠 답해야 한다.

- **수집 계층: 가능하다.** `local_agent_collector`는 8개 소스를 한 프로세스에서 스캔하고, 세션별 `client_name`·`surface`·`provider_family`와 Run 모델을 함께 이벤트로 보낸다. 여러 도구의 provider+model을 한 배치에서 처리하는 구조는 이미 있다.
- **집계 계층: 아직 불가능하다.** `source_registry.ToolSpec`의 `provider_family`는 도구 단위 고정값(Claude=anthropic, Codex=openai, Antigravity=google, Devin=cognition)이다. `local_agent_collector._record()` L1774는 `rec["provider_family"] = provider_family`로 스캐너 분류를 덮어쓴다. 그래서 Antigravity에서 Claude 모델을 써도 `google`이 된다.
- `usage_records`에는 `provider`·`model` 컬럼이 없다. `usage/summary`의 `by_provider`는 `client_name`을 `provider_key`로 묶고 `provider_family`를 라벨로 쓰며, `by_model`은 `runs.response_model`/`requested_model`에서 모델을 가져온다. 따라서 “Antigravity를 통해 쓴 Claude 모델은 Anthropic” 같은 모델 기준 제공자 집계가 안 된다.
- 모델 ID도 정규화되어 있지 않다. `claude-sonnet-5-5-medium`, `gemini-4-neon-h`, `codex-auto-review`는 현재 가격표에서 `None`이다.

**필요한 설계(택일 또는 조합):**
1. 모델→제공자 카탈로그(예: `claude-*`→anthropic, `gemini-*`→google)로 집계 시 제공자를 판별.
2. 스캐너가 세션별 `provider_family`를 넘길 수 있게 하고, `_record()`가 도구 고정값보다 우선 적용.
3. `usage_records`에 `provider`·`model`을 저장하거나, 집계 시 Run을 조인해 `by_provider_model`을 제공.
4. 모델 ID 정규화 표를 두고 가격표 조회 전에 적용.

이 절의 결론은 **“provider+model 일괄 처리 완료”가 아니라 “수집은 가능, 제공자 귀속·비용 집계는 미구현”**이다. Antigravity는 토큰이 null이라 지금은 비용에 영향이 없지만, 토큰이 생기면 `google` 오집계가 드러난다. 이 내용은 위 “제공자 필드”(L657)와 “한 대화 안에서 모델이 바뀐 실제 사례”(L655)를 근거로 한다.

### 3) 승인·대기 인터랙션 — `미구현`

| 구분 | 대상 | 현재 상태 | API·UI |
|---|---|---|---|
| 변경 작업 승인 | `operations` | **동작** | `GET /api/v1/operations?status=awaiting_approval`, `POST /api/v1/approvals/{id}/decisions`, `ApprovalsPage` |
| 에이전트 실행 승인·대기 | `runs`의 `waiting_input`·`waiting_approval` | **표시 전용** | `GET /api/v1/runs?status=...` 조회만. 결정·응답 API 없음 |

- `waiting_input`은 Claude `AskUserQuestion`/`ExitPlanMode`, Codex/Devin decision tool에서 실제로 emit된다.
- `waiting_approval`은 스키마·어댑터가 받아 주지만, 에이전트에 승인·거절·답변을 돌려보내는 경로가 없다.
- `ApprovalsPage.tsx`와 `i18n/ko.ts`의 `approvals.obsNote`가 “로컬 결정 경로가 없으므로 승인·거절을 제공하지 않는다”고 명시한다.
- `connector/commands.py`는 변경 작업의 apply/rollback 명령 프로토콜이지, 에이전트 입력 채널이 아니다.

**데모 문안:** “변경 작업 승인은 동작한다. 에이전트 실행의 `waiting_input`/`waiting_approval`은 관측·표시 전용이며, 관제센터에서 승인·거절·답변을 보낼 수 없다. 실제 결정은 해당 CLI/앱에서 수행한다.”

**구현하려면:** 새 API(예: `POST /api/v1/runs/{id}/input`), 커넥터의 응답 전달 채널, idempotency, lease/fencing, audit, timeout, 비밀 마스킹, UI 응답 폼이 필요하다. 문서만 고쳐서 되는 기능이 아니므로 데모 범위에서는 “표시 전용”으로 두는 것이 안전하다. `18` L203~213은 `runs?status=waiting_approval`를 승인 센터에 나열하므로, 결정 API가 변경 작업 승인에 한정된다는 문장을 보강하는 것이 좋다(별도 문서 패치).

### 4) 작업 중간 내용·답변 표시 — `부분 가능`

**보이는 것:**
- `run_step` 이벤트: `step_key`, `name`, `status`(doing/completed/failed 등), `kind`, `started_at`, `ended_at`, `duration_ms`, `attempt`, `error`, `result_summary`, `doing`.
- `StepTrace.tsx`가 실행 상세에서 단계명·상태·소요 시간·오류·상세·원본 payload를 표시한다.
- Antigravity 실제 대화에서 `run_step` 87건이 저장된 사례가 있다(L651).
- Claude는 assistant 텍스트 일부를 `doing`에 80자로, Codex는 `last_agent_message`를 `doing`에 넣는다.

**안 보이는 것:**
- 어시스턴트 답변 전문, 대화 transcript, prompt 본문.
- `05` L187이 “원문 대화와 prompt 본문은 기본 수집 대상이 아니다”라고 못박고 있다.
- Antigravity `result_summary`는 비어 있는 경우가 많고, `WorkTable`에는 답변 텍스트·모델 열이 없다.

**데모 문안:** “진행 중 작업은 `run_step`과 `StepTrace`로 단계 수준까지 보인다. 답변은 전체 문장이 아니라 `doing`/`result_summary` 요약 일부만 보이며, 원문 대화·prompt 전문은 수집하지 않는다.”

**답변 전문을 보여 주려면:** `assistant_message` 같은 새 이벤트 계약, 크기 상한·마스킹·보존 정책, transcript UI가 필요하다. 이는 `05`의 수집 범위 정책을 바꾸는 일이므로 `정책 결정 필요`로 분리한다.

### 5) 결정이 필요한 항목과 다음 순서

| 순서 | 결정·작업 | 선행 조건 | 문서 반영 |
|---|---|---|---|
| 1 | 비용 KPI를 서버 계산으로 할지, HUD 경로를 띄울지, 비용을 비울지 | 데모에서 보여 줄 숫자 범위 | 이 절 1) |
| 2 | 모델 기준 제공자 판별을 할지, 도구 기준을 유지할지 | 비용·모델별 집계 요구 | 이 절 2) |
| 3 | 에이전트 승인·답변 채널을 데모 범위에 넣을지 | API·커넥터·보안 설계 | 이 절 3) |
| 4 | 답변 전문·transcript를 수집할지 | 개인정보·보존 정책 | 이 절 4) |
| 5 | UI 라벨·모델 열·카드 다중 모델 표시 | 수집 검증 완료 | 이 절 1) UI 후보 |

**숫자 표기 원칙:** 이 문서의 DB·API 수치는 조회 시점 값이다. 상주 수집기가 계속 전송하므로 재조회하면 달라진다(예: 2026-12-08T05:52Z에 `usage_records` 311행, `runs` 188건, `events` 3,139건). 고정 총계를 “현재 값”으로 반복하지 말고, 필요한 경우 조회 시각을 붙인다. 전역 테스트 수치·실패 목록은 `21_demo_verified_test.md`에서 관리한다.

**별도 문서 패치 대상(2026-12-08 기준 미수정):** `18` L261 도넛 문구, `18` L203~213 승인 범위, `01` L305 usage opt-in, `01` L307~308·`19` L63~65 `run_step`/`host_metric`, `19` L83·L238 8개 소스.

## Codex CLI·데스크톱 실행 상태 분리 — Windows 1차 구현·배포 (2026-12-08)

**문제와 변경:** 수집기 신호 하나가 같은 PC의 모든 도구를 온라인으로 보이게 했다. PC 연결(`connection_state`)을 보존하고 도구 실행(`runtime_state`: running/stopped/unknown)을 분리했다. 실행 근거가 없으면 앱이 켜졌다고 추정하지 않는다. 이번 지원 범위는 Windows Codex이며 Claude·Antigravity·WSL은 실행 여부 확인 불가다.

**단계별 수행:** ① Windows 프로세스 실측·판별 함수 ② 하트비트에 도구별 실행 관측 추가·DB 보존·조회 ③ 카드/구성도/실행 확인 개수 표시 분리 ④ 데모 DB 백업·API 8000/8001 및 Windows Codex 예약 작업 재시작·실제 응답 대조. 프로세스 이름만 보는 대안은 실제 오탐을 확인해 제외했다. 실행 인자에 포함될 수 있는 대화 내용은 읽지 않고 실행 경로·부모 관계만 사용했다.

**핵심 용어와 동작:** 하트비트는 수집기의 연결 확인 신호다. 프로세스는 현재 실행 중인 프로그램이고, 부모 프로세스는 그 프로그램을 실행한 프로그램이다. 수집기가 실행 파일 경로·부모 관계를 읽어 Codex CLI와 데스크톱을 구분한다. 하트비트에 결과 두 개만 담고 원본 경로·PID·인자는 보내지 않는다. 서버는 인증된 커넥터에 별도 JSON·서버 수신 시각으로 보존한다. 최근 90초 내 관측이며 수집기가 online일 때만 실행/미실행을 표시한다. 오래된 관측·조사 실패·미지원 환경은 unknown이며 구형 수집기의 빈 하트비트로 관측 시각을 연장하지 않는다. 작업 실행/완료 상태는 이 값으로 변경하지 않는다.

**실측 근거:** Codex 데스크톱 본체는 WindowsApps/OpenAI.Codex_…/app/ChatGPT.exe였다. app/resources/codex.exe는 데스크톱 내부 보조 프로그램이고 VS Code 확장의 codex.exe도 별도로 존재했다. 이들을 독립 CLI로 세지 않는다. 셸(터미널 명령 실행 프로그램) 아래의 독립 codex 실행 파일은 CLI로 판별하며 부모 관계나 경로를 확인할 수 없으면 unknown이다. 실제 14:53~14:54 API에서 Windows codex=stopped, codex-desktop=running, 두 행의 connection_state=online을 확인했다. Claude·Antigravity·WSL은 runtime_state=unknown, runtime_observed_at=null이었다.

**주요 파일과 역할:**
- `connector/codex_collector.py`: Windows 기본 API로 실행 프로그램 조사·순환 부모 관계 방어·도구별 분류.
- `connector/collector_common.py`: 기존 하트비트에 runtime_observations 추가. 이 파일에는 다른 기존 수정도 있었으므로 전체 diff가 이번 변경만을 뜻하지 않는다.
- `src/agentcenter/api/routers/observability_ingest.py`: 허용 도구·상태 검증 및 인증된 커넥터에 저장.
- `src/agentcenter/store/connector_status.py`, `schema_sqlite.py`, `schema_pg.py`, `migrations.py`, `db.py`: 실행 관측을 기존 수집기 자기보고와 분리해 보존. 마이그레이션 9로 기존 DB 컬럼 보강.
- `src/agentcenter/api/routers/observability/_common.py`: 도구별 실행 상태·관측 시각 응답, 관측 만료 처리. 미관측 도구에 타 도구 관측 시각을 복사하지 않는다.
- `web/src/api/metrics.ts`, `components/AgentStatus.tsx`, `components/SwarmGraph.tsx`, `App.tsx`, `i18n/ko.ts`, `i18n/en.ts`: 실행 여부와 수집기 연결을 분리하고 실제 실행 확인된 도구만 실행 확인 개수·녹색 구성도에 반영.
- `tests/unit/test_codex_collector.py`, `tests/integration/test_observability.py`, `web/src/components/AgentStatus.test.ts`: CLI 단독/데스크톱 단독/동시/IDE 보조/접근 실패/미지원/관측 만료/구형 하트비트/잘못된 값 검사.

**검증:** Codex·소스 표 단위 검사와 관측 통합 검사 89 passed, 3 skipped. 마지막 관측 시각 보정 후 통합 검사 22 passed, 1 skipped 재통과. 웹 관련 2개 파일 11 passed. TypeScript 검사·Vite 빌드, 변경 서버/스캐너/테스트 Ruff check와 git diff --check 통과. API 두 주소 health=ok. /app가 index-B1F8YOkl.js 번들을 제공함을 HTTP로 확인했다. 브라우저에서 실제 카드 배치·문구 렌더링은 이번에 직접 확인하지 않았다.

**운영 반영:** `data/local-demo/agentcenter_demo.db.bak-runtime-20261208`에 SQLite 백업 후 API 2개를 재시작했다. Windows Codex 예약 작업은 첫 재실행 때 기존 프로세스 종료 중 락이 남아 한 번 실패했고, 종료 확인 후 다시 실행해 Running 및 실제 관측 전송을 확인했다. WSL 배포 사본은 바꾸지 않았다. 실행 관측은 현재 하트비트와 함께 약 60초마다, 화면 조회는 실시간 모드에서 15초마다이므로 정상 통신 시 변경 반영은 최대 약 75초+처리 시간이다.

**한계와 다음 작업:** Windows Codex의 현재 실행 표본과 자동 모형 검사까지 검증했다. 실제 CLI 시작/종료, 데스크톱 종료/재실행, 로그아웃/로그인 시험은 미검증이다. Linux/macOS 관측은 아직 unknown이며 다른 설치 경로·래퍼는 추가 검증 필요다. 재시작 후 기존 run_step 이벤트의 event_id reused with different payload 충돌 경고를 관측했다. 이번 런타임 하트비트는 성공했으나 단계 이벤트 충돌 원인과 영향은 미확정이며 별도 조사해야 한다. 기존 작업 트리에 있던 수집기 리팩터링 등 변경은 보존했고 커밋은 하지 않았다. 실행 여부 외의 작업 상태를 더 자세히 표시하는 것은 후속 범위다.
