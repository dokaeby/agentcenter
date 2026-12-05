//! opencode local session source (session_v2 SQLite schema).
//!
//! 읽기 전용 DB 접근. 진행 상태는 `session_v2.time_updated`, 최근 텍스트/도구
//! 파트에서 파생한다. 상위 세션(parent_id NULL)만 에이전트로 취급한다.

use std::path::Path;
use std::time::Duration;

use chrono::{TimeZone, Utc};
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;

use crate::claude::{Snapshot, ToolStep};
use crate::redact_secrets;

pub const OPENCODE_PREFIX: &str = "opencode-";
pub const OPENCODE_CLIENT: &str = "opencode";
const ACTIVE_WINDOW: Duration = Duration::from_secs(2 * 60 * 60);
const RUNNING_WINDOW_MS: i64 = 2 * 60 * 1000;

fn open(db: &Path) -> Result<Connection, String> {
    if !db.is_file() {
        return Err(format!("opencode db not found: {}", db.display()));
    }
    Connection::open_with_flags(db, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .map_err(|e| format!("open {}: {e}", db.display()))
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

fn parse_i64(value: &str) -> Option<i64> {
    value.parse::<i64>().ok()
}

fn model_and_provider(raw: &str) -> (Option<String>, Option<String>) {
    let Ok(value) = serde_json::from_str::<Value>(raw) else {
        return (None, None);
    };
    let model = value.get("id").and_then(Value::as_str).map(str::to_string);
    let provider = value
        .get("providerID")
        .and_then(Value::as_str)
        .map(str::to_string);
    (model, provider)
}

fn last_text(conn: &Connection, table: &str, session_id: &str) -> Option<String> {
    let sql = format!(
        "select data from {table} where session_id=? and type='text' \
         order by cast(time_created as integer) desc limit 1"
    );
    let raw: String = conn.query_row(&sql, [session_id], |row| row.get(0)).ok()?;
    let value: Value = serde_json::from_str(&raw).ok()?;
    let text = value.get("text")?.as_str()?;
    let first = text.lines().find(|line| !line.trim().is_empty())?.trim();
    Some(first.chars().take(80).collect())
}

fn tool_steps(conn: &Connection, table: &str, session_id: &str) -> Vec<ToolStep> {
    let sql = format!(
        "select call_id,data,cast(time_created as text),cast(time_updated as text) from {table} \
         where session_id=? and type='tool' order by cast(time_updated as integer) desc limit 50"
    );
    let mut stmt = match conn.prepare(&sql) {
        Ok(stmt) => stmt,
        Err(_) => return Vec::new(),
    };
    let rows = stmt.query_map([session_id], |row| {
        Ok((
            row.get::<_, String>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, String>(2)?,
            row.get::<_, String>(3)?,
        ))
    });
    let Ok(rows) = rows else { return Vec::new() };
    let mut steps = Vec::new();
    for (call_id, data, created, updated) in rows.flatten() {
        let Ok(value) = serde_json::from_str::<Value>(&data) else {
            continue;
        };
        let state = value.get("state").cloned().unwrap_or(Value::Null);
        let Some(status) = state.get("status").and_then(Value::as_str) else {
            continue;
        };
        let status = match status {
            "completed" => "completed",
            "error" | "failed" => "failed",
            _ => continue, // running 등은 아직 결과가 아니다.
        };
        let name = value.get("name").and_then(Value::as_str).unwrap_or("tool");
        let error = state
            .get("error")
            .and_then(Value::as_str)
            .map(|e| redact_secrets(e).chars().take(300).collect());
        let started = parse_i64(&created).and_then(|ms| Utc.timestamp_millis_opt(ms).single());
        let ended = parse_i64(&updated).and_then(|ms| Utc.timestamp_millis_opt(ms).single());
        let duration = started
            .zip(ended)
            .map(|(a, b)| (b - a).num_milliseconds())
            .filter(|ms| *ms >= 0);
        steps.push(ToolStep {
            step_key: call_id,
            name: name.chars().take(200).collect(),
            status: status.into(),
            started_at: started.map(|t| t.to_rfc3339()),
            ended_at: ended.map(|t| t.to_rfc3339()),
            duration_ms: duration,
            attempt: 0,
            error,
        });
    }
    steps
}

pub fn scan_opencode_db(db: &Path, now_ms: i64) -> Result<Vec<Snapshot>, String> {
    let conn = open(db)?;
    let (sessions, parts) = if table_exists(&conn, "session_v2") {
        ("session_v2", "session_part")
    } else if table_exists(&conn, "session") {
        ("session", "part")
    } else {
        return Ok(Vec::new());
    };
    let cutoff = now_ms - ACTIVE_WINDOW.as_millis() as i64;
    let sql = format!(
        "select id,title,directory,agent,model,cast(tokens_input as text),\
         cast(tokens_output as text),cast(time_updated as text) \
         from {sessions} where parent_id is null and cast(time_updated as integer) >= ? \
         order by cast(time_updated as integer) desc limit 20"
    );
    let mut stmt = conn.prepare(&sql).map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map([cutoff], |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, String>(1)?,
                row.get::<_, String>(2)?,
                row.get::<_, String>(3)?,
                row.get::<_, String>(4)?,
                row.get::<_, Option<String>>(5)?,
                row.get::<_, Option<String>>(6)?,
                row.get::<_, String>(7)?,
            ))
        })
        .map_err(|e| e.to_string())?;

    let mut out = Vec::new();
    for row in rows.flatten() {
        let (id, title, directory, agent, model, tin, tout, updated) = row;
        let Some(updated_ms) = parse_i64(&updated) else {
            continue;
        };
        let (model_id, provider_id) = model_and_provider(&model);
        let mut snapshot = Snapshot {
            session_key: id.clone(),
            title,
            project: Path::new(&directory)
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or(&directory)
                .to_string(),
            doing: last_text(&conn, parts, &id).unwrap_or_default(),
            model: model_id.clone().unwrap_or_default(),
            provider: provider_id.clone(),
            status: if now_ms - updated_ms <= RUNNING_WINDOW_MS {
                ac_core::RunStatus::Running
            } else {
                ac_core::RunStatus::Idle
            },
            tokens_in: tin.as_deref().and_then(parse_i64),
            tokens_out: tout.as_deref().and_then(parse_i64),
            event_at: Utc.timestamp_millis_opt(updated_ms).single(),
            steps: tool_steps(&conn, parts, &id),
            ..Default::default()
        };
        if snapshot.model.is_empty() {
            snapshot.model = agent;
        }
        out.push(snapshot);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::Connection;

    fn fixture() -> (tempfile::TempDir, i64) {
        let dir = tempfile::tempdir().unwrap();
        let db = dir.path().join("opencode.db");
        let conn = Connection::open(&db).unwrap();
        conn.execute_batch(
            "create table session_v2(id text, parent_id text, title text, directory text, agent text, \
             model text, tokens_input text, tokens_output text, time_updated text);\
             create table session_part(message_id text, session_id text, ordinal int, type text, \
             call_id text, time_created text, time_updated text, data text);",
        )
        .unwrap();
        let now = 1_700_000_000_000i64;
        conn.execute(
            "insert into session_v2 values('ses_1',null,'demo','/tmp/proj','build', \
             '{\"id\":\"m1\",\"providerID\":\"p1\"}','10','2',?)",
            [now.to_string()],
        )
        .unwrap();
        conn.execute(
            "insert into session_part values('msg_1','ses_1',0,'text',null,?,?,?)",
            [
                (now - 1000).to_string(),
                now.to_string(),
                r#"{"type":"text","text":"working on it"}"#.to_string(),
            ],
        )
        .unwrap();
        conn.execute(
            "insert into session_part values('msg_2','ses_1',1,'tool','call_1',?,?,?)",
            [
                (now - 2000).to_string(),
                now.to_string(),
                r#"{"type":"tool","name":"shell","state":{"status":"completed"}}"#.to_string(),
            ],
        )
        .unwrap();
        (dir, now)
    }

    #[test]
    fn scans_active_session_progress_and_steps() {
        let (dir, now) = fixture();
        let snaps = scan_opencode_db(&dir.path().join("opencode.db"), now).unwrap();
        assert_eq!(snaps.len(), 1);
        let snap = &snaps[0];
        assert_eq!(snap.session_key, "ses_1");
        assert_eq!(snap.title, "demo");
        assert_eq!(snap.status, ac_core::RunStatus::Running);
        assert_eq!(snap.tokens_in, Some(10));
        assert_eq!(snap.steps.len(), 1);
        assert_eq!(snap.steps[0].status, "completed");
        assert!(snap.doing.contains("working"));
    }

    #[test]
    fn missing_db_is_an_error_not_empty() {
        assert!(scan_opencode_db(Path::new("/nope/opencode.db"), 0).is_err());
    }
}
