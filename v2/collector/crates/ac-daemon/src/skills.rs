use super::*;

impl super::Daemon {
    pub(crate) async fn tick_skill_ops(&self) -> anyhow::Result<()> {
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

    pub(crate) async fn sync_skills(&self) -> anyhow::Result<()> {
        let home = dirs::home_dir().unwrap_or_else(|| PathBuf::from("."));
        let sources: Vec<_> = default_roots(&home)
            .into_iter()
            .map(|(id, root)| scan_source(id, &root))
            .collect();
        let mut payload = serde_json::json!({ "sources": sources });
        fit_sync_budget(&mut payload);
        self.client.skill_sync(&payload).await?;
        tracing::info!(
            sources = payload["sources"].as_array().map(|a| a.len()).unwrap_or(0),
            "skill sync sent"
        );
        Ok(())
    }
}
