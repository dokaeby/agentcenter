//! 장기 실행 추적 — Python `_LocalRunTracker` 포팅.
//!
//! 세션별 running 지속 시작 시각(first-seen)을 추적·영속한다.
//!
//! `apply`는 현재 스캔 상태에 대해 running 계열 세션의 미관측 시 now를
//! 기록하고, 임계 초과 시 doing에 ` ⚠Nh+` 접미사를 붙여 카수를 반환한다.
//! running이 아닌 세션은 마크를 제거해 stale을 방지한다.
//!
//! 사라진 세션의 마크 제거(교차 소스 prune)는 `prune`으로 분리 —
//! Rust는 소스별 틱이 분리돼 있어 스캔 전체 seen 집합을 알 수 없다.
//!
//! 모든 파일 I/O는 best-effort — 실패해도 예외를 올리지 않는다.

use std::collections::{BTreeMap, HashSet};
#[cfg(test)]
use std::path::Path;
use std::path::PathBuf;

use ac_core::RunStatus;
use regex::Regex;

use crate::localdb::clip;
use crate::Snapshot;

pub const LONGRUN_HOURS_ENV: &str = "AGENTCENTER_LOCAL_LONG_RUNNING_HOURS";
const LONGRUN_DEFAULT_HOURS: f64 = 4.0;
/// stale 마크 상한 — 이보다 오래된 것은 로드 시 폐기(Python과 동일 30일).
const KEEP_SECONDS: f64 = 30.0 * 24.0 * 3600.0;

const DISABLED: [&str; 5] = ["off", "none", "0", "false", "-"];

/// ` ⚠Nh+` 접미사 — 동일 스냅샷 재사용 시 중복 부착 방지용 제거 패턴.
fn suffix_re() -> &'static Regex {
    static RE: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\s*⚠\d+h\+$").expect("valid regex"))
}

/// AGENTCENTER_LOCAL_LONG_RUNNING_HOURS → 초. off/0 이하이면 0(해제).
pub fn longrun_threshold_seconds() -> f64 {
    let raw = std::env::var(LONGRUN_HOURS_ENV).unwrap_or_default();
    let raw = raw.trim().to_lowercase();
    if DISABLED.contains(&raw.as_str()) {
        return 0.0;
    }
    let hours = if raw.is_empty() {
        LONGRUN_DEFAULT_HOURS
    } else {
        match raw.parse::<f64>() {
            Ok(v) => v,
            // Python은 warning 후 기본값 — ac-sources는 로깅 계층이 없어 조용히 폴백.
            Err(_) => LONGRUN_DEFAULT_HOURS,
        }
    };
    if hours > 0.0 {
        hours * 3600.0
    } else {
        0.0
    }
}

/// Python `_RUNNING_STATUSES = {"working","decision"}` 대응 —
/// working→Running, decision→WaitingInput/WaitingApproval.
fn is_running(status: RunStatus) -> bool {
    matches!(
        status,
        RunStatus::Running | RunStatus::WaitingInput | RunStatus::WaitingApproval
    )
}

pub struct LocalRunTracker {
    path: PathBuf,
    threshold: f64,
    /// "<source>:<session_key>" → running 지속 시작 epoch 초.
    marks: BTreeMap<String, f64>,
    dirty: bool,
}

impl LocalRunTracker {
    /// threshold<=0이면 추적 해제 — apply는 항상 0을 반환하는 no-op.
    pub fn new(path: impl Into<PathBuf>, threshold_seconds: f64) -> Self {
        let path = path.into();
        let mut tracker = Self {
            path,
            threshold: threshold_seconds,
            marks: BTreeMap::new(),
            dirty: false,
        };
        tracker.marks = tracker.load_marks();
        tracker
    }

    fn load_marks(&self) -> BTreeMap<String, f64> {
        let Ok(text) = std::fs::read_to_string(&self.path) else {
            return BTreeMap::new();
        };
        let Ok(data): Result<serde_json::Value, _> = serde_json::from_str(&text) else {
            return BTreeMap::new();
        };
        let Some(raw) = data.get("marks").and_then(|m| m.as_object()) else {
            return BTreeMap::new();
        };
        let cutoff = chrono::Utc::now().timestamp() as f64 - KEEP_SECONDS;
        raw.iter()
            .filter_map(|(k, v)| {
                let ts = v.as_f64().filter(|n| n.is_finite())?;
                (ts >= cutoff).then(|| (k.clone(), ts))
            })
            .collect()
    }

