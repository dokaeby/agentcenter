# Quickstart: 로컬 PC 수집기 에이전트 검증 시나리오

## 전제

- 서버: develop 브랜치 로컬 기동 (`uv run uvicorn agentcenter.api.app:app`) 또는 테스트 픽스처
- 개인PC(또는 같은 맥의 격리 HOME): python3.12+, git
- 조직 operator 계정 1개, 테스트용 미바인딩 enrollment 토큰 1개

## 시나리오 1 — 원클릭 등록 (US1)

```bash
# 1) 관리자가 미바인딩 토큰 발급 (machine_id 생략)
curl -X POST $BASE/api/v1/connector-enrollments -H "Authorization: Bearer $SESSION" \
  -H "Content-Type: application/json" -d '{}'
# → {"enrollment_id":"...","machine_id":null,"token":"<tok>","expires_at":"..."}

# 2) 개인PC에서 설치 스크립트 1회 실행
AGENTCENTER_SERVER_URL=$BASE scripts/install-collector.sh --token <tok>

# 3) 검증
curl $BASE/api/v1/machines -H "Authorization: Bearer $SESSION"
# → 신규 머신 행(name=호스트명) + connector 연결 확인
curl $BASE/api/v1/connectors/self/config -H "Authorization: Bearer <발급된 credential>"
# → {"version":1,"config":{...전부 enabled...}}
```

**기대**: 별도 credential/env 수동 작성 없이 머신 목록에 PC 표시, 수집기 데몬 기동(launchd/systemd), 첫 heartbeat 후 connection_state online.

## 시나리오 2 — config hot-reload (US2)

```bash
# 1) 운영자가 소스 비활성화
curl -X PUT $BASE/api/v1/collector-config -H "Authorization: Bearer $SESSION" \
  -H "Idempotency-Key: $(uuidgen)" -H "Content-Type: application/json" \
  -d '{"config":{"sources":{"claude":false}}}'

# 2) 수집기 config 주기(기본 5분, 테스트는 AGENTCENTER_PC_CONFIG_SECONDS=10) 후
#    claude 엔진 스레드 정지 → claude-* 이벤트 발행 중단 확인
ps aux | grep pc_collector  # 프로세스는 생존, 해당 소스만 중지

# 3) 서버 중지 시뮬레이션: BASE_URL을 잘못된 값으로 → 수집기는 마지막 config로 계속 동작,
#    state/pc-config.json에 마지막 정상본 영속 확인
```

## 시나리오 3 — 머신 상태 표시 (US3)

```bash
# 수집기가 status POST 1회 발생 후(60초 주기)
curl $BASE/api/v1/machines/<machine_id> -H "Authorization: Bearer $SESSION"
# → collector_status{agent_version, sources.{...}, skill_actions, staleness:"fresh"}
# 웹 머신 상세 페이지에 수집기 상태 패널 표시
```

## 시나리오 4 — 점진 통합·공존 (US4)

```bash
# 같은 PC에서 전용 claude_code_collector와 pc_collector(claude 소스) 공존 실행
# → 동일 session_key 이벤트가 양쪽에서 발생해도 event_id 동일(claude- prefix) →
#   서버 results에 duplicate 집계, 관제 데이터 오염 없음 확인
# → 이후 전용 수집기 launchd 해제, pc_collector 단독 운영
```

## 회귀 확인

- `uv run pytest tests/unit -k "enroll or collector or machine"` 전부 통과
- 기존 바인딩 enrollment → enroll 흐름 무회귀 (machine 필드 없는 요청도 201)
- `python connector/claude_code_collector.py --help` 등 전용 수집기 기동 무회귀
  (CollectorEngine.run()의 스레드 가드는 메인 스레드에서 기존 동작 동일)
