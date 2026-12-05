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

async fn enroll(url: &str, token: &str, name: &str) -> Result<()> {
    let response = ApiClient::enroll(url, token, name).await?;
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
    let daemon = Daemon::new(
        client,
        &state_dir,
        claude_root,
        paths::default_opencode_db(),
        local,
    );
    daemon.run().await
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
            "(unset)"
        } else {
            &config.base_url
        }
    );
    println!(
        "credential: {}",
        if store.exists() { "present" } else { "missing" }
    );
    for source in ["claude", "codex", "gemini", "devin", "local_agent"] {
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
            "MISSING"
        } else {
            &config.base_url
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

#[cfg(not(target_os = "macos"))]
fn install_service() -> Result<()> {
    bail!("service install for this OS lands in the Windows/Linux phase");
}

#[cfg(not(target_os = "macos"))]
fn uninstall_service() -> Result<()> {
    bail!("service uninstall for this OS lands in the Windows/Linux phase");
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    let path = config_path(&cli);
    let config = load_local(&path).unwrap_or_default();
    init_logging(&config);

    match cli.command {
        CliCommand::Enroll { url, token, name } => {
            enroll(&url, &token, &name.unwrap_or_else(hostname)).await
        }
        CliCommand::Run => run(config).await,
        CliCommand::Status => status(&config),
        CliCommand::Doctor => doctor(&config),
        CliCommand::InstallService => install_service(&config, &path),
        CliCommand::UninstallService => uninstall_service(),
    }
}
