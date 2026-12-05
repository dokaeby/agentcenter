//! Collector daemon: poll sources, diff, send batches, heartbeat, status, skills.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, RwLock};
use std::time::Duration;

use ac_config::{merge, EffectiveConfig, LocalConfig};
use ac_net::{ApiClient, BatchResult};
use ac_skills::{inventory::default_roots, run_op, scan_source};
use ac_sources::{claude, diff_snapshots, opencode, scan_claude_dir, scan_opencode_db};
use ac_state::{InstanceLock, StateStore};
use chrono::Utc;
use tokio::time::interval;

pub struct Daemon {
    client: Arc<ApiClient>,
    store: StateStore,
    claude_root: PathBuf,
    opencode_db: PathBuf,
    epoch: String,
    local: LocalConfig,
    config: Arc<RwLock<EffectiveConfig>>,
    claude_error: Arc<Mutex<Option<String>>>,
    opencode_error: Arc<Mutex<Option<String>>>,
    skill_pending: Arc<Mutex<usize>>,
}

impl Daemon {
    pub fn new(
        client: Arc<ApiClient>,
        state_dir: &Path,
        claude_root: PathBuf,
        opencode_db: PathBuf,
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
            opencode_db,
            epoch,
            local,
            config,
            claude_error: Arc::new(Mutex::new(None)),
            opencode_error: Arc::new(Mutex::new(None)),
            skill_pending: Arc::new(Mutex::new(0)),
        }
    }

    pub async fn run(&self) -> anyhow::Result<()> {
        let _lock = InstanceLock::acquire(self.store.dir())?
            .ok_or_else(|| anyhow::anyhow!("another collector instance is running"))?;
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
                    if sources.get("local_agent").copied().unwrap_or(false) {
                        if let Err(err) = self.tick_opencode().await {
                            tracing::warn!(error = %err, "opencode tick failed");
                        }
                    }
                }
                _ = heartbeat.tick() => {
                    if let Err(err) = self.client.heartbeat().await {
                        tracing::warn!(error = %err, "heartbeat failed");
                    }
                }
                _ = status.tick() => {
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
                            tracing::info!(version = doc.version, "server config refreshed");
                        }
                        Err(err) => tracing::warn!(error = %err, "config refresh failed — keeping last"),
                    }
                }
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

    async fn tick_opencode(&self) -> anyhow::Result<()> {
        let now_ms = Utc::now().timestamp_millis();
        let snapshots = match scan_opencode_db(&self.opencode_db, now_ms) {
            Ok(snapshots) => {
                Self::set_error(&self.opencode_error, None);
                snapshots
            }
            Err(err) => {
                Self::set_error(&self.opencode_error, Some(err.clone()));
                return Err(anyhow::anyhow!(err));
            }
        };
        tracing::debug!(sessions = snapshots.len(), "opencode scanned");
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
            let result = self.client.batch(&diff.events).await?;
            let rejected = rejections(&result);
            if !rejected.is_empty() {
                // 항목 거부를 성공으로 저장하면 이벤트가 영구 유실된다 — 저장하지 않고 다음 틱에 재시도.
                anyhow::bail!(
                    "batch had {} rejected/conflict events (first: {})",
                    rejected.len(),
                    rejected[0]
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

    async fn report_status(&self) -> anyhow::Result<()> {
        let cfg = self.config.read().expect("config lock").clone();
        let sessions = |source: &str| {
            self.store
                .load(source, &self.epoch)
                .map(|loaded| loaded.state.sessions.len())
                .unwrap_or(0)
        };
        let claude_error = self.claude_error.lock().expect("error lock").clone();
        let opencode_error = self.opencode_error.lock().expect("error lock").clone();
        let mut sources = serde_json::Map::new();
        for (id, enabled) in &cfg.sources {
            let (state, count) = match id.as_str() {
                "claude" => (
                    if claude_error.is_some() {
                        "error"
                    } else {
                        "active"
                    },
                    sessions("claude"),
                ),
                "local_agent" => (
                    if opencode_error.is_some() {
                        "error"
                    } else {
                        "active"
                    },
                    sessions("opencode"),
                ),
                _ => ("unknown", 0),
            };
            sources.insert(
                id.clone(),
                serde_json::json!({
                    "state": if *enabled { state } else { "disabled" },
                    "sessions": count,
                }),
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

fn rejections(result: &BatchResult) -> Vec<String> {
    result
        .results
        .iter()
        .filter_map(|entry| {
            let status = entry.get("status")?.as_str()?;
            if matches!(status, "accepted" | "duplicate") {
                return None;
            }
            Some(
                entry
                    .get("id")
                    .and_then(|v| v.as_str())
                    .unwrap_or("?")
                    .to_string(),
            )
        })
        .collect()
}
