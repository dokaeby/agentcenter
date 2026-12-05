use std::path::PathBuf;

/// Config dir: macOS `~/Library/Application Support/agentcenter`,
/// Linux `$XDG_CONFIG_HOME/agentcenter`, Windows `%APPDATA%\agentcenter`.
pub fn config_dir() -> PathBuf {
    // launchd/systemd 서비스는 HOME 없이 뜰 수 있다 — 그 경우 홈으로 폴백한다.
    dirs::config_dir()
        .or_else(|| {
            dirs::home_dir().map(|home| {
                #[cfg(target_os = "macos")]
                {
                    home.join("Library/Application Support")
                }
                #[cfg(not(target_os = "macos"))]
                {
                    home.join(".config")
                }
            })
        })
        .unwrap_or_else(|| PathBuf::from("."))
        .join("agentcenter")
}

/// Collector state dir. macOS는 `~/.agentcenter/collector`로 Python 수집기와 맞춘다.
pub fn state_dir() -> PathBuf {
    #[cfg(target_os = "macos")]
    {
        if let Some(home) = dirs::home_dir() {
            return home.join(".agentcenter/collector");
        }
    }
    dirs::state_dir()
        .map(|p| p.join("agentcenter/collector"))
        .unwrap_or_else(|| PathBuf::from(".agentcenter/collector"))
}

pub fn default_claude_projects() -> PathBuf {
    dirs::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".claude/projects")
}

/// opencode 기본 DB 경로 — macOS/Linux는 XDG data, Windows는 LOCALAPPDATA.
pub fn default_opencode_db() -> PathBuf {
    #[cfg(windows)]
    {
        if let Some(dir) = dirs::data_local_dir() {
            return dir.join("opencode/opencode.db");
        }
    }
    dirs::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".local/share/opencode/opencode.db")
}
