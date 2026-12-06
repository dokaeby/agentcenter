//! Collector daemon: poll sources, diff, send batches, heartbeat, status, skills.

use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, RwLock};
use std::time::Duration;

use ac_config::{merge, EffectiveConfig, LocalConfig};
use ac_core::{event_id, EventEnvelope, EventPayload, EventType};
use ac_net::{ApiClient, BatchResult};
use ac_skills::{inventory::default_roots, run_op, scan_source};
use ac_sources::{
    claude, codex, crush, devin, diff_snapshots, gemini, goose, health_seconds, hosthealth,
    longrun_threshold_seconds, omp, opencode, procscan, scan_claude_dir, scan_codex_dir,
    scan_crush, scan_devin, scan_gemini, scan_goose, scan_omp, scan_opencode_db, LocalRunTracker,
    Snapshot,
};
use ac_state::{InstanceLock, StateStore};
use chrono::Utc;
use tokio::time::interval;

pub struct Daemon {
    client: Arc<ApiClient>,
    store: StateStore,
    claude_root: PathBuf,
    codex_root: PathBuf,
    devin_root: PathBuf,
    gemini_dir: PathBuf,
    opencode_db: PathBuf,
    goose_root: PathBuf,
    crush_root: PathBuf,
    omp_root: PathBuf,
    epoch: String,
    local: LocalConfig,
    config: Arc<RwLock<EffectiveConfig>>,
    claude_error: Arc<Mutex<Option<String>>>,
    codex_error: Arc<Mutex<Option<String>>>,
    devin_error: Arc<Mutex<Option<String>>>,
    gemini_error: Arc<Mutex<Option<String>>>,
    opencode_error: Arc<Mutex<Option<String>>>,
    skill_pending: Arc<Mutex<usize>>,
    /// local_agent 소스 공용 장기 실행 트래커 — Python `_LocalRunTracker`.
    run_tracker: Mutex<LocalRunTracker>,
    /// host_metric emit 주기(초) — 0 이하면 해제. env 1회 판독(Python과 동일).
    health_seconds: f64,
}

