# Contract: Self-Enroll (자동 머신 등록)

## POST /api/v1/connector-enrollments (변경)

기존 요청 `{machine_id}` → `machine_id` **optional**로 완화.

- `machine_id` 제공: 기존과 동일 — 조직 스코프 머신 확인 후 바인딩 토큰 발급
- `machine_id` 생략/null: **미바인딩 토큰** 발급 (개인PC 셀프 설치용)
- 응답 `201`: `{enrollment_id, machine_id|null, token, expires_at}` — machine_id는 null 가능

## POST /api/v1/connectors/enroll (변경)

기존 `{token}` → `{token, machine?: {name, os}}` 확장.

- 바인딩 토큰(machine_id 있음): `machine` 필드 무시, 기존 흐름
- 미바인딩 토큰(machine_id NULL): `machine.name`(1~128자)·`machine.os`(≤64자) 필수 → 서버가 org_id(토큰 소속)로 머신 행 자동 생성 → connector 발급
- `machine.fingerprint`(선택, ≤128자)가 있고 같은 조직에 같은 fingerprint의 머신이 있으면 기존 머신 행을 삭제하고 새 행으로 교체한다 — 커넥터·등록 토큰·머신 스코프 상태는 machine 삭제 cascade를 따른다. machines.fingerprint가 비어 있는 레거시 행도 credential-bound 상태 보고의 내부 `reported_fingerprint`가 일치하면 같은 장치로 본다. fingerprint가 없는 hostname만으로는 교체하지 않는다.
- `machine` 누락 시 422 `validation_failed` (field=machine.name)
- 머신 이름 충돌 정책: `machines.name` unique 제약 확인 후 — 있으면 `<name>-<random6>` 접미, 없으면 중복 허용(표시명일 뿐 식별자는 id)
- 응답 `201`: 기존과 동일 `{connector_id, machine_id, organization_id, credential, recovery_epoch}` — machine_id는 신규 생성된 머신

## 보안 불변식

- enroll 인증은 토큰 자체(기존) — machine.name/os는 표시용 메타데이터, 권한·스코프 근거로 사용 금지
- 토큰은 여전히 10분·일회용·SHA-256 해시 저장·원문 1회만 응답
- 자동 생성 머신도 `organization_id`는 토큰의 org — 클라이언트 주장 org 불신
