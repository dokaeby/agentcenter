# agentcenter

[한국어](README.md) · [English](README.en.md) · [中文](README.zh-CN.md)

**AI agent control center (Agent Office)**. A self-hostable tool that monitors and
controls the runs, skills, costs, approvals, and audit events of Claude Code, Codex,
Gemini, Devin, and OpenCode across multiple machines.

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![Rust](https://img.shields.io/badge/Rust-collector-000000?logo=rust&logoColor=white)
![SQLite | PostgreSQL](https://img.shields.io/badge/DB-SQLite%20%7C%20PostgreSQL-336791?logo=postgresql&logoColor=white)

![Token usage screen](docs/screenshots/usage-dashboard.png)

> Token usage dashboard in the control center.

- Backend: FastAPI with SQLite/PostgreSQL (`src/agentcenter`)
- Frontend: React SPA with 12 views (`web`)
- Collector: single Rust binary for macOS, Windows, and Linux (`v2/collector`)
- Legacy Python collectors: `connector/` (per-platform logs and sessions, migrating to Rust)

The current design and verification status live in [`docs/v1.0.4/`](docs/v1.0.4/README.md).

## Features

| Area | What it does |
|---|---|
| Monitoring | Machine, connector, agent, session, and run state; SSE event stream; latency and health panels |
| Skill management | Installed skill list with versions and sources; enable, install, and upload; skill radar collection and analysis |
| Approvals and operations | Approval requests, command runs, write grants, conflict checks, and merge proposals |
| Usage | Token and cost totals per LLM model, usage share, 30-day summary, provider account state |
| Audit and operations | Access, auth, and admin audit logs; backup and restore; release and recovery epochs |
| Multi-tenancy | Organization isolation, roles ordered `viewer < approver < operator`, idempotency-key based writes |
| Collector install | One-click installer in the web UI (operator-only, embedded org install key), SHA-256 verification, launchd/systemd/Task Scheduler registration. Manual enrollment uses device-code approval |

## Architecture

```mermaid
flowchart LR
  C[Rust collector<br/>macOS · Windows · Linux] -->|events · usage · config| API[FastAPI]
  P[Python collector] -->|events| API
  W[React SPA /app] -->|/api/v1| API
  API --> DB[(SQLite / PostgreSQL)]
  API --> WK[worker: analysis · radar]
```

| Path | Purpose |
|---|---|
| `src/agentcenter/api/` | FastAPI app, auth, CSRF, idempotency, pagination, routers |
| `src/agentcenter/services/` | Observability, skills, approvals, conflicts, usage, installer services |
| `src/agentcenter/store/` | Shared SQLite/PostgreSQL store and migrations |
| `src/agentcenter/workers/` | Radar, analysis, and background jobs |
| `web/src/` | React SPA: dashboard, runs, sessions, monitor, approvals, device, operations, audit, infra, skills, radar, usage |
| `v2/collector/` | Rust workspace: collector binary and `ac-*` crates |
| `connector/` | Legacy Python collectors and platform adapters |
| `deploy/`, `scripts/` | Docker Compose, deployment, backup, and restore |
| `tests/`, `web/**/*.test.ts(x)` | pytest, vitest, and Rust inline tests |

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 22.

```bash
uv sync --extra dev
cp .env.example .env          # fill in what you need; never commit secrets

cd web && npm ci && npm run build && cd ..

uv run uvicorn agentcenter.api.app:app --host 0.0.0.0 --port 8000
```

- Web UI: `http://localhost:8000/app/`
- Health check: `GET /api/v1/health` (public)
- Web SSO login needs OIDC settings (`AGENTCENTER_OIDC_*`). Without them, only the OIDC
  routes return `501 not_configured`; API-key and connector auth keep working.
- Local development uses SQLite under `AGENTCENTER_MODE=debug`. `release` normally needs
  a PostgreSQL DSN and an encryption key. SQLite is allowed only for one-off checks with
  `AGENTCENTER_ALLOW_EPHEMERAL_DB=1` set explicitly.

## Install the collector

Use the install button in the web header or call the installer API directly (operator
role required). The script embeds a dedicated org install key (1-year TTL); running it
enrolls the machine into the organization immediately — keep the script private.

```bash
curl -fsS -X POST http://localhost:8000/api/v1/collector/installer \
  -H 'content-type: application/json' \
  -H "authorization: Bearer $AGENTCENTER_API_KEY" \
  -d '{"os":"macos"}' -o install-agentcenter-collector.command
```

- Supported: macOS universal, Windows x86_64, Linux x86_64/aarch64
- The installer checks the SHA-256 of the release asset and stops on a mismatch.
- Remote servers must use HTTPS. HTTP is allowed for loopback development only.
- It registers a logon service with macOS launchd, Linux systemd (user), or Windows Task Scheduler.

## Verification

```bash
uv run pytest
uv run ruff check src tests
uv run mypy src

(cd web && npm test && npm run build)

(cd v2/collector && cargo test --workspace)
(cd v2/collector && cargo clippy --workspace --all-targets -- -D warnings)
(cd v2/collector && cargo fmt --all -- --check)
```

## Deployment

- Production: one Coolify container. A push to `develop` triggers a GitHub webhook,
  then an automatic build and deploy. The public URL is
  `https://agentcenter.tail9fdb3c.ts.net`.
- Self-hosting: `deploy/compose.yml` (api, worker, postgres, migration, proxy) and
  `scripts/deploy.sh`. See the [deployment guide](docs/v1.0.4/16_배포_설치_가이드_v1.0.4.md).
- Collector release tags and asset hashes are pinned in
  `src/agentcenter/services/installer.py`. Every new release must update both
  `_PINNED_RELEASE` and `_ASSET_SHA256`, or the installer is not issued.

## Security and operations

- Organization boundaries return 404 for cross-org resources. Roles are ordered
  `viewer < approver < operator`.
- Major write APIs require `Idempotency-Key` per their contract, with documented
  exceptions such as connector enrollment and heartbeat.
- Connector writes are checked against a lease, fencing token, recovery epoch, and a
  short-lived write grant.
- Approvals bind the purpose, plan hash, and expiry, and are rechecked just before execution.
- Tokens, sessions, API keys, and raw personal data are not written to logs or audit details.
- In production mode, startup fails when no encryption key is configured.

## Documentation

- [v1.0.4 development docs](docs/v1.0.4/README.md): as-built structure, API, DB, tests, deployment
- [API design](docs/v1.0.4/06_API_설계서_v1.0.4.md)
- [Deployment and installation guide](docs/v1.0.4/16_배포_설치_가이드_v1.0.4.md)
- [Operations and security guide](docs/v1.0.4/17_운영_보안_가이드_v1.0.4.md)
- [Screen design](docs/v1.0.4/18_화면설계서_v1.0.4.md)

Unverified items are listed separately from implemented features. Windows and Linux
collector E2E on real hardware, full browser UI automation, and write capability against
external platforms remain unverified.
