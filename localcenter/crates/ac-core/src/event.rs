use serde::{Deserialize, Serialize};

/// 서버가 허용하는 run 상태. 미지 값은 `Unknown`으로 투영한다.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum RunStatus {
    #[default]
    Unknown,
    Idle,
    Queued,
    Running,
    WaitingInput,
    WaitingApproval,
    Completed,
    Failed,
    Cancelled,
}

impl RunStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Unknown => "unknown",
            Self::Idle => "idle",
            Self::Queued => "queued",
            Self::Running => "running",
            Self::WaitingInput => "waiting_input",
            Self::WaitingApproval => "waiting_approval",
            Self::Completed => "completed",
            Self::Failed => "failed",
            Self::Cancelled => "cancelled",
        }
    }

    /// 서버 enum 밖의 문자열은 observed로 주장하지 않고 unknown으로 보낸다.
    pub fn from_wire(value: &str) -> Self {
        match value {
            "idle" => Self::Idle,
            "queued" => Self::Queued,
            "running" => Self::Running,
            "waiting_input" => Self::WaitingInput,
            "waiting_approval" => Self::WaitingApproval,
            "completed" => Self::Completed,
            "failed" => Self::Failed,
            "cancelled" => Self::Cancelled,
            _ => Self::Unknown,
        }
    }

    pub fn is_terminal(self) -> bool {
        matches!(self, Self::Completed | Self::Failed | Self::Cancelled)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EventType {
    SessionStarted,
    SessionEnded,
    RunStateChanged,
    UsageReported,
    RunStep,
}

impl EventType {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::SessionStarted => "session_started",
            Self::SessionEnded => "session_ended",
            Self::RunStateChanged => "run_state_changed",
            Self::UsageReported => "usage_reported",
            Self::RunStep => "run_step",
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct Usage {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub input_tokens: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub output_tokens: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cached_tokens: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub estimated_cost: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub currency: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pricing_version: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct EventPayload {
    pub client_name: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub status: Option<RunStatus>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub doing: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub project: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub model_label: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub requested_model: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub response_model: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub provider_family: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub surface: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub usage: Option<Usage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub evidence: Option<String>,
    // run_step 전용 — 서버는 payload 최상위 필드로 검증한다.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub step_key: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub started_at: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ended_at: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub duration_ms: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub attempt: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result_summary: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EventEnvelope {
    pub id: String,
    #[serde(rename = "type")]
    pub etype: EventType,
    pub occurred_at: String,
    pub session_id: String,
    pub run_id: String,
    pub source_epoch: String,
    pub source_sequence: i64,
    pub project_id: String,
    pub payload: EventPayload,
}

/// Python 수집기와 바이트 단위로 동일한 결정적 이벤트 id.
pub fn event_id(
    prefix: &str,
    session_key: &str,
    etype: &str,
    status: &str,
    seq: i64,
    tag: &str,
) -> String {
    use sha1::{Digest, Sha1};
    let raw = format!("{session_key}|{etype}|{status}|{seq}|{tag}");
    let mut hasher = Sha1::new();
    hasher.update(raw.as_bytes());
    let digest = hex::encode(hasher.finalize());
    format!("{prefix}{}", &digest[..32])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn event_id_matches_python_golden() {
        // Python: prefix+sha1(f"{session}|{etype}|{status}|{seq}|{tag}")[:32]
        assert_eq!(
            event_id(
                "claude-",
                "sess-1",
                "run_state_changed",
                "running",
                7,
                "running|doing"
            ),
            "claude-90464cd0df2520868f967a745815d440"
        );
        assert_eq!(
            event_id("codex-", "s", "usage_reported", "", 3, "in:10"),
            "codex-af5414c370247cae8888b3a63a894363"
        );
        assert_eq!(
            event_id("local-", "abc", "session_started", "", 1, "started"),
            "local-a96aab1a535009ea809bda5e8c800900"
        );
    }

    #[test]
    fn unknown_status_maps_to_unknown() {
        assert_eq!(RunStatus::from_wire("running"), RunStatus::Running);
        assert_eq!(RunStatus::from_wire("blocked"), RunStatus::Unknown);
        assert_eq!(RunStatus::from_wire("__proto__"), RunStatus::Unknown);
    }

    #[test]
    fn event_payload_omits_none_fields() {
        let payload = EventPayload {
            client_name: "claude-code".into(),
            ..Default::default()
        };
        let json = serde_json::to_string(&payload).unwrap();
        assert_eq!(json, r#"{"client_name":"claude-code"}"#);
    }
}
