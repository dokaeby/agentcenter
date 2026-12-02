"""SQLite 스키마 — agentcenter.store.db에서 분리.

07_DB_설계서 §3(계정·머신·능력)·§7(감사)·§8(큐·outbox·멱등)의
foundation 테이블만 정의한다. 카탈로그·분석·변경·관제 도메인 테이블은
기능 구현 단계에서 추가한다.

식별자는 UUID 문자열(TEXT), 시각은 ISO8601 UTC TEXT — SQLite/PostgreSQL
이중 방언에서 동일 SQL이 동작하도록 jobMate와 같은 TEXT 관례를 따른다
(설계서는 timestamptz를 명시하나 dialect 통일을 위해 TEXT로 둔다 —
FOUNDATION_NOTES.md 참조).
"""

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- 조직 — 서비스 조직 단위(07 §3)
CREATE TABLE IF NOT EXISTS organizations (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- 사용자 — OIDC 외부 인증 식별자(07 §3)
-- oidc_issuer+oidc_subject UNIQUE. email은 감사 actor 표기용 부가 열.
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  oidc_issuer TEXT NOT NULL DEFAULT '',
  oidc_subject TEXT NOT NULL DEFAULT '',
  display_name TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(oidc_issuer, oidc_subject)
);
CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

-- 조직 멤버십 — 운영자(operator)·설치 승인자(approver)·조회자(viewer)
CREATE TABLE IF NOT EXISTS memberships (
  organization_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'viewer',
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (organization_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_memberships_user ON memberships(user_id);
CREATE INDEX IF NOT EXISTS idx_memberships_role ON memberships(organization_id, role);

-- 프로젝트 — 조직 범위 이름과 접근 정책(07 §3)
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL,
  name TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_projects_org ON projects(organization_id);

-- 머신 — desktop/mobile/server 구분, project_scope는 검증된 프로젝트 ID 집합 JSON(07 §3)
CREATE TABLE IF NOT EXISTS machines (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL,
  name TEXT NOT NULL,
  os TEXT NOT NULL DEFAULT '',
  os_version TEXT NOT NULL DEFAULT '',
  device_type TEXT NOT NULL DEFAULT 'desktop',
  project_scope TEXT NOT NULL DEFAULT '[]',
  version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_machines_org ON machines(organization_id);

-- 클라이언트 설치 — App/Web/CLI와 실제 앱 구분(07 §3)
CREATE TABLE IF NOT EXISTS client_installations (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL,
  machine_id TEXT NOT NULL,
  provider_family TEXT NOT NULL DEFAULT '',
  client_name TEXT NOT NULL,
  client_version TEXT NOT NULL DEFAULT '',
  surface TEXT NOT NULL DEFAULT '',
  scope TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_client_installations_machine ON client_installations(machine_id);
CREATE INDEX IF NOT EXISTS idx_client_installations_org ON client_installations(organization_id);

-- 커넥터 — secret 원문 금지, credential_hash만 저장. 머신·복구 세대 결합(07 §3)
CREATE TABLE IF NOT EXISTS connectors (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL,
  machine_id TEXT NOT NULL,
  credential_hash TEXT NOT NULL,
  recovery_epoch TEXT NOT NULL DEFAULT '',
  version INTEGER NOT NULL DEFAULT 1,
  revoked_at TEXT,
  last_seen_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_connectors_credential ON connectors(credential_hash);
CREATE INDEX IF NOT EXISTS idx_connectors_machine ON connectors(machine_id);
CREATE INDEX IF NOT EXISTS idx_connectors_org ON connectors(organization_id);

-- 커넥터 등록 — 일회 소비 CAS, 만료 기본안 10분(07 §3)
CREATE TABLE IF NOT EXISTS connector_enrollments (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL,
  machine_id TEXT NOT NULL,
  token_hash TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  consumed_at TEXT,
  created_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_connector_enrollments_token
  ON connector_enrollments(token_hash);
CREATE INDEX IF NOT EXISTS idx_connector_enrollments_machine ON connector_enrollments(machine_id);

-- capability 레코드 — 서비스 공통 메타데이터 또는 조직별 override(07 §3)
-- organization_id가 비어 있으면 전역(공개) capability.
CREATE TABLE IF NOT EXISTS capability_records (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL DEFAULT '',
  client_family TEXT NOT NULL,
  version_range TEXT NOT NULL DEFAULT '',
  os TEXT NOT NULL DEFAULT '',
  asset_type TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  support_level TEXT NOT NULL,
  verified_at TEXT,
  evidence_ref TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_capability_records_lookup
  ON capability_records(client_family, action, support_level);

-- 웹 세션 — OIDC 로그인 세션. 토큰 원문이 아닌 SHA-256 해시만 저장
-- (07 문서에 명시 테이블이 없으나 웹 인증 계약상 필요 — FOUNDATION_NOTES 참조)
CREATE TABLE IF NOT EXISTS auth_sessions (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  last_seen_at TEXT,
  current_org_id TEXT NOT NULL DEFAULT '',
  revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_exp ON auth_sessions(expires_at);

-- 감사 로그 — append-only, 행위자·결정·request_id·비밀 마스킹 상세(07 §7)
CREATE TABLE IF NOT EXISTS audit_logs (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL DEFAULT '',
  actor_type TEXT NOT NULL DEFAULT '',
  actor_id TEXT NOT NULL DEFAULT '',
  operation_id TEXT,
  action TEXT NOT NULL,
  decision TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL DEFAULT '',
  request_id TEXT NOT NULL DEFAULT '',
  redacted_details TEXT NOT NULL DEFAULT '{}',
  recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_logs_org ON audit_logs(organization_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_audit_logs_actor ON audit_logs(actor_type, actor_id);

-- 작업 큐 — SKIP LOCKED + lease + fencing token(07 §8)
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,
  resource_id TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'queued',
  attempts INTEGER NOT NULL DEFAULT 0,
  available_at TEXT NOT NULL,
  lease_owner TEXT,
  lease_until TEXT,
  fencing_token INTEGER NOT NULL DEFAULT 0,
  error_code TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state, available_at);

-- outbox — 원장 변경과 함께 저장, dispatcher 재전달(07 §8)
CREATE TABLE IF NOT EXISTS outbox (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL DEFAULT '',
  aggregate_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  payload_ref TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  published_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_outbox_unpublished ON outbox(published_at);

-- 멱등성 — UNIQUE(principal, route, key_hash), 다른 body는 409(07 §8)
-- credential·일회 등록 응답은 캐시에 원문 저장하지 않는다.
CREATE TABLE IF NOT EXISTS idempotency_records (
  id TEXT PRIMARY KEY,
  principal_id TEXT NOT NULL,
  route TEXT NOT NULL,
  key_hash TEXT NOT NULL,
  body_hash TEXT NOT NULL,
  resource_id TEXT NOT NULL DEFAULT '',
  response_status INTEGER,
  redacted_response TEXT NOT NULL DEFAULT '',
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(principal_id, route, key_hash)
);
CREATE INDEX IF NOT EXISTS idx_idempotency_exp ON idempotency_records(expires_at);

-- artifact 참조 — 대용량 파일의 소유권·무결성·보존 메타데이터(07 §4).
-- 파일 본문은 artifact 저장소 계층에 두고 공개 직접 URL은 두지 않는다.
CREATE TABLE IF NOT EXISTS artifact_refs (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL,
  storage_key TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  size_bytes INTEGER NOT NULL DEFAULT 0,
  media_type TEXT NOT NULL DEFAULT '',
  retention_until TEXT,
  encryption_key_ref TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_artifact_refs_key ON artifact_refs(storage_key);
CREATE INDEX IF NOT EXISTS idx_artifact_refs_org ON artifact_refs(organization_id);


-- skillRadar: 플랫폼별 일일 수집 스냅샷 (내부 큐레이션 데이터 — 조직 스코프 없음)
CREATE TABLE IF NOT EXISTS radar_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL,
  collected_date TEXT NOT NULL,
  metrics_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  UNIQUE(platform, collected_date)
);

CREATE TABLE IF NOT EXISTS radar_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_id INTEGER NOT NULL REFERENCES radar_snapshots(id),
  rank INTEGER NOT NULL,
  repo_full_name TEXT NOT NULL,
  repo_url TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  stars INTEGER NOT NULL DEFAULT 0,
  language TEXT NOT NULL DEFAULT '',
  topics_json TEXT NOT NULL DEFAULT '[]',
  readme_excerpt TEXT NOT NULL DEFAULT '',
  summary_en TEXT NOT NULL DEFAULT '',
  summary_zh TEXT NOT NULL DEFAULT '',
  summary_ko TEXT NOT NULL DEFAULT '',
  content_hash TEXT NOT NULL DEFAULT '',
  stars_today INTEGER,
  license TEXT NOT NULL DEFAULT '',
  taxonomy TEXT NOT NULL DEFAULT '',
  taxonomy_confidence REAL NOT NULL DEFAULT 0.0,
  rank_score REAL NOT NULL DEFAULT 0.0,
  summary_status TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_radar_items_snapshot ON radar_items(snapshot_id);
CREATE INDEX IF NOT EXISTS idx_radar_items_repo ON radar_items(repo_full_name, content_hash);

-- 마이그레이션 bookkeeping — jobMate와 동일 패턴
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  applied_at TEXT NOT NULL
);
"""
