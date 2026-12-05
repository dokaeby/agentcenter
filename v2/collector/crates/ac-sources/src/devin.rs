//! Devin CLI 세션 소스 — `~/.local/share/devin/cli` 스캔.
//!
//! Python `connector/devin_collector.py::scan_devin` 포팅:
//! `transcripts/*.json`(ATIF steps) + `session_locks/<stem>.lock` +
//! `sessions.db`(읽기 전용) + `subagent_heads` 가상 세션.
//!
//! Devin 세션은 재개 가능 — 종결 상태를 emit하지 않고 running/waiting_input/idle만 쓴다.

use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::time::UNIX_EPOCH;

use ac_core::RunStatus;
use chrono::{TimeZone, Utc};
use rusqlite::{types::Value as SqlValue, Connection, OpenFlags};
use serde_json::Value;

use crate::claude::{redact_secrets, Snapshot};

pub const DEVIN_PREFIX: &str = "devin-";
pub const DEVIN_CLIENT: &str = "devin";
pub const DEVIN_PROVIDER: &str = "cognition";

const ENDED_SECONDS: f64 = 600.0;
const SUBAGENT_BUSY_SECONDS: f64 = 180.0;
const IDLE_SECONDS: f64 = 45.0;
const MAX_TRANSCRIPT_BYTES: u64 = 32 * 1024 * 1024;
const MAX_SESSIONS: usize = 50;
const DECISION_TOOLS: [&str; 2] = ["ask_user_question", "request_user_input"];

fn clip(text: &str, limit: usize) -> String {
    // Python _clip: redact → whitespace collapse → limit → trim.
    redact_secrets(text)
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(limit)
        .collect::<String>()
        .trim()
        .to_string()
}

