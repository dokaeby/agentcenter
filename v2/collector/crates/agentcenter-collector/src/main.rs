#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::Command as ProcessCommand;
use std::sync::Arc;

use ac_config::{load_local, LocalConfig};
use ac_daemon::Daemon;
use ac_net::ApiClient;
use ac_platform::paths;
use ac_platform::{Credential, CredentialStore};
use anyhow::{bail, Context, Result};
use clap::{Parser, Subcommand};

#[derive(Parser)]
#[command(
    name = "agentcenter-collector",
    version,
    about = "AgentCenter local collector"
)]
struct Cli {
    /// Path to collector.toml (default: platform config dir)
    #[arg(long, global = true)]
    config: Option<PathBuf>,
    #[command(subcommand)]
    command: CliCommand,
}

#[derive(Subcommand)]
enum CliCommand {
    /// Register this machine with a one-time enrollment token
    Enroll {
        #[arg(long)]
        url: String,
        #[arg(long)]
        token: String,
        #[arg(long)]
        name: Option<String>,
    },
    /// Run the collector in the foreground
    Run,
    /// Show local collector state
    Status,
    /// Check paths, credential, and git
    Doctor,
    /// Install as a login service (macOS launchd)
    InstallService,
    /// Remove the login service
    UninstallService,
}

fn config_path(cli: &Cli) -> PathBuf {
    cli.config
        .clone()
        .unwrap_or_else(|| paths::config_dir().join("collector.toml"))
}

fn hostname() -> String {
    std::env::var("HOSTNAME")
        .or_else(|_| std::env::var("COMPUTERNAME"))
        .unwrap_or_else(|_| "unknown".into())
}

fn init_logging(config: &LocalConfig) {
    let filter = tracing_subscriber::EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new(&config.log_level));
    let builder = tracing_subscriber::fmt().with_env_filter(filter);
    if config.log_json {
        builder.json().init();
    } else {
        builder.init();
    }
}

async fn enroll(url: &str, token: &str, name: &str, ca_file: &str) -> Result<()> {
    let response = ApiClient::enroll(
        url,
        token,
        name,
        ac_platform::machine_fingerprint(),
        Some(ca_file),
    )
    .await?;
    let store = CredentialStore::new(paths::config_dir());
    store.save(&Credential {
        connector_id: response.connector_id.clone(),
        machine_id: response.machine_id.clone(),
        organization_id: response.organization_id.clone(),
        token: response.credential,
        recovery_epoch: response.recovery_epoch,
    })?;
    println!(
        "enrolled machine_id={} connector_id={}",
        response.machine_id, response.connector_id
    );
    println!(
        "credential saved to {}",
        paths::config_dir().join("credential.json").display()
    );
    Ok(())
}

async fn run(config: LocalConfig) -> Result<()> {
    let base_url =
        std::env::var("AGENTCENTER_BASE_URL").unwrap_or_else(|_| config.base_url.clone());
    if base_url.is_empty() {
        bail!("base_url is empty — set base_url in collector.toml or AGENTCENTER_BASE_URL");
    }
    let store = CredentialStore::new(paths::config_dir());
    let credential = store.load()?.context("not enrolled — run `enroll` first")?;
    let client = Arc::new(ApiClient::new(
        &base_url,
        &credential.token,
        Some(config.ca_file.as_str()),
    )?);
    let local = config;
    let state_dir = if local.state_dir.is_empty() {
        paths::state_dir()
    } else {
        PathBuf::from(&local.state_dir)
    };
    let claude_root = if local.claude_root.is_empty() {
        paths::default_claude_projects()
    } else {
        PathBuf::from(&local.claude_root)
    };
    let codex_root = if local.codex_root.is_empty() {
        paths::default_codex_root()
    } else {
        PathBuf::from(&local.codex_root)
    };
    let opencode_db = if local.opencode_db.is_empty() {
        paths::default_opencode_db()
    } else {
        PathBuf::from(&local.opencode_db)
    };
    let devin_root = if local.devin_root.is_empty() {
        paths::default_devin_root()
    } else {
        PathBuf::from(&local.devin_root)
    };
    let gemini_dir = if local.gemini_root.is_empty() {
        paths::default_gemini_dir()
    } else {
        PathBuf::from(&local.gemini_root)
    };
    let goose_root = if local.goose_root.is_empty() {
        paths::default_goose_root()
    } else {
        PathBuf::from(&local.goose_root)
    };
    let crush_root = if local.crush_root.is_empty() {
        paths::default_crush_root()
    } else {
        PathBuf::from(&local.crush_root)
    };
    let omp_root = if local.omp_root.is_empty() {
        paths::default_omp_root()
    } else {
        PathBuf::from(&local.omp_root)
    };
    let daemon = Daemon::new(
        client,
        &state_dir,
        claude_root,
        codex_root,
        devin_root,
        gemini_dir,
        opencode_db,
        goose_root,
        crush_root,
        omp_root,
        local,
    );
    daemon.run().await
}

