# 로컬 개발 — DB 적용·시드 (spec 001 T051)

## 스키마 적용

`Store(path)` 생성자가 시작 시 스키마를 자동 적용한다 — 별도 마이그레이션
명령이 없다.

- SQLite: `db_path`가 파일 경로면 `store/schema_sqlite.py`의 `SCHEMA`를
  `executescript`로 실행한다(`CREATE TABLE IF NOT EXISTS` — 재실행 안전).
- PostgreSQL: `db_path`가 `postgres://`/`postgresql://` DSN이면
  `store/schema_pg.py`의 `SCHEMA_PG`를 문장 단위로 실행한다. 다중 인스턴스
  동시 기동은 `pg_advisory_lock`으로 DDL을 직렬화한다.
- 이후 도메인 스키마 변경은 `store/migrations.py`의
  `MigrationStoreMixin`에 `_run_migration` 스텝으로 등록하고
  `Store._apply_schema_migrations`에서 호출한다(현재 foundation은 스텝 없음).

## 개발용 시드

아래는 REPL/스크립트 예시 — `Store`를 직접 열어 foundation 행을 만든다.
조직·멤버십·프로젝트·머신은 모두 `organization_id`로 테넌트가 나뉜다.

```python
from agentcenter.store.db import Store

store = Store("data/dev.db")  # 또는 postgres:// DSN

org = store.create_organization("Dev Org")
user = store.upsert_oidc_user(
    "https://accounts.google.com", "dev-subject-1",
    display_name="Dev", email="dev@example.com",
)
store.ensure_membership(org["id"], user["id"], role="operator")

project = store.create_project(org["id"], "Demo Project")
machine = store.create_machine(org["id"], "dev-mac", os="macOS")

# 웹 세션(수동 발급 — OIDC 로그인 없이 API 테스트할 때)
import secrets
from agentcenter.security import hash_token

token = "sess_" + secrets.token_urlsafe(32)
store.create_session(user["id"], hash_token(token), org_id=org["id"])
print("session cookie:", token)
store.close()
```

커넥터 등록은 API 경로를 쓴다 — `POST /api/v1/connector-enrollments`
(Idempotency-Key 필요, operator+)로 토큰을 받아 `POST /api/v1/connectors/enroll`에
소비시킨다. 토큰·credential 원문은 발급 응답에 1회만 나타난다.

## 환경 변수

`.env.example` 참고. 최소 구성:

- `AGENTCENTER_DB_PATH` — SQLite 파일 또는 PG DSN
- `AGENTCENTER_API_KEY` — 머신/관리 API 키(미설정 시 loopback+OIDC 세션만)
- `AGENTCENTER_OIDC_ISSUER`/`AGENTCENTER_OIDC_CLIENT_ID`/`AGENTCENTER_OIDC_CLIENT_SECRET`
- `AGENTCENTER_ENCRYPTION_KEY` — 저장 데이터 암호화(Fernet)