fn mtime(path: &Path) -> f64 {
    path.metadata()
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn iso(ts: f64) -> Option<chrono::DateTime<Utc>> {
    if ts <= 0.0 {
        return None;
    }
    let secs = ts.trunc() as i64;
    let nanos = (ts.fract() * 1e9) as u32;
    Utc.timestamp_opt(secs, nanos).single()
}

fn alive(m: f64, now: f64) -> bool {
    m > 0.0 && (now - m) <= ENDED_SECONDS
}

/// working|decision|rest → 서버 run status (collector_common 매핑).
fn base_status(m: f64, now: f64) -> RunStatus {
    if (now - m) < IDLE_SECONDS {
        RunStatus::Running
    } else {
        RunStatus::Idle
    }
}

fn is_decision_tool(name: &str) -> bool {
    let leaf = name.rsplit('.').next().unwrap_or(name).to_lowercase();
    DECISION_TOOLS.contains(&leaf.as_str())
}

fn usage_int(value: Option<&Value>) -> Option<i64> {
    value.and_then(Value::as_i64).filter(|v| *v >= 0)
}

struct StepScan {
    title: String,
    doing: String,
    pending_tool: String,
    decision: bool,
    model: String,
    tokens_in: Option<i64>,
    tokens_out: Option<i64>,
    requests: Option<i64>,
    tool_calls: Option<i64>,
}

/// ATIF steps → title/doing/model/토큰 집계. metrics는 step별 비누적이라 합산한다.
fn devin_step_scan(steps: &[Value]) -> StepScan {
    let (mut title, mut doing, mut pending_tool, mut model) =
        (String::new(), String::new(), String::new(), String::new());
    let (mut tin, mut tout, mut requests, mut tool_calls, mut saw_metrics) =
        (0i64, 0i64, 0i64, 0i64, false);

    for s in steps {
        if !s.is_object() {
            continue;
        }
        let src = s.get("source").and_then(Value::as_str).unwrap_or("");
        let msg = s.get("message").and_then(Value::as_str).unwrap_or("");
        if src == "user" && title.is_empty() {
            title = clip(msg, 60);
        }
        if src != "agent" {
            continue;
        }
        if let Some(mn) = s.get("model_name").and_then(Value::as_str) {
            if !mn.is_empty() {
                model = mn.to_string();
            }
        }
        if let Some(mt) = s.get("metrics").and_then(Value::as_object) {
            saw_metrics = true;
            requests += 1;
            tin += usage_int(mt.get("prompt_tokens")).unwrap_or(0);
            tout += usage_int(mt.get("completion_tokens")).unwrap_or(0);
        }
        let calls = s.get("tool_calls").and_then(Value::as_array);
        let observation = s.get("observation");
        let has_result = observation.is_some_and(|o| {
            !(o.is_null()
                || o.as_str().is_some_and(|t| t.is_empty())
                || o.as_object().is_some_and(|m| m.is_empty())
                || o.as_array().is_some_and(|a| a.is_empty()))
        });
        if calls.is_some_and(|c| !c.is_empty()) && !has_result {
            let fns: Vec<String> = calls
                .unwrap()
                .iter()
                .filter_map(|c| {
                    c.get("function_name")
                        .and_then(Value::as_str)
                        .map(str::to_string)
                })
                .collect();
            pending_tool = fns
                .iter()
                .find(|f| is_decision_tool(f))
                .cloned()
                .or_else(|| fns.first().cloned())
                .unwrap_or_else(|| "tool".into());
        } else {
            pending_tool.clear();
        }
        if let Some(calls) = calls {
            tool_calls += calls.len() as i64;
        }
        let clipped = clip(msg, 80);
        if !clipped.is_empty() {
            doing = clipped;
        }
    }

    StepScan {
        title,
        doing,
        decision: is_decision_tool(&pending_tool),
        pending_tool,
        model,
        tokens_in: saw_metrics.then_some(tin),
        tokens_out: saw_metrics.then_some(tout),
        requests: saw_metrics.then_some(requests),
        tool_calls: (tool_calls > 0).then_some(tool_calls),
    }
}

/// sessions.db 활성 세션의 transcript로 model/토큰/제목을 보강 (빈 필드만).
fn transcript_enrich(path: &Path, snap: &mut Snapshot) {
    let Ok(meta) = path.metadata() else { return };
    if !path.is_file() || meta.len() > MAX_TRANSCRIPT_BYTES {
        return;
    }
    let Ok(text) = fs::read_to_string(path) else {
        return;
    };
    let Ok(data) = serde_json::from_str::<Value>(&text) else {
        return;
    };
    let Some(steps) = data.get("steps").and_then(Value::as_array) else {
        return;
    };
    let scan = devin_step_scan(steps);
    if snap.tokens_in.is_none() && scan.tokens_in.is_some() {
        snap.tokens_in = scan.tokens_in;
        snap.tokens_out = scan.tokens_out;
        snap.requests = scan.requests;
    }
    if snap.model.is_empty() && !scan.model.is_empty() {
        snap.model = scan.model;
    }
    if snap.tool_calls.is_none() {
        snap.tool_calls = scan.tool_calls;
    }
    if snap.title.is_empty() {
        snap.title = scan.title;
    }
    if snap.doing.is_empty() {
        snap.doing = scan.doing;
    }
}

fn sql_f64(value: SqlValue) -> f64 {
    match value {
        SqlValue::Real(f) => f,
        SqlValue::Integer(i) => i as f64,
        SqlValue::Text(s) => s.parse::<f64>().unwrap_or(0.0),
        _ => 0.0,
    }
}

fn table_exists(conn: &Connection, table: &str) -> bool {
    conn.query_row(
        "select count(*) from sqlite_master where type='table' and name=?",
        [table],
        |row| row.get::<_, i64>(0),
    )
    .map(|n| n > 0)
    .unwrap_or(false)
}

fn columns(conn: &Connection, table: &str) -> Vec<String> {
    let mut stmt = match conn.prepare(&format!("PRAGMA table_info({table})")) {
        Ok(s) => s,
        Err(_) => return Vec::new(),
    };
    stmt.query_map([], |row| row.get::<_, String>(1))
        .map(|rows| rows.flatten().collect())
        .unwrap_or_default()
}

/// subagent_heads → session_id → {agent_id: title} (message_nodes spawn 결과 +
/// tool_call_state.rawInput.title 조인). 테이블이 없는 구버전 DB는 빈 맵.
fn subagent_titles(
    conn: &Connection,
    session_ids: &[String],
) -> HashMap<String, HashMap<String, String>> {
    let mut out: HashMap<String, HashMap<String, String>> = HashMap::new();
    if session_ids.is_empty() || !table_exists(conn, "message_nodes") {
        return out;
    }
    let sids: Vec<String> = {
        let mut seen = std::collections::HashSet::new();
        session_ids
            .iter()
            .filter(|s| seen.insert((*s).clone()))
            .take(500)
            .cloned()
            .collect()
    };
    if sids.is_empty() {
        return out;
    }
    let ph = sids.iter().map(|_| "?").collect::<Vec<_>>().join(",");
    let sql = format!(
        "SELECT session_id, chat_message FROM message_nodes \
         WHERE session_id IN ({ph}) \
         AND chat_message LIKE '%subagent started with agent_id=%' LIMIT 2000"
    );
    let mut stmt = match conn.prepare(&sql) {
        Ok(s) => s,
        Err(_) => return out,
    };
    let params: Vec<&dyn rusqlite::ToSql> =
        sids.iter().map(|s| s as &dyn rusqlite::ToSql).collect();
    let rows = stmt.query_map(params.as_slice(), |row| {
        Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
    });
    let Ok(rows) = rows else { return out };

    let agent_re = regex::Regex::new(r"subagent started with agent_id=([0-9a-f]{8})").unwrap();
    let call_re = regex::Regex::new(r#""tool_call_id"\s*:\s*"(call_[^"]+)""#).unwrap();
    let mut pending: Vec<(String, String, String)> = Vec::new(); // (sid, agent_id, call_id)
    for row in rows.flatten() {
        let (sid, msg) = row;
        let (Some(a), Some(c)) = (agent_re.captures(&msg), call_re.captures(&msg)) else {
            continue;
        };
        pending.push((
            sid,
            a.get(1).unwrap().as_str().to_string(),
            c.get(1).unwrap().as_str().to_string(),
        ));
    }
    if pending.is_empty() || !table_exists(conn, "tool_call_state") {
        return out;
    }
    let pair_sids: Vec<String> = {
        let mut seen = std::collections::HashSet::new();
        pending
            .iter()
            .map(|(s, _, _)| s.clone())
            .filter(|s| seen.insert(s.clone()))
            .collect()
    };
    let call_ids: Vec<String> = {
        let mut seen = std::collections::HashSet::new();
        pending
            .iter()
            .map(|(_, _, c)| c.clone())
            .filter(|c| seen.insert(c.clone()))
            .collect()
    };
    let ph_s = pair_sids.iter().map(|_| "?").collect::<Vec<_>>().join(",");
    let ph_c = call_ids.iter().map(|_| "?").collect::<Vec<_>>().join(",");
    let sql = format!(
        "SELECT session_id, tool_call_id, tool_call_json FROM tool_call_state \
         WHERE session_id IN ({ph_s}) AND tool_call_id IN ({ph_c}) LIMIT 2000"
    );
    let mut params: Vec<&dyn rusqlite::ToSql> = Vec::new();
    params.extend(pair_sids.iter().map(|s| s as &dyn rusqlite::ToSql));
    params.extend(call_ids.iter().map(|c| c as &dyn rusqlite::ToSql));
    let mut lookup: HashMap<(String, String), String> = HashMap::new();
    if let Ok(mut stmt) = conn.prepare(&sql) {
        if let Ok(rows) = stmt.query_map(params.as_slice(), |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, String>(1)?,
                row.get::<_, String>(2)?,
            ))
        }) {
            for row in rows.flatten() {
                lookup.insert((row.0, row.1), row.2);
            }
        }
    }
    for (sid, agent_id, call_id) in pending {
        let mut title = String::new();
        if let Some(raw) = lookup.get(&(sid.clone(), call_id)) {
            if let Ok(tj) = serde_json::from_str::<Value>(raw) {
                if let Some(t) = tj
                    .get("rawInput")
                    .and_then(|r| r.get("title"))
                    .and_then(Value::as_str)
                {
                    title = t.to_string();
                }
            }
        }
        out.entry(sid)
            .or_default()
            .insert(agent_id, clip(&title, 60));
    }
    out
}

