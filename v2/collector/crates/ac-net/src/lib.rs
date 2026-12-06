//! HTTP client for the collector API. Redirects are refused; 429/5xx retry.

use std::time::Duration;

use ac_config::ServerConfigDoc;
use ac_core::EventEnvelope;
use serde::{Deserialize, Serialize};
use serde_json::Value;

const MAX_ATTEMPTS: u32 = 3;
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
const REQUEST_TIMEOUT: Duration = Duration::from_secs(20);
const MAX_RESPONSE_BYTES: usize = 4 * 1024 * 1024;

#[derive(Debug, thiserror::Error)]
pub enum NetError {
    #[error("http {0}: {1}")]
    Status(u16, String),
    #[error("transport: {0}")]
    Transport(String),
    #[error("decode: {0}")]
    Decode(String),
    #[error("config: {0}")]
    Config(String),
}

pub type Result<T> = std::result::Result<T, NetError>;

#[derive(Debug, Clone, Deserialize)]
pub struct EnrollResponse {
    pub connector_id: String,
    pub machine_id: String,
    pub organization_id: String,
    pub credential: String,
    #[serde(default)]
    pub recovery_epoch: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BatchResult {
    #[serde(default)]
    pub results: Vec<Value>,
}

pub fn retryable(status: u16) -> bool {
    status == 429 || (500..600).contains(&status)
}

pub fn backoff(attempt: u32) -> Duration {
    Duration::from_millis(1000u64 << attempt.min(3))
}

pub struct ApiClient {
    base: String,
    token: String,
    http: reqwest::Client,
}

/// CA 파일(사설 CA)을 반영한 HTTP 클라이언트를 만든다. `new`/`enroll`이 공유한다.
fn build_http_client(ca_file: Option<&str>) -> Result<reqwest::Client> {
    let mut builder = reqwest::Client::builder()
        .connect_timeout(CONNECT_TIMEOUT)
        .timeout(REQUEST_TIMEOUT)
        .redirect(reqwest::redirect::Policy::none());
    if let Some(path) = ca_file.filter(|p| !p.is_empty()) {
        let pem = std::fs::read(path).map_err(|e| NetError::Config(e.to_string()))?;
        let cert =
            reqwest::Certificate::from_pem(&pem).map_err(|e| NetError::Config(e.to_string()))?;
        builder = builder.add_root_certificate(cert);
    }
    builder
        .build()
        .map_err(|e| NetError::Transport(e.to_string()))
}

impl ApiClient {
    pub fn new(base: &str, token: &str, ca_file: Option<&str>) -> Result<Self> {
        let http = build_http_client(ca_file)?;
        Ok(Self {
            base: base.trim_end_matches('/').into(),
            token: token.into(),
            http,
        })
    }

    pub async fn enroll(
        base: &str,
        token: &str,
        machine_name: &str,
        fingerprint: Option<&str>,
        ca_file: Option<&str>,
    ) -> Result<EnrollResponse> {
        let client = build_http_client(ca_file)?;
        let url = format!("{}/api/v1/connectors/enroll", base.trim_end_matches('/'));
        let mut machine = serde_json::json!({
            "name": machine_name, "os": std::env::consts::OS, "arch": std::env::consts::ARCH
        });
        if let Some(fp) = fingerprint.filter(|s| !s.is_empty()) {
            machine["fingerprint"] = serde_json::json!(fp);
        }
        let body = serde_json::json!({
            "token": token,
            "machine": machine
        });
        let resp = client
            .post(url)
            .json(&body)
            .send()
            .await
            .map_err(|e| NetError::Transport(e.to_string()))?;
        let status = resp.status().as_u16();
        let text = resp
            .text()
            .await
            .map_err(|e| NetError::Transport(e.to_string()))?;
        if !(200..300).contains(&status) {
            let message = serde_json::from_str::<Value>(&text)
                .ok()
                .and_then(|v| {
                    v.pointer("/error/message")
                        .and_then(Value::as_str)
                        .map(str::to_string)
                })
                .unwrap_or_else(|| text.chars().take(200).collect());
            return Err(NetError::Status(status, message));
        }
        serde_json::from_str(&text).map_err(|e| NetError::Decode(e.to_string()))
    }