    /// 스캔 상태에 장기 실행 마킹 — 임계 초과 세션 수를 반환한다.
    /// doing 접미사(` ⚠Nh+`)를 스냅샷에 직접 붙인다(멱등 — 재호출 안전).
    pub fn apply(&mut self, source: &str, snaps: &mut [Snapshot], now: f64) -> usize {
        if self.threshold <= 0.0 {
            return 0;
        }
        let mut count = 0;
        for snap in snaps.iter_mut() {
            let key = format!("{source}:{}", snap.session_key);
            if !is_running(snap.status) {
                if self.marks.remove(&key).is_some() {
                    self.dirty = true;
                }
                continue;
            }
            let Some(&since) = self.marks.get(&key) else {
                self.marks.insert(key, now);
                self.dirty = true;
                continue;
            };
            let elapsed = now - since;
            if elapsed < self.threshold {
                continue;
            }
            let hours = (elapsed / 3600.0).floor().max(1.0) as u64;
            let suffix = format!(" ⚠{hours}h+");
            // doing 상한(80) 안에 접미사가 잘리지 않게 본문을 먼저 자른다.
            let base = suffix_re().replace(&snap.doing, "");
            let body = clip(
                &base,
                (80usize.saturating_sub(suffix.chars().count())).max(1),
            );
            snap.doing = if body.is_empty() {
                suffix.trim().to_string()
            } else {
                format!("{body}{suffix}")
            };
            count += 1;
        }
        if self.dirty {
            self.save();
        }
        count
    }

    /// 현재 스캔에 없는 세션("<source>:<key>")의 마크는 stale — 제거한다.
    /// tick_host가 전체 활성 키 집합으로 호출한다.
    pub fn prune(&mut self, live_keys: &HashSet<String>) {
        if self.threshold <= 0.0 {
            return;
        }
        let before = self.marks.len();
        self.marks.retain(|k, _| live_keys.contains(k));
        if self.marks.len() != before {
            self.dirty = true;
            self.save();
        }
    }

    /// live_keys 중 임계 초과 running 세션 수 — host doing의 `⚠N long-run`.
    pub fn long_run_count(&self, live_keys: &HashSet<String>, now: f64) -> usize {
        if self.threshold <= 0.0 {
            return 0;
        }
        self.marks
            .iter()
            .filter(|(k, since)| live_keys.contains(*k) && now - **since >= self.threshold)
            .count()
    }