/// root = `~/.local/share/devin/cli`. `now`는 epoch 초.
pub fn scan_devin(root: &Path, now: f64) -> Vec<Snapshot> {
    let mut states: Vec<Snapshot> = Vec::new();
    let tdir = root.join("transcripts");
    let ldir = root.join("session_locks");
    let mut mtimes: HashMap<String, f64> = HashMap::new();
    if tdir.is_dir() {
        let lock_supported = ldir.is_dir();
        if let Ok(entries) = fs::read_dir(&tdir) {
            for entry in entries.flatten() {
                let path = entry.path();
                if path.extension().and_then(|e| e.to_str()) != Some("json") {
                    continue;
                }
                let m = mtime(&path);
                if !alive(m, now) {
                    continue;
                }
                let stem = path
                    .file_stem()
                    .and_then(|s| s.to_str())
                    .unwrap_or("")
                    .to_string();
                if stem.is_empty() {
                    continue;
                }
                // lock 미지원 버전은 transcript를 ended로 수렴 — 수집하지 않는다.
                if !lock_supported || !ldir.join(format!("{stem}.lock")).exists() {
                    continue;
                }
                let Ok(meta) = path.metadata() else { continue };
                if meta.len() > MAX_TRANSCRIPT_BYTES {
                    continue;
                }
                let Ok(text) = fs::read_to_string(&path) else {
                    continue;
                };
                let Ok(data) = serde_json::from_str::<Value>(&text) else {
                    continue;
                };
                let Some(steps) = data.get("steps").and_then(Value::as_array) else {
                    continue;
                };
                mtimes.insert(stem.clone(), m);
                let scan = devin_step_scan(steps);
                let status = if scan.decision {
                    RunStatus::WaitingInput
                } else {
                    base_status(m, now)
                };
                states.push(Snapshot {
                    session_key: stem,
                    title: scan.title,
                    status,
                    doing: if scan.doing.is_empty() {
                        scan.pending_tool
                    } else {
                        scan.doing
                    },
                    model: scan.model,
                    provider: Some(DEVIN_PROVIDER.into()),
                    tokens_in: scan.tokens_in,
                    tokens_out: scan.tokens_out,
                    requests: scan.requests,
                    tool_calls: scan.tool_calls,
                    event_at: iso(m),
                    path: path.clone(),
                    ..Default::default()
                });
            }
        }
    }

    // sessions.db — transcript 없이도 최근 활동 세션을 잡고 메타를 채운다.
    let db_path = root.join("sessions.db");
    let mut by_key: HashMap<String, usize> = HashMap::new();
    for (i, s) in states.iter().enumerate() {
        by_key.insert(s.session_key.clone(), i);
    }
    let mut sub_heads: Vec<(String, String, f64)> = Vec::new(); // (sid, agent_id, upd)
    let mut titles: HashMap<String, HashMap<String, String>> = HashMap::new();
    if db_path.is_file() {
        if let Ok(conn) = Connection::open_with_flags(&db_path, OpenFlags::SQLITE_OPEN_READ_ONLY) {
            if table_exists(&conn, "sessions") {
                let cols = columns(&conn, "sessions");
                let has_model = cols.iter().any(|c| c == "model");
                let model_col = if has_model { "model" } else { "NULL" };
                let sql = format!(
                    "SELECT id, title, working_directory, last_activity_at, {model_col} \
                     FROM sessions WHERE hidden = 0 \
                     ORDER BY last_activity_at DESC LIMIT {MAX_SESSIONS}"
                );
                if let Ok(mut stmt) = conn.prepare(&sql) {
                    if let Ok(rows) = stmt.query_map([], |row| {
                        Ok((
                            row.get::<_, Option<String>>(0)?,
                            row.get::<_, Option<String>>(1)?,
                            row.get::<_, Option<String>>(2)?,
                            row.get::<_, SqlValue>(3)?,
                            row.get::<_, Option<String>>(4)?,
                        ))
                    }) {
                        for row in rows.flatten() {
                            let (sid, title, wd, act_v, db_model) = row;
                            let Some(sid) = sid.filter(|s| !s.is_empty()) else {
                                continue;
                            };
                            let act = sql_f64(act_v);
                            if act <= 0.0 || (now - act) > ENDED_SECONDS {
                                continue;
                            }
                            let project = wd
                                .as_deref()
                                .filter(|w| !w.is_empty())
                                .and_then(|w| Path::new(w).file_name())
                                .and_then(|n| n.to_str())
                                .unwrap_or("")
                                .to_string();
                            match by_key.get(&sid).copied() {
                                Some(i) => {
                                    let st = &mut states[i];
                                    if st.project.is_empty() {
                                        st.project = project;
                                    }
                                    if st.title.is_empty() {
                                        if let Some(t) = title.as_deref() {
                                            st.title = clip(t, 60);
                                        }
                                    }
                                    if st.model.is_empty() {
                                        if let Some(m) = db_model.as_deref() {
                                            st.model = m.to_string();
                                        }
                                    }
                                    // db 활동 시각이 transcript mtime보다 최신이면 recency를 끌어올린다.
                                    if act > *mtimes.get(&sid).unwrap_or(&0.0) {
                                        mtimes.insert(sid.clone(), act);
                                        if st.status != RunStatus::WaitingInput {
                                            st.status = base_status(act, now);
                                        }
                                        st.event_at = iso(act);
                                    }
                                    if st.tokens_in.is_none() || st.model.is_empty() {
                                        transcript_enrich(&tdir.join(format!("{sid}.json")), st);
                                    }
                                }
                                None => {
                                    let mut st = Snapshot {
                                        session_key: sid.clone(),
                                        project,
                                        title: title
                                            .as_deref()
                                            .map(|t| clip(t, 60))
                                            .unwrap_or_default(),
                                        status: base_status(act, now),
                                        event_at: iso(act),
                                        provider: Some(DEVIN_PROVIDER.into()),
                                        path: db_path.clone(),
                                        model: db_model.unwrap_or_default(),
                                        ..Default::default()
                                    };
                                    transcript_enrich(&tdir.join(format!("{sid}.json")), &mut st);
                                    by_key.insert(sid.clone(), states.len());
                                    states.push(st);
                                }
                            }
                        }
                    }
                }
            }
            if table_exists(&conn, "subagent_heads") {
                if let Ok(mut stmt) =
                    conn.prepare("SELECT session_id, agent_id, updated_at FROM subagent_heads")
                {
                    if let Ok(rows) = stmt.query_map([], |row| {
                        Ok((
                            row.get::<_, Option<String>>(0)?,
                            row.get::<_, Option<String>>(1)?,
                            row.get::<_, SqlValue>(2)?,
                        ))
                    }) {
                        for row in rows.flatten() {
                            let (sid, agent, upd) = row;
                            let (Some(sid), Some(agent)) = (sid, agent) else {
                                continue;
                            };
                            if sid.is_empty() || agent.is_empty() {
                                continue;
                            }
                            let upd_f = sql_f64(upd);
                            if upd_f <= 0.0 || (now - upd_f) > ENDED_SECONDS {
                                continue;
                            }
                            sub_heads.push((sid, agent, upd_f));
                        }
                    }
                }
            }
            let head_sids: Vec<String> = {
                let mut seen = std::collections::HashSet::new();
                sub_heads
                    .iter()
                    .map(|(s, _, _)| s.clone())
                    .filter(|s| seen.insert(s.clone()))
                    .collect()
            };
            titles = subagent_titles(&conn, &head_sids);
        }
    }

    // subagent_heads — 백그라운드 서브에이전트를 가상 세션으로 노출하고,
    // 활동 중인 서브에이전트가 있으면 부모를 working으로 승격한다.
    let mut active_by_parent: HashMap<String, usize> = HashMap::new();
    let mut emitted: std::collections::HashSet<String> = std::collections::HashSet::new();
    for (sid, agent_id, upd) in &sub_heads {
        let Some(&parent_idx) = by_key.get(sid) else {
            continue;
        };
        let busy = (now - upd) <= SUBAGENT_BUSY_SECONDS;
        if busy {
            *active_by_parent.entry(sid.clone()).or_insert(0) += 1;
        }
        let vkey = format!("{sid}:sub:{agent_id}");
        if !emitted.insert(vkey.clone()) {
            continue;
        }
        let project = states[parent_idx].project.clone();
        let title = titles
            .get(sid)
            .and_then(|m| m.get(agent_id))
            .filter(|t| !t.is_empty())
            .cloned()
            .unwrap_or_else(|| format!("subagent {agent_id}"));
        states.push(Snapshot {
            session_key: vkey,
            project,
            title,
            status: if busy {
                RunStatus::Running
            } else {
                RunStatus::Idle
            },
            event_at: iso(*upd),
            provider: Some(DEVIN_PROVIDER.into()),
            path: db_path.clone(),
            ..Default::default()
        });
    }
    for (sid, n) in active_by_parent {
        if let Some(&idx) = by_key.get(&sid) {
            let parent = &mut states[idx];
            if parent.status == RunStatus::Idle {
                parent.status = RunStatus::Running;
                let suffix = format!("sub×{n}");
                parent.doing = if parent.doing.is_empty() {
                    suffix
                } else {
                    clip(&format!("{} · {suffix}", parent.doing), 80)
                };
            }
        }
    }

    if states.len() > MAX_SESSIONS {
        states.sort_by(|a, b| {
            b.event_at
                .unwrap_or_else(|| Utc.timestamp_opt(0, 0).unwrap())
                .cmp(
                    &a.event_at
                        .unwrap_or_else(|| Utc.timestamp_opt(0, 0).unwrap()),
                )
        });
        states.truncate(MAX_SESSIONS);
    }
    states
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::io::Write;
    use std::time::SystemTime;

    fn now() -> f64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs_f64()
    }

    fn write_transcript(dir: &Path, stem: &str, steps: Value) {
        fs::create_dir_all(dir.join("transcripts")).unwrap();
        fs::create_dir_all(dir.join("session_locks")).unwrap();
        let mut f = fs::File::create(dir.join("transcripts").join(format!("{stem}.json"))).unwrap();
        write!(f, "{}", json!({"steps": steps})).unwrap();
        fs::write(dir.join("session_locks").join(format!("{stem}.lock")), "").unwrap();
    }

    #[test]
    fn transcript_with_lock_and_decision_tool_is_waiting_input() {
        let dir = tempfile::tempdir().unwrap();
        write_transcript(
            dir.path(),
            "sess-1",
            json!([
                {"source":"user","message":"fix the bug"},
                {"source":"agent","model_name":"devin-1","metrics":{"prompt_tokens":10,"completion_tokens":5},
                 "message":"checking","tool_calls":[{"function_name":"ask_user_question"}]},
            ]),
        );
        let snaps = scan_devin(dir.path(), now());
        assert_eq!(snaps.len(), 1);
        let s = &snaps[0];
        assert_eq!(s.session_key, "sess-1");
        assert_eq!(s.title, "fix the bug");
        assert_eq!(s.status, RunStatus::WaitingInput);
        assert_eq!(s.model, "devin-1");
        assert_eq!(s.tokens_in, Some(10));
        assert_eq!(s.tokens_out, Some(5));
        assert_eq!(s.requests, Some(1));
        assert_eq!(s.provider.as_deref(), Some("cognition"));
    }

    #[test]
    fn transcript_without_lock_is_ended_and_skipped() {
        let dir = tempfile::tempdir().unwrap();
        write_transcript(dir.path(), "sess-1", json!([]));
        fs::remove_file(dir.path().join("session_locks/sess-1.lock")).unwrap();
        assert!(scan_devin(dir.path(), now()).is_empty());
    }

    #[test]
    fn missing_locks_dir_treats_transcripts_as_ended() {
        let dir = tempfile::tempdir().unwrap();
        fs::create_dir_all(dir.path().join("transcripts")).unwrap();
        fs::write(
            dir.path().join("transcripts/s.json"),
            r#"{"steps":[{"source":"user","message":"hi"}]}"#,
        )
        .unwrap();
        assert!(scan_devin(dir.path(), now()).is_empty());
    }

    #[test]
    fn sessions_db_row_without_transcript_is_scanned() {
        let dir = tempfile::tempdir().unwrap();
        let db = dir.path().join("sessions.db");
        let conn = Connection::open(&db).unwrap();
        conn.execute_batch(
            "create table sessions(id text, title text, working_directory text, \
             last_activity_at real, model text, hidden integer);",
        )
        .unwrap();
        conn.execute(
            "insert into sessions values('sess-db','db title','/tmp/proj',?, 'gpt-x',0)",
            [now()],
        )
        .unwrap();
        drop(conn);
        let snaps = scan_devin(dir.path(), now());
        assert_eq!(snaps.len(), 1);
        assert_eq!(snaps[0].session_key, "sess-db");
        assert_eq!(snaps[0].project, "proj");
        assert_eq!(snaps[0].title, "db title");
        assert_eq!(snaps[0].model, "gpt-x");
        assert_eq!(snaps[0].status, RunStatus::Running);
    }

    #[test]
    fn stale_sessions_db_row_is_skipped() {
        let dir = tempfile::tempdir().unwrap();
        let db = dir.path().join("sessions.db");
        let conn = Connection::open(&db).unwrap();
        conn.execute_batch(
            "create table sessions(id text, title text, working_directory text, \
             last_activity_at real, hidden integer);",
        )
        .unwrap();
        conn.execute(
            "insert into sessions values('old','t','/tmp',?,0)",
            [now() - 3600.0],
        )
        .unwrap();
        drop(conn);
        assert!(scan_devin(dir.path(), now()).is_empty());
    }

    #[test]
    fn step_scan_aggregates_metrics_and_pending_tool() {
        let steps = json!([
            {"source":"agent","metrics":{"prompt_tokens":3,"completion_tokens":1},
             "message":"first","tool_calls":[{"function_name":"Bash"}]},
            {"source":"agent","metrics":{"prompt_tokens":4,"completion_tokens":2},
             "message":"second","observation":{"ok":true}},
        ]);
        let scan = devin_step_scan(steps.as_array().unwrap());
        assert_eq!(scan.tokens_in, Some(7));
        assert_eq!(scan.requests, Some(2));
        assert_eq!(scan.tool_calls, Some(1));
        assert_eq!(scan.doing, "second");
        assert!(!scan.decision);
    }

    #[test]
    fn is_decision_tool_matches_last_segment_case_insensitive() {
        // Python: name.rsplit(".",1)[-1].lower() ∈ {ask_user_question, request_user_input}
        assert!(is_decision_tool("mcp.ask_user_question"));
        assert!(is_decision_tool("Request_User_Input"));
        assert!(!is_decision_tool("bash"));
        // camelCase/언더스코어 없는 이름은 Python과 마찬가지로 미매칭.
        assert!(!is_decision_tool("AskUserQuestion"));
    }

    /// 실제 devin CLI transcript에서 추출한 fixture — 스키마/필드명이 실데이터와 동일.
    const REAL_TRANSCRIPT: &str = include_str!("../tests/fixtures/devin_transcript_sample.json");

    /// 실데이터 fixture의 step 스캔 — title/model/토큰 합계가 실측값과 일치해야 한다.
    #[test]
    fn real_transcript_fixture_step_scan_matches_observed_values() {
        let data: Value = serde_json::from_str(REAL_TRANSCRIPT).unwrap();
        let steps = data.get("steps").and_then(Value::as_array).unwrap();
        let scan = devin_step_scan(steps);
        assert_eq!(
            scan.title,
            "/docs/localcenter의 문서를 참고해서 잘 구현되었는지 적대적 리뷰해"
        );
        assert_eq!(scan.model, "swe-2-flash-medium");
        assert_eq!(scan.tokens_in, Some(905771));
        assert_eq!(scan.tokens_out, Some(6172));
        assert_eq!(scan.requests, Some(5));
        assert_eq!(scan.tool_calls, Some(8));
        assert!(scan.doing.contains("ecc:blueprint"));
        assert!(!scan.decision);
    }

    /// fixture transcript + 실제 sessions.db 스키마를 조합해 live 세션으로 스캔.
    #[test]
    fn real_fixture_with_live_db_schema_scans_as_running_session() {
        let dir = tempfile::tempdir().unwrap();
        write_transcript_raw(dir.path(), "fixture-session", REAL_TRANSCRIPT);
        let db = dir.path().join("sessions.db");
        let conn = Connection::open(&db).unwrap();
        // 실제 ~/.local/share/devin/cli/sessions.db의 CREATE TABLE 그대로.
        conn.execute_batch(
            "CREATE TABLE sessions (
              id TEXT PRIMARY KEY,
              working_directory TEXT NOT NULL,
              backend_type TEXT NOT NULL,
              model TEXT NOT NULL,
              agent_mode TEXT NOT NULL,
              created_at INTEGER NOT NULL,
              last_activity_at INTEGER NOT NULL, title TEXT,
              main_chain_id INTEGER, shell_last_seen_index INTEGER DEFAULT 0,
              cogs_json TEXT, workspace_dirs TEXT,
              hidden INTEGER NOT NULL DEFAULT 0, metadata TEXT);
             CREATE TABLE subagent_heads (
                session_id    TEXT    NOT NULL,
                agent_id      TEXT    NOT NULL,
                chain_node_id INTEGER NOT NULL,
                updated_at    INTEGER NOT NULL,
                PRIMARY KEY (session_id, agent_id));",
        )
        .unwrap();
        conn.execute(
            "INSERT INTO sessions (id, working_directory, backend_type, model, \
             agent_mode, created_at, last_activity_at, title, hidden) \
             VALUES ('fixture-session','/tmp/fixture-project','cli','', \
             'normal',?,?,'',0)",
            [now() as i64 - 60, now() as i64],
        )
        .unwrap();
        drop(conn);

        let snaps = scan_devin(dir.path(), now());
        assert_eq!(snaps.len(), 1);
        let s = &snaps[0];
        assert_eq!(s.session_key, "fixture-session");
        assert_eq!(s.status, RunStatus::Running);
        assert_eq!(s.project, "fixture-project");
        // transcript가 db 행의 빈 model을 실제 모델로 채운다.
        assert_eq!(s.model, "swe-2-flash-medium");
        assert_eq!(s.tokens_in, Some(905771));
    }

    fn write_transcript_raw(dir: &Path, stem: &str, raw: &str) {
        fs::create_dir_all(dir.join("transcripts")).unwrap();
        fs::create_dir_all(dir.join("session_locks")).unwrap();
        fs::write(dir.join("transcripts").join(format!("{stem}.json")), raw).unwrap();
        fs::write(dir.join("session_locks").join(format!("{stem}.lock")), "").unwrap();
    }

    /// 실제 `~/.local/share/devin/cli`를 스캔해 현재 세션 상태를 관측한다.
    /// `cargo test -p ac-sources live_devin -- --ignored --nocapture`
    #[test]
    #[ignore = "requires live devin cli data"]
    fn live_devin_root_scan_reports_current_sessions() {
        let home = std::env::var("HOME").unwrap();
        let root = Path::new(&home).join(".local/share/devin/cli");
        if !root.is_dir() {
            eprintln!("skip: {} not found", root.display());
            return;
        }
        // 두 번 스캔해 mtime/상태 변화를 관측한다.
        for round in 0..2 {
            let snaps = scan_devin(&root, now());
            eprintln!("--- scan {round}: {} sessions ---", snaps.len());
            for s in &snaps {
                eprintln!(
                    "{:<40} {:<14?} model={:<22} tokens={:?}/{:?} doing={}",
                    s.session_key,
                    s.status,
                    s.model,
                    s.tokens_in,
                    s.tokens_out,
                    s.doing.chars().take(50).collect::<String>()
                );
            }
            std::thread::sleep(std::time::Duration::from_secs(3));
        }
        let snaps = scan_devin(&root, now());
        assert!(!snaps.is_empty(), "live devin root should have sessions");
    }

    #[test]
    fn subagent_head_becomes_virtual_session_and_promotes_parent() {
        let dir = tempfile::tempdir().unwrap();
        // 부모는 sessions.db에만 존재 — last_activity_at이 100초 전이라 rest(Idle).
        let db = dir.path().join("sessions.db");
        let conn = Connection::open(&db).unwrap();
        conn.execute_batch(
            "create table sessions(id text, title text, working_directory text, \
             last_activity_at real, hidden integer); \
             create table subagent_heads(session_id text, agent_id text, updated_at real);",
        )
        .unwrap();
        conn.execute(
            "insert into sessions values('parent-1','p','/tmp',?,0)",
            [now() - 100.0],
        )
        .unwrap();
        conn.execute(
            "insert into subagent_heads values('parent-1','abcd1234',?)",
            [now()],
        )
        .unwrap();
        drop(conn);
        let snaps = scan_devin(dir.path(), now());
        assert_eq!(snaps.len(), 2);
        let sub = snaps
            .iter()
            .find(|s| s.session_key == "parent-1:sub:abcd1234")
            .unwrap();
        assert_eq!(sub.status, RunStatus::Running);
        assert!(sub.title.starts_with("subagent"));
        let parent = snaps.iter().find(|s| s.session_key == "parent-1").unwrap();
        assert_eq!(parent.status, RunStatus::Running);
        assert!(parent.doing.contains("sub×1"));
    }
}