    async fn send(
        &self,
        method: reqwest::Method,
        path: &str,
        body: Option<&Value>,
    ) -> Result<Value> {
        let url = format!("{}{}", self.base, path);
        let mut last: Option<NetError> = None;
        for attempt in 0..MAX_ATTEMPTS {
            let mut request = self
                .http
                .request(method.clone(), &url)
                .bearer_auth(&self.token)
                .header("Idempotency-Key", uuid::Uuid::new_v4().to_string());
            if let Some(body) = body {
                request = request.json(body);
            }
            match request.send().await {
                Ok(resp) => {
                    let status = resp.status().as_u16();
                    let bytes = resp
                        .bytes()
                        .await
                        .map_err(|e| NetError::Transport(e.to_string()))?;
                    if bytes.len() > MAX_RESPONSE_BYTES {
                        return Err(NetError::Decode("response exceeds 4MB".into()));
                    }
                    if retryable(status) && attempt + 1 < MAX_ATTEMPTS {
                        tokio::time::sleep(backoff(attempt)).await;
                        continue;
                    }
                    if !(200..300).contains(&status) {
                        return Err(NetError::Status(
                            status,
                            String::from_utf8_lossy(&bytes).chars().take(200).collect(),
                        ));
                    }
                    return serde_json::from_slice(&bytes)
                        .map_err(|e| NetError::Decode(e.to_string()));
                }
                Err(err) => {
                    last = Some(NetError::Transport(err.to_string()));
                    if attempt + 1 < MAX_ATTEMPTS {
                        tokio::time::sleep(backoff(attempt)).await;
                    }
                }
            }
        }
        Err(last.unwrap_or_else(|| NetError::Transport("request failed".into())))
    }

    pub async fn batch(&self, events: &[EventEnvelope]) -> Result<BatchResult> {
        let body = serde_json::json!({ "events": events });
        let value = self
            .send(reqwest::Method::POST, "/api/v1/events/batch", Some(&body))
            .await?;
        serde_json::from_value(value).map_err(|e| NetError::Decode(e.to_string()))
    }

    pub async fn heartbeat(&self) -> Result<()> {
        self.send(
            reqwest::Method::POST,
            "/api/v1/heartbeats",
            Some(&serde_json::json!({})),
        )
        .await
        .map(|_| ())
    }

    pub async fn config(&self) -> Result<ServerConfigDoc> {
        let value = self
            .send(reqwest::Method::GET, "/api/v1/connectors/self/config", None)
            .await?;
        serde_json::from_value(value).map_err(|e| NetError::Decode(e.to_string()))
    }

    pub async fn status(&self, report: &Value) -> Result<()> {
        self.send(
            reqwest::Method::POST,
            "/api/v1/connectors/self/status",
            Some(report),
        )
        .await
        .map(|_| ())
    }

    pub async fn skill_sync(&self, payload: &Value) -> Result<()> {
        self.send(
            reqwest::Method::POST,
            "/api/v1/connectors/self/skills/sync",
            Some(payload),
        )
        .await
        .map(|_| ())
    }

    pub async fn pending_ops(&self) -> Result<Value> {
        self.send(
            reqwest::Method::GET,
            "/api/v1/connectors/self/skill-ops/pending",
            None,
        )
        .await
    }

    pub async fn claim_op(&self, id: &str) -> Result<Value> {
        self.send(
            reqwest::Method::POST,
            &format!("/api/v1/connectors/self/skill-ops/{id}/claim"),
            Some(&serde_json::json!({})),
        )
        .await
    }