/// URL userinfo(자격증명)가 터미널 출력에 남지 않게 마스킹한다.
fn display_url(url: &str) -> String {
    let Some(scheme_end) = url.find("://") else {
        return url.to_string();
    };
    let auth_start = scheme_end + 3;
    let auth_end = url[auth_start..]
        .find('/')
        .map(|i| auth_start + i)
        .unwrap_or(url.len());
    let authority = &url[auth_start..auth_end];
    match authority.rfind('@') {
        Some(at) => format!(
            "{}://***@{}{}",
            &url[..auth_start],
            &authority[at + 1..],
            &url[auth_end..]
        ),
        None => url.to_string(),
    }
}

fn status(config: &LocalConfig) -> Result<()> {
    let config_dir = paths::config_dir();
    let store = CredentialStore::new(&config_dir);
    let state_dir = if config.state_dir.is_empty() {
        paths::state_dir()
    } else {
        PathBuf::from(&config.state_dir)
    };
    println!("config_dir: {}", config_dir.display());
    println!("state_dir:  {}", state_dir.display());
    println!(
        "base_url:   {}",
        if config.base_url.is_empty() {
            "(unset)".to_string()
        } else {
            display_url(&config.base_url)
        }
    );
    println!(
        "credential: {}",
        if store.exists() { "present" } else { "missing" }
    );
    // 실제 state 파일명 — 소스명과 1:1 (local_agent는 opencode/goose/crush/host로 분리).
    for source in [
        "claude", "codex", "devin", "gemini", "opencode", "goose", "crush", "host",
    ] {
        let path = state_dir.join(format!("{source}.json"));
        let size = std::fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
        println!(
            "state {source}: {}",
            if size > 0 {
                format!("{size} bytes")
            } else {
                "missing".into()
            }
        );
    }
    Ok(())
}

fn doctor(config: &LocalConfig) -> Result<()> {
    let mut ok = true;
    let credential = CredentialStore::new(paths::config_dir());
    println!(
        "config:     {}",
        paths::config_dir().join("collector.toml").display()
    );
    println!(
        "base_url:   {}",
        if config.base_url.is_empty() {
            "MISSING".to_string()
        } else {
            display_url(&config.base_url)
        }
    );
    println!(
        "credential: {}",
        if credential.exists() {
            "ok"
        } else {
            ok = false;
            "MISSING"
        }
    );
    let claude = paths::default_claude_projects();
    println!(
        "claude dir: {} ({})",
        claude.display(),
        if claude.is_dir() {
            "ok"
        } else {
            ok = false;
            "missing"
        }
    );
    let git = ProcessCommand::new("git").arg("--version").output();
    println!(
        "git:        {}",
        if git.map(|o| o.status.success()).unwrap_or(false) {
            "ok"
        } else {
            "missing (install_git disabled)"
        }
    );
    if !ok {
        bail!("doctor found problems");
    }
    Ok(())
}

#[cfg(target_os = "macos")]
fn service_plist(config: &LocalConfig, config_file: &Path) -> Result<PathBuf> {
    let home = dirs::home_dir().context("no home dir")?;
    let dir = home.join("Library/LaunchAgents");
    std::fs::create_dir_all(&dir)?;
    let exe = std::env::current_exe()?;
    let state_dir = if config.state_dir.is_empty() {
        paths::state_dir()
    } else {
        PathBuf::from(&config.state_dir)
    };
    std::fs::create_dir_all(&state_dir)?;
    let log = state_dir.join("collector.log");
    let plist = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.agentcenter.collector</string>
  <key>ProgramArguments</key><array><string>{}</string><string>--config</string><string>{}</string><string>run</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>EnvironmentVariables</key><dict>
    <key>HOME</key><string>{}</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StandardOutPath</key><string>{}</string>
  <key>StandardErrorPath</key><string>{}</string>
</dict></plist>
"#,
        exe.display(),
        config_file.display(),
        home.display(),
        log.display(),
        log.display()
    );
    let path = dir.join("com.agentcenter.collector.plist");
    std::fs::write(&path, plist)?;
    Ok(path)
}

#[cfg(target_os = "macos")]
fn install_service(config: &LocalConfig, config_file: &Path) -> Result<()> {
    let path = service_plist(config, config_file)?;
    let status = ProcessCommand::new("launchctl")
        .arg("load")
        .arg("-w")
        .arg(&path)
        .status()?;
    if !status.success() {
        bail!("launchctl load failed");
    }
    println!("installed {}", path.display());
    Ok(())
}