    /// tmp+rename 원자적 저장 — ac-state의 atomic save와 동일 패턴.
    fn save(&mut self) {
        let Some(dir) = self.path.parent() else {
            return;
        };
        if std::fs::create_dir_all(dir).is_err() {
            return;
        }
        let tmp = self.path.with_file_name(format!(
            "{}.{}.tmp",
            self.path.file_name().unwrap_or_default().to_string_lossy(),
            std::process::id()
        ));
        let body = serde_json::json!({"version": 1, "marks": self.marks});
        if std::fs::write(&tmp, body.to_string()).is_ok()
            && std::fs::rename(&tmp, &self.path).is_ok()
        {
            self.dirty = false;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ac_core::RunStatus;

    fn snap(key: &str, status: RunStatus, doing: &str) -> Snapshot {
        Snapshot {
            session_key: key.into(),
            status,
            doing: doing.into(),
            ..Default::default()
        }
    }

    fn tracker(dir: &Path, threshold: f64) -> LocalRunTracker {
        LocalRunTracker::new(dir.join("run_marks.json"), threshold)
    }

    /// KEEP_SECONDS(30일) 필터를 통과하는 현재 epoch — 실시간 기준 상대 오프셋 사용.
    fn t0() -> f64 {
        chrono::Utc::now().timestamp() as f64
    }

    #[test]
    fn marks_first_seen_then_counts_after_threshold() {
        let dir = tempfile::tempdir().unwrap();
        let mut tr = tracker(dir.path(), 10.0);
        let mut snaps = vec![snap("s1", RunStatus::Running, "working")];
        // 첫 관측 — 마크만 기록, 접미사 없음.
        assert_eq!(tr.apply("opencode", &mut snaps, 1000.0), 0);
        assert_eq!(snaps[0].doing, "working");
        // 임계 전 — 여전히 0.
        assert_eq!(tr.apply("opencode", &mut snaps, 1005.0), 0);
        // 임계 도과 — ⚠1h+? threshold=10s → elapsed 11s → hours=max(1,0)=1 → "⚠1h+"
        assert_eq!(tr.apply("opencode", &mut snaps, 1011.0), 1);
        assert!(snaps[0].doing.ends_with("⚠1h+"));
        assert!(snaps[0].doing.starts_with("working"));
    }

    #[test]
    fn suffix_is_idempotent_and_body_clipped() {
        let dir = tempfile::tempdir().unwrap();
        let mut tr = tracker(dir.path(), 1.0);
        let long_doing = "x".repeat(100);
        let mut snaps = vec![snap("s1", RunStatus::Running, &long_doing)];
        tr.apply("opencode", &mut snaps, 0.0);
        tr.apply("opencode", &mut snaps, 10.0);
        let first = snaps[0].doing.clone();
        assert!(first.ends_with("⚠1h+"));
        assert!(first.chars().count() <= 80);
        // 재적용 — 접미사 중복 없이 동일 결과.
        tr.apply("opencode", &mut snaps, 20.0);
        assert_eq!(snaps[0].doing, first);
    }

    #[test]
    fn non_running_status_clears_mark() {
        let dir = tempfile::tempdir().unwrap();
        let mut tr = tracker(dir.path(), 1.0);
        let mut snaps = vec![snap("s1", RunStatus::Running, "w")];
        tr.apply("opencode", &mut snaps, 0.0);
        snaps[0].status = RunStatus::Idle;
        assert_eq!(tr.apply("opencode", &mut snaps, 5.0), 0);
        // idle로 마크가 지워졌으므로 다시 running이 돼도 첫 관측부터.
        snaps[0].status = RunStatus::Running;
        assert_eq!(tr.apply("opencode", &mut snaps, 6.0), 0);
        assert_eq!(snaps[0].doing, "w");
    }

    #[test]
    fn prune_removes_vanished_keys() {
        let dir = tempfile::tempdir().unwrap();
        let mut tr = tracker(dir.path(), 1.0);
        let mut snaps = vec![
            snap("s1", RunStatus::Running, "a"),
            snap("s2", RunStatus::Running, "b"),
        ];
        tr.apply("opencode", &mut snaps, t0());
        let both: HashSet<String> = ["opencode:s1".to_string(), "opencode:s2".to_string()]
            .into_iter()
            .collect();
        // 둘 다 임계(1s) 경과 — prune 전에는 2개.
        assert_eq!(tr.long_run_count(&both, t0() + 10.0), 2);
        let live: HashSet<String> = ["opencode:s1".to_string()].into_iter().collect();
        tr.prune(&live);
        // s2 마크 제거 — live={s1} 기준 1개만.
        assert_eq!(tr.long_run_count(&live, t0() + 10.0), 1);
    }

    #[test]
    fn disabled_threshold_is_noop() {
        let dir = tempfile::tempdir().unwrap();
        let mut tr = tracker(dir.path(), 0.0);
        let mut snaps = vec![snap("s1", RunStatus::Running, "w")];
        assert_eq!(tr.apply("opencode", &mut snaps, 0.0), 0);
        assert_eq!(snaps[0].doing, "w");
    }

    #[test]
    fn marks_persist_across_instances() {
        let dir = tempfile::tempdir().unwrap();
        {
            let mut tr = tracker(dir.path(), 10.0);
            let mut snaps = vec![snap("s1", RunStatus::Running, "w")];
            tr.apply("opencode", &mut snaps, t0());
        }
        let mut tr2 = tracker(dir.path(), 10.0);
        let mut snaps = vec![snap("s1", RunStatus::Running, "w")];
        // 재기동 후에도 첫 관측 시각(t0)이 유지 — 11초 후면 장기 실행.
        assert_eq!(tr2.apply("opencode", &mut snaps, t0() + 11.0), 1);
    }

    #[test]
    fn env_threshold_parsing() {
        // 기본값 4h — env 오염 방지를 위해 변수를 명시적으로 지운다.
        std::env::remove_var(LONGRUN_HOURS_ENV);
        assert_eq!(longrun_threshold_seconds(), LONGRUN_DEFAULT_HOURS * 3600.0);
        std::env::set_var(LONGRUN_HOURS_ENV, "2.5");
        assert_eq!(longrun_threshold_seconds(), 9000.0);
        std::env::set_var(LONGRUN_HOURS_ENV, "off");
        assert_eq!(longrun_threshold_seconds(), 0.0);
        std::env::set_var(LONGRUN_HOURS_ENV, "0");
        assert_eq!(longrun_threshold_seconds(), 0.0);
        std::env::set_var(LONGRUN_HOURS_ENV, "bogus");
        assert_eq!(longrun_threshold_seconds(), LONGRUN_DEFAULT_HOURS * 3600.0);
        std::env::remove_var(LONGRUN_HOURS_ENV);
    }
}
