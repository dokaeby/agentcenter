# agentcenter

AI 에이전트 자산(스킬·플러그인·MCP) 관리·관제 SaaS 백엔드.
설계 기준: `docs/v1.0.0/` (API 계약·DB 설계·기능별 상세설계).

현재 상태: **foundation scaffold** — FastAPI 앱 골격, 설정, SQLite/PostgreSQL
공용 Store 계층, OIDC 세션 인증, CSRF/접근로그/본문상한 미들웨어.
도메인 기능(assets, operations, observability)은 미구현.

## 구조

- `src/agentcenter/config.py` — pydantic-settings (`AGENTCENTER_` env 접두사)
- `src/agentcenter/store/` — SQLite/PostgreSQL 이중 방언 Store
  (`db.py` 조합 루트, `schema_sqlite.py`/`schema_pg.py`, `pg_dialect.py`,
  `migrations.py`, 도메인 mixin `identity.py`/`platform.py`)
- `src/agentcenter/security.py` — Fernet 암호화, 세션/API 토큰 해시, loopback 게이트
- `src/agentcenter/webutil.py` — 외부 fetch SSRF 가드(DNS 고정 transport 포함)
- `src/agentcenter/api/` — FastAPI 앱 팩토리, CSRF, 페이지네이션, 민감필드, 라우터
- `src/agentcenter/services/oidc.py` — OIDC discovery/JWKS/PKCE/ID token 검증

## 실행

```bash
uv sync
cp .env.example .env   # 필요 값 채우기
uv run uvicorn agentcenter.api.app:app --port 8000
```

엔드포인트: `GET /api/v1/health` (공개), `GET /api/v1/auth/oidc/login|callback`,
`POST /api/v1/auth/logout`, `GET /api/v1/me`.

## 검증

```bash
uv run pytest
uv run ruff check src tests
uv run mypy src
```

설계 계약과 구현 간 판단 사항은 `FOUNDATION_NOTES.md` 참조.