#[cfg(target_os = "macos")]
fn uninstall_service() -> Result<()> {
    let home = dirs::home_dir().context("no home dir")?;
    let path = home.join("Library/LaunchAgents/com.agentcenter.collector.plist");
    let _ = ProcessCommand::new("launchctl")
        .arg("unload")
        .arg("-w")
        .arg(&path)
        .status();
    if path.exists() {
        std::fs::remove_file(&path)?;
    }
    println!("removed {}", path.display());
    Ok(())
}

#[cfg(target_os = "linux")]
fn install_service(_config: &LocalConfig, config_file: &Path) -> Result<()> {
    let home = dirs::home_dir().context("no home dir")?;
    let dir = home.join(".config/systemd/user");
    std::fs::create_dir_all(&dir)?;
    let exe = std::env::current_exe()?;
    let unit = format!(
        "[Unit]\nDescription=AgentCenter collector\nAfter=network-online.target\n\n\
         [Service]\nType=simple\nExecStart={} --config {} run\nRestart=always\nRestartSec=5\n\n\
         [Install]\nWantedBy=default.target\n",
        exe.display(),
        config_file.display()
    );
    let path = dir.join("agentcenter-collector.service");
    std::fs::write(&path, unit)?;
    let reload = ProcessCommand::new("systemctl")
        .args(["--user", "daemon-reload"])
        .status()?;
    let enable = ProcessCommand::new("systemctl")
        .args(["--user", "enable", "--now", "agentcenter-collector"])
        .status()?;
    if !reload.success() || !enable.success() {
        bail!("systemctl failed");
    }
    println!("installed {}", path.display());
    Ok(())
}

#[cfg(target_os = "linux")]
fn uninstall_service() -> Result<()> {
    let _ = ProcessCommand::new("systemctl")
        .args(["--user", "disable", "--now", "agentcenter-collector"])
        .status();
    let home = dirs::home_dir().context("no home dir")?;
    let path = home.join(".config/systemd/user/agentcenter-collector.service");
    if path.exists() {
        std::fs::remove_file(&path)?;
    }
    let _ = ProcessCommand::new("systemctl")
        .args(["--user", "daemon-reload"])
        .status();
    println!("removed {}", path.display());
    Ok(())
}

#[cfg(windows)]
fn install_service(_config: &LocalConfig, config_file: &Path) -> Result<()> {
    let exe = std::env::current_exe()?;
    let action = format!(
        "\"{}\" --config \"{}\" run",
        exe.display(),
        config_file.display()
    );
    let status = ProcessCommand::new("schtasks")
        .args([
            "/Create",
            "/SC",
            "ONLOGON",
            "/TN",
            "AgentCenter Collector",
            "/TR",
            &action,
            "/F",
        ])
        .status()?;
    if !status.success() {
        bail!("schtasks failed");
    }
    println!("installed scheduled task AgentCenter Collector");
    Ok(())
}

#[cfg(windows)]
fn uninstall_service() -> Result<()> {
    let _ = ProcessCommand::new("schtasks")
        .args(["/Delete", "/TN", "AgentCenter Collector", "/F"])
        .status();
    println!("removed scheduled task AgentCenter Collector");
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    let path = config_path(&cli);
    // 파싱 실패를 기본값으로 대체하면 사용자가 끈 소스가 다시 켜진다 — 즉시 실패.
    let config = match load_local(&path) {
        Ok(config) => config,
        Err(err) => {
            eprintln!("failed to parse {}: {err}", path.display());
            std::process::exit(2);
        }
    };
    init_logging(&config);

    match cli.command {
        CliCommand::Enroll { url, token, name } => {
            enroll(
                &url,
                &token,
                &name.unwrap_or_else(hostname),
                config.ca_file.as_str(),
            )
            .await
        }
        CliCommand::Run => run(config).await,
        CliCommand::Status => status(&config),
        CliCommand::Doctor => doctor(&config),
        CliCommand::InstallService => install_service(&config, &path),
        CliCommand::UninstallService => uninstall_service(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_status_and_run_commands() {
        assert!(matches!(
            Cli::try_parse_from(["agentcenter-collector", "status"]).map(|c| c.command),
            Ok(CliCommand::Status)
        ));
        assert!(matches!(
            Cli::try_parse_from(["agentcenter-collector", "run"]).map(|c| c.command),
            Ok(CliCommand::Run)
        ));
        assert!(Cli::try_parse_from(["agentcenter-collector", "bogus"]).is_err());
    }

    #[test]
    fn default_config_path_ends_with_collector_toml() {
        let cli = Cli::try_parse_from(["agentcenter-collector", "status"]).unwrap();
        assert!(config_path(&cli).ends_with("collector.toml"));
    }
}