    pub async fn report_op(&self, id: &str, body: &Value) -> Result<()> {
        self.send(
            reqwest::Method::POST,
            &format!("/api/v1/connectors/self/skill-ops/{id}/result"),
            Some(body),
        )
        .await
        .map(|_| ())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retry_policy_matches_contract() {
        assert!(retryable(429));
        assert!(retryable(500));
        assert!(!retryable(400));
        assert!(!retryable(401));
        assert!(!retryable(302));
    }

    #[test]
    fn backoff_grows_and_caps() {
        assert!(backoff(0) < backoff(1));
        assert_eq!(backoff(9), backoff(3));
    }
}

#[cfg(test)]
mod http_tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;

    fn serve_once(status: &str, body: &str) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let status = status.to_string();
        let body = body.to_string();
        std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 4096];
                let _ = stream.read(&mut buf);
                let response = format!(
                    "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = stream.write_all(response.as_bytes());
            }
        });
        format!("http://{addr}")
    }

    #[tokio::test]
    async fn heartbeat_succeeds_on_200() {
        let base = serve_once("200 OK", "{}");
        let client = ApiClient::new(&base, "token", None).unwrap();
        assert!(client.heartbeat().await.is_ok());
    }

    #[tokio::test]
    async fn heartbeat_fails_on_4xx_without_retry() {
        let base = serve_once("400 Bad Request", "{\"error\":\"bad\"}");
        let client = ApiClient::new(&base, "token", None).unwrap();
        assert!(client.heartbeat().await.is_err());
    }

    #[tokio::test]
    async fn config_decodes_server_document() {
        let base = serve_once(
            "200 OK",
            r#"{"version":3,"updated_at":null,"config":{"min_agent_version":"0.1.0","sources":{},"poll_seconds":30,"heartbeat_seconds":60,"skill_actions":{"enabled":true},"usage_hud":{"enabled":true}}}"#,
        );
        let client = ApiClient::new(&base, "token", None).unwrap();
        let doc = client.config().await.unwrap();
        assert_eq!(doc.version, 3);
        assert_eq!(doc.config.poll_seconds, 30);
    }

    #[test]
    fn missing_ca_file_is_a_config_error() {
        assert!(ApiClient::new("http://127.0.0.1", "t", Some("/nope/ca.pem")).is_err());
    }

    #[tokio::test]
    async fn enroll_missing_ca_file_is_a_config_error() {
        assert!(matches!(
            ApiClient::enroll("http://127.0.0.1", "t", "m", None, Some("/nope/ca.pem")).await,
            Err(NetError::Config(_))
        ));
    }
}

#[cfg(test)]
mod more_http_tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;

    fn serve_once(body: &str) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let body = body.to_string();
        std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 4096];
                let _ = stream.read(&mut buf);
                let response = format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = stream.write_all(response.as_bytes());
            }
        });
        format!("http://{addr}")
    }

    #[tokio::test]
    async fn batch_parses_results() {
        let base = serve_once(r#"{"results":[{"id":"a","status":"accepted"}]}"#);
        let client = ApiClient::new(&base, "t", None).unwrap();
        let result = client.batch(&[]).await.unwrap();
        assert_eq!(result.results.len(), 1);
    }

    fn serve_n(n: usize, body: &str) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let body = body.to_string();
        std::thread::spawn(move || {
            for _ in 0..n {
                if let Ok((mut stream, _)) = listener.accept() {
                    let mut buf = [0u8; 4096];
                    let _ = stream.read(&mut buf);
                    let response = format!(
                        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                        body.len()
                    );
                    let _ = stream.write_all(response.as_bytes());
                }
            }
        });
        format!("http://{addr}")
    }

    #[tokio::test]
    async fn status_skill_sync_and_ops_succeed() {
        let base = serve_n(3, "{}");
        let client = ApiClient::new(&base, "t", None).unwrap();
        assert!(client.status(&serde_json::json!({})).await.is_ok());
        assert!(client
            .skill_sync(&serde_json::json!({"sources":[]}))
            .await
            .is_ok());
        assert!(client
            .report_op("id", &serde_json::json!({"status":"done"}))
            .await
            .is_ok());
    }
}