impl Daemon {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        client: Arc<ApiClient>,
        state_dir: &Path,
        claude_root: PathBuf,
        codex_root: PathBuf,
        devin_root: PathBuf,
        gemini_dir: PathBuf,
        opencode_db: PathBuf,
        goose_root: PathBuf,
        crush_root: PathBuf,
        omp_root: PathBuf,
        local: LocalConfig,
    ) -> Self {
        // epoch는 프로세스 수명 동안 고정 — 틱마다 바꾸면 서버 워터마크가 흔들린다.
        let epoch = format!(
            "{}-{}",
            Utc::now().format("%Y-%m-%dT%H:%M:%SZ"),
            std::process::id()
        );
        let config = Arc::new(RwLock::new(merge(&local, None)));
        Self {
            client,
            store: StateStore::new(state_dir),
            claude_root,
            codex_root,
            devin_root,
            gemini_dir,
            opencode_db,
            goose_root,
            crush_root,
            omp_root,
            epoch,
            local,
            config,
            claude_error: Arc::new(Mutex::new(None)),
            codex_error: Arc::new(Mutex::new(None)),
            devin_error: Arc::new(Mutex::new(None)),
            gemini_error: Arc::new(Mutex::new(None)),
            opencode_error: Arc::new(Mutex::new(None)),
            skill_pending: Arc::new(Mutex::new(0)),
            run_tracker: Mutex::new(LocalRunTracker::new(
                state_dir.join("local_runs.json"),
                longrun_threshold_seconds(),
            )),
            health_seconds: health_seconds(),
        }
    }

    pub async fn run(&self) -> anyhow::Result<()> {
        let _lock = InstanceLock::acquire(self.store.dir())?
            .ok_or_else(|| anyhow::anyhow!("another collector instance is running"))?;
        // v2 우선 — 구형 v1 Python 수집기가 살아 있으면 종료한다.
        // v1은 자체 v2 감지로 대기 모드에 들어가 중복 수집하지 않는다.
        for pid in procscan::terminate_legacy_v1_collectors() {
            tracing::warn!(pid, "terminated legacy v1 collector");
        }
        tracing::info!(state_dir = %self.store.dir().display(), epoch = %self.epoch, "collector started");

        // 시작 시 서버 config를 1회 시도 — 실패하면 로컬 설정으로 계속한다.
        if let Ok(doc) = self.client.config().await {
            *self.config.write().expect("config lock") = merge(&self.local, Some(&doc));
            tracing::info!(version = doc.version, "server config applied");
        }

        let (poll_secs, heartbeat_secs) = {
            let cfg = self.config.read().expect("config lock");
            (cfg.poll, cfg.heartbeat)
        };
        let mut poll = interval(poll_secs.max(Duration::from_secs(1)));
        let mut heartbeat = interval(heartbeat_secs.max(Duration::from_secs(1)));
        let mut status = interval(Duration::from_secs(60));
        let mut skills = interval(Duration::from_secs(300));
        let mut skill_ops = interval(Duration::from_secs(60));
        let mut config = interval(Duration::from_secs(300));
        // host_metric — env 고정값이라 재구성 불필요. 해제 시 사실상 발화 안 함.
        let health_period = if self.health_seconds.is_finite() && self.health_seconds > 0.0 {
            // 극단적으로 작은 값은 0 길이 interval 패닉을 유발한다 — 최소 1초.
            Duration::from_secs_f64(self.health_seconds.clamp(1.0, 86_400.0))
        } else {
            Duration::from_secs(86_400)
        };
        let mut health = interval(health_period);
        let mut reconfigure = false;

        loop {
            tokio::select! {
                _ = tokio::signal::ctrl_c() => break,
                _ = poll.tick() => {
                    let sources = self.config.read().expect("config lock").sources.clone();
                    tracing::debug!(?sources, "poll tick");
                    if sources.get("claude").copied().unwrap_or(false) {
                        if let Err(err) = self.tick_claude().await {
                            tracing::warn!(error = %err, "claude tick failed");
                        }
                    }
                    if sources.get("codex").copied().unwrap_or(false) {
                        if let Err(err) = self.tick_codex().await {
                            tracing::warn!(error = %err, "codex tick failed");
                        }
                    }
                    if sources.get("devin").copied().unwrap_or(false) {
                        if let Err(err) = self.tick_devin().await {
                            tracing::warn!(error = %err, "devin tick failed");
                        }
                    }
                    if sources.get("gemini").copied().unwrap_or(false) {
                        if let Err(err) = self.tick_gemini().await {
                            tracing::warn!(error = %err, "gemini tick failed");
                        }
                    }
                    if sources.get("local_agent").copied().unwrap_or(false) {
                        // Python local_agent_collector처럼 소스별 실패를 격리한다.
                        if let Err(err) = self.tick_opencode().await {
                            tracing::warn!(error = %err, "opencode tick failed");
                        }
                        if let Err(err) = self.tick_goose().await {
                            tracing::warn!(error = %err, "goose tick failed");
                        }
                        if let Err(err) = self.tick_crush().await {
                            tracing::warn!(error = %err, "crush tick failed");
                        }
                        if let Err(err) = self.tick_omp().await {
                            tracing::warn!(error = %err, "omp tick failed");
                        }
                        if let Err(err) = self.tick_host().await {
                            tracing::warn!(error = %err, "host tick failed");
                        }
                    } else if let Err(err) = self.tick_local_agent_end().await {
                        // local_agent 해제 — 세션들을 종료 수렴시킨다.
                        tracing::warn!(error = %err, "local_agent end tick failed");
                    }
                }
                _ = heartbeat.tick() => {
                    if let Err(err) = self.client.heartbeat().await {
                        tracing::warn!(error = %err, "heartbeat failed");
                    }
                }
                _ = status.tick() => {
                    // v1 부활 감시 — 60초마다 재탐지해 launchd/systemd가
                    // 재기동한 v1 수집기도 종료한다(시작 시 1회만이면
                    // 이후 재기동분과 공존하게 된다).
                    for pid in procscan::terminate_legacy_v1_collectors() {
                        tracing::warn!(pid, "terminated legacy v1 collector");
                    }
                    if let Err(err) = self.report_status().await {
                        tracing::warn!(error = %err, "status report failed");
                    }
                }
                _ = skills.tick() => {
                    if self.config.read().expect("config lock").skills_enabled {
                        if let Err(err) = self.sync_skills().await {
                            tracing::warn!(error = %err, "skill sync failed");
                        }
                    }
                }
                _ = skill_ops.tick() => {
                    if self.config.read().expect("config lock").skills_enabled {
                        if let Err(err) = self.tick_skill_ops().await {
                            tracing::warn!(error = %err, "skill op loop failed");
                        }
                    }
                }
                _ = config.tick() => {
                    match self.client.config().await {
                        Ok(doc) => {
                            *self.config.write().expect("config lock") = merge(&self.local, Some(&doc));
                            reconfigure = true;
                            tracing::info!(version = doc.version, "server config refreshed");
                        }
                        Err(err) => tracing::warn!(error = %err, "config refresh failed — keeping last"),
                    }
                }
                _ = health.tick() => {
                    // host_metric은 local_agent 소유 — 해제 시 emit 중단.
                    let local_on = self
                        .config
                        .read()
                        .expect("config lock")
                        .sources
                        .get("local_agent")
                        .copied()
                        .unwrap_or(false);
                    if local_on {
                        if let Err(err) = self.tick_health().await {
                            tracing::warn!(error = %err, "host_metric emit failed");
                        }
                    }
                }
            }
            if reconfigure {
                let cfg = self.config.read().expect("config lock");
                poll = interval(cfg.poll.max(Duration::from_secs(1)));
                heartbeat = interval(cfg.heartbeat.max(Duration::from_secs(1)));
                reconfigure = false;
            }
        }
        tracing::info!("collector stopped");
        Ok(())
    }

    fn set_error(slot: &Arc<Mutex<Option<String>>>, error: Option<String>) {
        *slot.lock().expect("error lock") = error;
    }

    async fn tick_claude(&self) -> anyhow::Result<()> {
        let snapshots = match scan_claude_dir(&self.claude_root) {
            Ok(snapshots) => {
                Self::set_error(&self.claude_error, None);
                snapshots
            }
            Err(err) => {
                Self::set_error(&self.claude_error, Some(err.to_string()));
                return Err(err.into()); // 스캔 실패를 세션 종료로 오판하지 않는다.
            }
        };
        let loaded = self.store.load(claude::SOURCE_ID, &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            &snapshots,
            claude::PREFIX,
            &self.epoch,
            claude::CLIENT_NAME,
        );
        self.flush(claude::SOURCE_ID, diff, loaded.recovered).await
    }

    async fn tick_codex(&self) -> anyhow::Result<()> {
        // 루트 부재는 미설치 — 빈 스캔으로 기존 세션을 종료 수렴시킨다(Python 패리티).
        let snapshots = if self.codex_root.is_dir() {
            scan_codex_dir(&self.codex_root)
        } else {
            Vec::new()
        };
        Self::set_error(&self.codex_error, None);
        let loaded = self.store.load("codex", &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            &snapshots,
            codex::CODEX_PREFIX,
            &self.epoch,
            codex::CODEX_CLIENT,
        );
        self.flush("codex", diff, loaded.recovered).await
    }

    async fn tick_devin(&self) -> anyhow::Result<()> {
        let snapshots = if self.devin_root.is_dir() {
            let now =
                Utc::now().timestamp() as f64 + Utc::now().timestamp_subsec_nanos() as f64 / 1e9;
            scan_devin(&self.devin_root, now)
        } else {
            Vec::new()
        };
        Self::set_error(&self.devin_error, None);
        let loaded = self.store.load("devin", &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            &snapshots,
            devin::DEVIN_PREFIX,
            &self.epoch,
            devin::DEVIN_CLIENT,
        );
        self.flush("devin", diff, loaded.recovered).await
    }

    async fn tick_gemini(&self) -> anyhow::Result<()> {
        let snapshots = if self.gemini_dir.is_dir() {
            let now =
                Utc::now().timestamp() as f64 + Utc::now().timestamp_subsec_nanos() as f64 / 1e9;
            scan_gemini(&self.gemini_dir, now)
        } else {
            Vec::new()
        };
        Self::set_error(&self.gemini_error, None);
        let loaded = self.store.load("gemini", &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            &snapshots,
            gemini::GEMINI_PREFIX,
            &self.epoch,
            gemini::GEMINI_CLIENT,
        );
        self.flush("gemini", diff, loaded.recovered).await
    }

    async fn tick_opencode(&self) -> anyhow::Result<()> {
        // db 부재는 미설치 — 빈 스캔으로 세션 종료 수렴(Python 패리티).
        let mut snapshots = if self.opencode_db.is_file() {
            let now_ms = Utc::now().timestamp_millis();
            match scan_opencode_db(&self.opencode_db, now_ms) {
                Ok(snapshots) => {
                    Self::set_error(&self.opencode_error, None);
                    snapshots
                }
                Err(err) => {
                    Self::set_error(&self.opencode_error, Some(err.clone()));
                    return Err(anyhow::anyhow!(err));
                }
            }
        } else {
            Self::set_error(&self.opencode_error, None);
            Vec::new()
        };
        tracing::debug!(sessions = snapshots.len(), "opencode scanned");
        let now = Utc::now().timestamp() as f64 + Utc::now().timestamp_subsec_nanos() as f64 / 1e9;
        self.run_tracker
            .lock()
            .expect("tracker lock")
            .apply("opencode", &mut snapshots, now);
        let loaded = self.store.load("opencode", &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            &snapshots,
            opencode::OPENCODE_PREFIX,
            &self.epoch,
            opencode::OPENCODE_CLIENT,
        );
        self.flush("opencode", diff, loaded.recovered).await
    }

    /// goose/crush는 미설치가 정상 상태 — DB가 없으면 빈 스캔(에러 아님).
    async fn tick_goose(&self) -> anyhow::Result<()> {
        let now = Utc::now().timestamp() as f64 + Utc::now().timestamp_subsec_nanos() as f64 / 1e9;
        let mut snapshots = scan_goose(&self.goose_root, now);
        self.run_tracker
            .lock()
            .expect("tracker lock")
            .apply("goose", &mut snapshots, now);
        let loaded = self.store.load("goose", &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            &snapshots,
            goose::GOOSE_PREFIX,
            &self.epoch,
            goose::GOOSE_CLIENT,
        );
        self.flush("goose", diff, loaded.recovered).await
    }

    async fn tick_crush(&self) -> anyhow::Result<()> {
        let now = Utc::now().timestamp() as f64 + Utc::now().timestamp_subsec_nanos() as f64 / 1e9;
        let mut snapshots = scan_crush(&self.crush_root, now);
        self.run_tracker
            .lock()
            .expect("tracker lock")
            .apply("crush", &mut snapshots, now);
        let loaded = self.store.load("crush", &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            &snapshots,
            crush::CRUSH_PREFIX,
            &self.epoch,
            crush::CRUSH_CLIENT,
        );
        self.flush("crush", diff, loaded.recovered).await
    }

    /// omp는 미설치가 정상 상태 — sessions/가 없으면 빈 스캔(에러 아님).
    async fn tick_omp(&self) -> anyhow::Result<()> {
        let now = Utc::now().timestamp() as f64 + Utc::now().timestamp_subsec_nanos() as f64 / 1e9;
        let mut snapshots = scan_omp(&self.omp_root, now);
        // 사용량 계량은 전용 커넥터 소유 — Python local_agent 수집기와 동일하게
        // 델타 입력을 비워 usage_reported를 발생시키지 않는다(이중 집계 방지).
        for snap in &mut snapshots {
            snap.tokens_in = None;
            snap.tokens_out = None;
            snap.requests = None;
            snap.tool_calls = None;
        }
        self.run_tracker
            .lock()
            .expect("tracker lock")
            .apply("omp", &mut snapshots, now);
        let loaded = self.store.load("omp", &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            &snapshots,
            omp::OMP_PREFIX,
            &self.epoch,
            omp::OMP_CLIENT,
        );
        self.flush("omp", diff, loaded.recovered).await
    }

    /// 호스트 생존 세션 — Python `local:host:<hostname>` pseudo-source 포팅.
    /// doing에 소스별 세션 수·감지 프로세스 요약을 싣는다.
    async fn tick_host(&self) -> anyhow::Result<()> {
        let host = procscan::hostname();
        let now = Utc::now();
        // 꺼진 소스의 stale track이 세션 수에 남지 않게 enabled 여부를 본다.
        // opencode/goose/crush/omp는 local_agent 게이트를 공유한다.
        let enabled = self.config.read().expect("config lock").sources.clone();
        let is_on = |name: &str| {
            let key = if matches!(name, "opencode" | "goose" | "crush" | "omp") {
                "local_agent"
            } else {
                name
            };
            enabled.get(key).copied().unwrap_or(false)
        };
        // 소스별 live 세션 수 + 최악 상태 (Python per_tool 집계와 동일 소스 집합).
        let mut per_tool: Vec<(String, usize)> = Vec::new();
        let mut any_waiting = false;
        let mut any_running = false;
        // 트래커 prune/long-run 집계용 "<source>:<session_key>" 활성 키 집합.
        let mut live_keys: HashSet<String> = HashSet::new();
        for source in [
            "claude", "codex", "devin", "gemini", "opencode", "goose", "crush", "omp",
        ] {
            if !is_on(source) {
                continue;
            }
            let loaded = self.store.load(source, &self.epoch)?;
            let mut live = 0usize;
            for (session_key, track) in &loaded.state.sessions {
                if track.ended {
                    continue;
                }
                live += 1;
                live_keys.insert(format!("{source}:{session_key}"));
                match track.status.as_str() {
                    "waiting_input" | "waiting_approval" => any_waiting = true,
                    "running" | "queued" => any_running = true,
                    _ => {}
                }
            }
            if live > 0 {
                per_tool.push((source.to_string(), live));
            }
        }
        per_tool.sort();
        // 사라진 세션의 stale 마크 제거 + 임계 초과 세션 수 — Python
        // _mark_long_running/_host_snapshot의 prune·count에 대응.
        let now_f =
            Utc::now().timestamp() as f64 + Utc::now().timestamp_subsec_nanos() as f64 / 1e9;
        let long_run = {
            let mut tracker = self.run_tracker.lock().expect("tracker lock");
            tracker.prune(&live_keys);
            tracker.long_run_count(&live_keys, now_f)
        };
        let mut infos = procscan::scan_agent_process_details();
        infos.truncate(procscan::MAX_INFOS);
        let doing = procscan::host_doing(&per_tool, &[], &infos, long_run);
        let status = if any_waiting {
            ac_core::RunStatus::WaitingInput
        } else if any_running {
            ac_core::RunStatus::Running
        } else {
            ac_core::RunStatus::Idle
        };
        let label = procscan::host_label();
        let title = if label.is_empty() {
            host.clone()
        } else {
            format!("{host} ({label})")
        };
        let snap = Snapshot {
            session_key: format!("host:{host}"),
            title,
            // Python platform.system()과 동일 표기 (Darwin/Linux/Windows).
            project: if cfg!(target_os = "macos") {
                "Darwin".into()
            } else if cfg!(windows) {
                "Windows".into()
            } else {
                "Linux".into()
            },
            doing,
            status,
            provider: Some("local".into()),
            event_at: Some(now),
            ..Default::default()
        };
        let loaded = self.store.load("host", &self.epoch)?;
        let diff = diff_snapshots(
            loaded.state,
            std::slice::from_ref(&snap),
            "local-",
            &self.epoch,
            "local-agent",
        );
        self.flush("host", diff, loaded.recovered).await
    }

    /// local_agent 비활성 시 소속 세션(opencode/goose/crush/omp) + 호스트
    /// pseudo-session 종료 — 빈 스냅샷 diff가 SessionEnded를 emit한다.
    async fn tick_local_agent_end(&self) -> anyhow::Result<()> {
        for (source, prefix, client) in [
            (
                "opencode",
                opencode::OPENCODE_PREFIX,
                opencode::OPENCODE_CLIENT,
            ),
            ("goose", goose::GOOSE_PREFIX, goose::GOOSE_CLIENT),
            ("crush", crush::CRUSH_PREFIX, crush::CRUSH_CLIENT),
            ("omp", omp::OMP_PREFIX, omp::OMP_CLIENT),
        ] {
            let loaded = self.store.load(source, &self.epoch)?;
            if loaded.state.sessions.values().all(|t| t.ended) {
                continue;
            }
            let diff = diff_snapshots(loaded.state, &[], prefix, &self.epoch, client);
            self.flush(source, diff, loaded.recovered).await?;
        }
        self.tick_host_end().await
    }

    /// local_agent 비활성 시 호스트 pseudo-session 종료 — 빈 스냅샷 diff가
    /// SessionEnded를 한 번 emit하고 이후 틱은 no-op이다.
    async fn tick_host_end(&self) -> anyhow::Result<()> {
        let loaded = self.store.load("host", &self.epoch)?;
        if loaded.state.sessions.values().all(|t| t.ended) {
            return Ok(());
        }
        let diff = diff_snapshots(loaded.state, &[], "local-", &self.epoch, "local-agent");
        self.flush("host", diff, loaded.recovered).await
    }

    async fn flush(
        &self,
        source: &str,
        diff: ac_sources::claude::ClaudeDiff,
        recovered: bool,
    ) -> anyhow::Result<()> {
        if diff.events.is_empty() && !recovered {
            return Ok(());
        }
        if !diff.events.is_empty() {
            let result = self.post_batch_chunked(&diff.events).await?;
            let rejected = rejections(&result, &diff.events);
            // Python 패리티: 항목 단위 거부는 로깅 후 상태 커밋 — 동일
            // event_id는 서버가 동일하게 판정하므로 재시도는 wedge만 만든다.
            for id in rejected.iter().take(3) {
                tracing::warn!(source, event_id = %id, "event rejected by server");
            }
            if !rejected.is_empty() {
                tracing::warn!(
                    source,
                    rejected = rejected.len(),
                    sent = diff.events.len(),
                    "batch had rejected/unresolved events"
                );
            }
            tracing::info!(
                source,
                sent = diff.events.len(),
                results = result.results.len(),
                "batch accepted"
            );
        }
        let mut state = diff.state;
        self.store.save(&mut state)?;
        Ok(())
    }

    /// events/batch 단일 요청 상한(서버 observability_batch_max_events=200)
    /// 대응 — Python `_ChunkedHTTP` 포팅. 청크 크기는 상한의 절반(100).
    /// 한 청크라도 실패하면 Err — 상태를 저장하지 않아 다음 틱에 동일
    /// 이벤트 id로 재전송되고, 이미 수용된 청크는 서버가 duplicate로 판정.
    async fn post_batch_chunked(&self, events: &[EventEnvelope]) -> anyhow::Result<BatchResult> {
        const CHUNK: usize = 100;
        if events.len() <= CHUNK {
            return Ok(self.client.batch(events).await?);
        }
        let mut results = Vec::with_capacity(events.len());
        for chunk in events.chunks(CHUNK) {
            let part = self.client.batch(chunk).await?;
            results.extend(part.results);
        }
        Ok(BatchResult { results })
    }

    /// 주기적 호스트 헬스 이벤트 — Python `_maybe_emit_health` 포팅.
    /// `custom:host_metric` 타입은 서버가 미지 type으로 이벤트 이력에만
    /// 저장한다(투영 없음). 호스트 세션 seq==0(session_started 미emit)이면
    /// 미룬다 — seq만 증가하면 다음 사이클의 is_new 판정이 어긋난다.
    async fn tick_health(&self) -> anyhow::Result<()> {
        if !(self.health_seconds.is_finite() && self.health_seconds > 0.0) {
            return Ok(());
        }
        let host = procscan::hostname();
        let key = format!("host:{host}");
        let mut loaded = self.store.load("host", &self.epoch)?;
        let Some(track) = loaded.state.sessions.get(&key) else {
            return Ok(());
        };
        if track.ended || track.seq == 0 {
            return Ok(());
        }
        let metrics = hosthealth::collect_host_health();
        if metrics.is_empty() {
            return Ok(());
        }
        let seq = track.seq + 1;
        let event = EventEnvelope {
            id: event_id("local-", &key, "custom:host_metric", "", seq, "host_metric"),
            etype: EventType::Custom("custom:host_metric".into()),
            occurred_at: Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Millis, true),
            session_id: key.clone(),
            run_id: key.clone(),
            source_epoch: self.epoch.clone(),
            source_sequence: seq,
            project_id: String::new(),
            payload: EventPayload {
                client_name: "local-agent".into(),
                provider_family: Some("local".into()),
                surface: Some("local-agent".into()),
                evidence: Some("local-host".into()),
                metrics: Some(serde_json::Value::Object(metrics)),
                ..Default::default()
            },
        };
        let result = self.client.batch(std::slice::from_ref(&event)).await?;
        // Python 패리티: 거부돼도 seq 증가분은 유지 — 되돌리면 다음
        // 간격에 동일 event_id+다른 metrics로 conflict가 영구 반복된다.
        if !rejections(&result, std::slice::from_ref(&event)).is_empty() {
            tracing::warn!("host_metric event rejected by server");
        }
        // 사이클 diff 밖 emit — seq 증가분과 seen id를 즉시 영속화해야
        // 재시작 후 동일 event_id 재사용(서로 다른 metrics → conflict)을 막는다.
        if let Some(track) = loaded.state.sessions.get_mut(&key) {
            track.seq = seq;
        }
        loaded.state.remember(event.id.clone());
        self.store.save(&mut loaded.state)?;
        tracing::info!(
            keys = event
                .payload
                .metrics
                .as_ref()
                .map(|m| m.as_object().map(|o| o.len()).unwrap_or(0))
                .unwrap_or(0),
            "host_metric emitted"
        );
        Ok(())
    }

    fn status_entry(
        enabled: bool,
        implemented: bool,
        error: Option<&str>,
        sessions: usize,
    ) -> serde_json::Value {
        let state = if !enabled {
            "disabled"
        } else if !implemented {
            "unknown"
        } else if error.is_some() {
            "error"
        } else {
            "active"
        };
        serde_json::json!({"state": state, "sessions": sessions, "last_error": error})
    }

    async fn report_status(&self) -> anyhow::Result<()> {
        let cfg = self.config.read().expect("config lock").clone();
        let sessions = |source: &str| {
            self.store
                .load(source, &self.epoch)
                .map(|loaded| loaded.state.sessions.len())
                .unwrap_or(0)
        };
        let claude_error = self.claude_error.lock().expect("error lock").clone();
        let codex_error = self.codex_error.lock().expect("error lock").clone();
        let devin_error = self.devin_error.lock().expect("error lock").clone();
        let gemini_error = self.gemini_error.lock().expect("error lock").clone();
        let opencode_error = self.opencode_error.lock().expect("error lock").clone();
        let mut sources = serde_json::Map::new();
        for (id, enabled) in &cfg.sources {
            let (implemented, error, count) = match id.as_str() {
                "claude" => (true, claude_error.as_deref(), sessions("claude")),
                "codex" => (true, codex_error.as_deref(), sessions("codex")),
                "devin" => (true, devin_error.as_deref(), sessions("devin")),
                "gemini" => (true, gemini_error.as_deref(), sessions("gemini")),
                "local_agent" => (
                    true,
                    opencode_error.as_deref(),
                    sessions("opencode") + sessions("goose") + sessions("crush") + sessions("omp"),
                ),
                _ => (false, None, 0),
            };
            sources.insert(
                id.clone(),
                Self::status_entry(*enabled, implemented, error, count),
            );
        }
        let report = serde_json::json!({
            "agent": "agentcenter-collector",
            "agent_version": env!("CARGO_PKG_VERSION"),
            "host_label": std::env::var("HOSTNAME")
                .or_else(|_| std::env::var("COMPUTERNAME"))
                .unwrap_or_else(|_| "unknown".into()),
            "sources": sources,
            "skill_actions": { "pending": *self.skill_pending.lock().expect("pending lock") },
            // credential이 machine_id를 증명하므로 서버가 fingerprint=''인
            // 기존 머신 행을 백필할 수 있다(재등록 dedup 연결).
            "fingerprint": ac_platform::machine_fingerprint(),
        });
        self.client.status(&report).await?;
        Ok(())
    }

    async fn tick_skill_ops(&self) -> anyhow::Result<()> {
        let dirs: std::collections::BTreeMap<String, std::path::PathBuf> =
            default_roots(&dirs::home_dir().unwrap_or_else(|| std::path::PathBuf::from(".")))
                .into_iter()
                .map(|(id, root)| (id.to_string(), root))
                .collect();
        let data = self.client.pending_ops().await?;
        let ops = data
            .get("ops")
            .or_else(|| data.get("items"))
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        *self.skill_pending.lock().expect("pending lock") = ops.len();
        for op in ops {
            let Some(id) = op.get("id").and_then(|v| v.as_str()) else {
                continue;
            };
            let op_name = op.get("op").and_then(|v| v.as_str()).unwrap_or("");
            let payload = op
                .get("payload")
                .cloned()
                .unwrap_or(serde_json::Value::Null);
            let code = match self.client.claim_op(id).await {
                Ok(resp) => resp
                    .get("claim_token")
                    .and_then(|v| v.as_str())
                    .map(str::to_string),
                Err(_) => None,
            };
            let Some(token) = code else { continue };
            let outcome = run_op(op_name, &payload, &dirs);
            let mut body = serde_json::json!({
                "status": match outcome.status {
                    ac_skills::OpStatus::Done => "done",
                    ac_skills::OpStatus::Failed => "failed",
                },
                "claim_token": token,
            });
            if let Some(result) = outcome.result {
                body["result"] = result;
            }
            if let Some(error) = outcome.error {
                body["error"] = serde_json::Value::String(error);
            }
            if let Err(err) = self.client.report_op(id, &body).await {
                tracing::warn!(error = %err, op = %op_name, id = %id, "op result report failed");
            }
        }
        Ok(())
    }

    async fn sync_skills(&self) -> anyhow::Result<()> {
        let home = dirs::home_dir().unwrap_or_else(|| PathBuf::from("."));
        let sources: Vec<_> = default_roots(&home)
            .into_iter()
            .map(|(id, root)| scan_source(id, &root))
            .collect();
        let payload = serde_json::json!({ "sources": sources });
        self.client.skill_sync(&payload).await?;
        tracing::info!(
            sources = payload["sources"].as_array().map(|a| a.len()).unwrap_or(0),
            "skill sync sent"
        );
        Ok(())
    }
}

fn rejections(result: &BatchResult, events: &[EventEnvelope]) -> Vec<String> {
    let mut seen = std::collections::HashSet::new();
    let mut rejected: Vec<String> = result
        .results
        .iter()
        .filter_map(|entry| {
            // 서버는 event_id 키로 돌려준다 — id는 구형/테스트 응답 호환용.
            let id = entry
                .get("event_id")
                .or_else(|| entry.get("id"))
                .and_then(|v| v.as_str())
                .unwrap_or("?")
                .to_string();
            seen.insert(id.clone());
            // status 누락/비수락 값은 거부로 간주 — 성공 처리하면 이벤트가 유실된다.
            let status = entry.get("status").and_then(|v| v.as_str()).unwrap_or("");
            if matches!(status, "accepted" | "duplicate") {
                return None;
            }
            Some(id)
        })
        .collect();
    // 결과에 없는 이벤트는 미확인 — 성공으로 저장해 유실시키지 않는다.
    for event in events {
        if !seen.contains(&event.id) {
            rejected.push(event.id.clone());
        }
    }
    rejected
}

#[cfg(test)]
mod tests {
    use super::*;

    // 서버 계약과 동일하게 event_id 키 사용.
    fn result(status: &str, id: &str) -> serde_json::Value {
        serde_json::json!({"event_id": id, "status": status})
    }

    #[test]
    fn status_entry_covers_all_states() {
        assert_eq!(
            super::Daemon::status_entry(false, true, None, 0)["state"],
            "disabled"
        );
        assert_eq!(
            super::Daemon::status_entry(true, false, None, 0)["state"],
            "unknown"
        );
        let error = super::Daemon::status_entry(true, true, Some("boom"), 2);
        assert_eq!(error["state"], "error");
        assert_eq!(error["last_error"], "boom");
        assert_eq!(error["sessions"], 2);
        assert_eq!(
            super::Daemon::status_entry(true, true, None, 1)["state"],
            "active"
        );
    }

    fn env(id: &str) -> EventEnvelope {
        EventEnvelope {
            id: id.to_string(),
            etype: EventType::Custom("custom:test".into()),
            occurred_at: String::new(),
            session_id: String::new(),
            run_id: String::new(),
            source_epoch: String::new(),
            source_sequence: 0,
            project_id: String::new(),
            payload: EventPayload::default(),
        }
    }

    #[test]
    fn accepted_and_duplicate_are_not_rejections() {
        let batch = BatchResult {
            results: vec![result("accepted", "a"), result("duplicate", "b")],
        };
        assert!(rejections(&batch, &[env("a"), env("b")]).is_empty());
    }

    #[test]
    fn rejected_and_conflict_are_reported_with_id() {
        let batch = BatchResult {
            results: vec![
                result("accepted", "a"),
                result("rejected", "b"),
                result("conflict", "c"),
            ],
        };
        assert_eq!(
            rejections(&batch, &[env("a"), env("b"), env("c")]),
            vec!["b".to_string(), "c".to_string()]
        );
    }

    #[test]
    fn missing_result_entry_is_rejection() {
        let batch = BatchResult {
            results: vec![result("accepted", "a")],
        };
        // "b"가 results에 없음 — 미확인 이벤트로 거부 처리.
        assert_eq!(
            rejections(&batch, &[env("a"), env("b")]),
            vec!["b".to_string()]
        );
        // 빈 results는 전송 이벤트 전부 거부.
        let empty = BatchResult { results: vec![] };
        assert_eq!(
            rejections(&empty, &[env("a"), env("b")]),
            vec!["a".to_string(), "b".to_string()]
        );
    }
}
