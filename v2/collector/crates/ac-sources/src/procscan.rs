//! 호스트 프로세스 스캔 — 실행 중인 AI 에이전트 CLI 감지(best-effort).
//!
//! Python `connector/local_agent_collector.py`의 프로세스 스캔 포팅:
//! comm(실행 파일명)만 읽고 argv는 어떤 경로에서도 수집하지 않는다
//! (에이전트 CLI 인자에 프롬프트·경로가 들어갈 수 있기 때문).
//!
//! Linux는 `/proc/<pid>/comm`(+stat/status/cwd), 그 외는
//! `ps -axo pid=,%cpu=,%mem=,rss=,etime=,comm=`.

use std::process::Command;
use std::time::Duration;

#[cfg(target_os = "linux")]
use std::path::{Path, PathBuf};

const PS_TIMEOUT: Duration = Duration::from_secs(5);
const PROC_SUMMARY_MAX_NAMES: usize = 6;
const PROJECT_MAX_NAMES: usize = 4;
const PROJECT_NAME_MAX: usize = 24;
/// Python `_host_snapshot`의 infos[:20] 상한.
pub const MAX_INFOS: usize = 20;

const DISABLED_VALUES: [&str; 5] = ["off", "none", "0", "false", "-"];

/// comm basename → 비교용 소문자.
fn comm_basename(comm: &str) -> String {
    comm.trim().rsplit('/').next().unwrap_or("").to_lowercase()
}

fn env_disabled(name: &str) -> bool {
    std::env::var(name)
        .map(|v| DISABLED_VALUES.contains(&v.trim().to_lowercase().as_str()))
        .unwrap_or(false)
}

fn process_metrics_enabled() -> bool {
    !env_disabled("AGENTCENTER_LOCAL_PROCESS_METRICS")
}

fn collect_cwd_enabled() -> bool {
    !env_disabled("AGENTCENTER_LOCAL_COLLECT_CWD")
}

/// 감지 대상 프로세스 이름 집합 — env override 또는 기본값.
/// "none"/"off"/"-"이면 스캔을 완전히 끈다.
pub fn process_names() -> Vec<String> {
    const DEFAULT_NAMES: [&str; 12] = [
        "claude",
        "codex",
        "gemini",
        "devin",
        "opencode",
        "goose",
        "crush",
        "amp",
        "cursor-agent",
        "plandex",
        "aider",
        "cline",
    ];
    match std::env::var("AGENTCENTER_LOCAL_PROCESS_NAMES") {
        Ok(raw) if !raw.trim().is_empty() => {
            if DISABLED_VALUES.contains(&raw.trim().to_lowercase().as_str()) {
                return Vec::new();
            }
            raw.split(',')
                .map(|p| p.trim().to_lowercase())
                .filter(|p| !p.is_empty())
                .collect()
        }
        _ => DEFAULT_NAMES.iter().map(|s| s.to_string()).collect(),
    }
}

/// 감지된 에이전트 프로세스 1개의 관측치 — 지표는 best-effort.
/// `cwd_base`는 디렉터리 basename만(전체 경로는 프라이버시상 저장 금지).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct AgentProcessInfo {
    pub name: String,
    pub pid: u32,
    pub cpu_pct: Option<f64>,
    pub mem_pct: Option<f64>,
    pub rss_mb: Option<f64>,
    pub etime_seconds: Option<f64>,
    pub cwd_base: String,
}

/// ps etime([[dd-]hh:]mm:ss) → 초.
fn parse_ps_etime(text: &str) -> Option<f64> {
    let s = text.trim();
    let (days, s) = match s.split_once('-') {
        Some((d, rest)) => (d.parse::<f64>().ok()? * 86400.0, rest),
        None => (0.0, s),
    };
    let parts: Vec<&str> = s.split(':').collect();
    let (hours, minutes, seconds) = match parts.as_slice() {
        [m, s] => (0.0, m.parse::<f64>().ok()?, s.parse::<f64>().ok()?),
        [h, m, s] => (
            h.parse::<f64>().ok()?,
            m.parse::<f64>().ok()?,
            s.parse::<f64>().ok()?,
        ),
        _ => return None,
    };
    Some(days + hours * 3600.0 + minutes * 60.0 + seconds)
}

/// `ps -axo pid=,%cpu=,%mem=,rss=,etime=,comm=` 1행 파싱.
/// comm은 마지막 컬럼 — 공백 포함 가능, 앞 5개 필드만 분리한다.
type PsRow = (u32, f64, f64, Option<i64>, Option<f64>, String);

fn parse_ps_detail_line(line: &str) -> Option<PsRow> {
    // Python line.split(None, 5) 대응 — 공백 런을 무시하고 앞 5필드+나머지 comm.
    let mut rest = line.trim_start();
    let mut fields: Vec<&str> = Vec::with_capacity(5);
    for _ in 0..5 {
        let end = rest.find(char::is_whitespace)?;
        fields.push(&rest[..end]);
        rest = rest[end..].trim_start();
    }
    if rest.is_empty() {
        return None;
    }
    let pid = fields[0].parse::<u32>().ok()?;
    let cpu = fields[1].parse::<f64>().ok()?;
    let mem = fields[2].parse::<f64>().ok()?;
    let rss_kb = fields[3].parse::<i64>().ok();
    let etime = parse_ps_etime(fields[4]);
    Some((pid, cpu, mem, rss_kb, etime, rest.to_string()))
}

/// ps 실행 — Python `timeout=5` 대응. 타임아웃 시 kill하고 None.
/// stdout을 별도 스레드에서 읽는다 — ps -ax 출력이 파이프 버퍼(64KB)를
/// 넘으면 자식이 write 블록으로 멈춰 try_wait가 영원히 None을 반환하는
/// 데드락이 발생하므로, 종료 대기와 출력 읽기를 분리해야 한다.
fn run_ps(args: &[&str]) -> Option<String> {
    use std::io::Read;
    let mut child = Command::new("ps")
        .args(args)
        .stdout(std::process::Stdio::piped())
        .spawn()
        .ok()?;
    let mut pipe = child.stdout.take()?;
    let reader = std::thread::spawn(move || {
        let mut buf = Vec::new();
        pipe.read_to_end(&mut buf).ok()?;
        Some(buf)
    });
    let deadline = std::time::Instant::now() + PS_TIMEOUT;
    let exited = loop {
        match child.try_wait() {
            Ok(Some(_)) => break true,
            Ok(None) if std::time::Instant::now() < deadline => {
                std::thread::sleep(Duration::from_millis(50));
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                break false;
            }
        }
    };
    let buf = reader.join().ok()??;
    if !exited || buf.is_empty() {
        return None;
    }
    Some(String::from_utf8_lossy(&buf).to_string())
}

/// 비Linux ps 경로 — metrics=False면 comm 전용 스캔.
fn ps_process_details(allowed: &[String], metrics: bool) -> Vec<AgentProcessInfo> {
    if !metrics {
        let Some(stdout) = run_ps(&["-axo", "comm="]) else {
            return Vec::new();
        };
        let mut names: Vec<String> = stdout
            .lines()
            .map(comm_basename)
            .filter(|n| allowed.iter().any(|a| a == n))
            .collect();
        names.sort();
        names.dedup();
        return names
            .into_iter()
            .map(|name| AgentProcessInfo {
                name,
                ..Default::default()
            })
            .collect();
    }
    let Some(stdout) = run_ps(&["-axo", "pid=,%cpu=,%mem=,rss=,etime=,comm="]) else {
        return Vec::new();
    };
    let mut infos = Vec::new();
    for line in stdout.lines() {
        let Some((pid, cpu, mem, rss_kb, etime, comm)) = parse_ps_detail_line(line) else {
            continue;
        };
        let name = comm_basename(&comm);
        if !allowed.iter().any(|a| a == &name) {
            continue;
        }
        infos.push(AgentProcessInfo {
            name,
            pid,
            cpu_pct: Some(cpu),
            mem_pct: Some(mem),
            rss_mb: rss_kb.map(|kb| kb as f64 / 1024.0),
            etime_seconds: etime,
            cwd_base: String::new(),
        });
    }
    infos
}

/// Linux /proc 경로 — comm으로 allowlist 필터 후 stat/status/cwd 수집.
#[cfg(target_os = "linux")]
fn proc_process_details(allowed: &[String], metrics: bool, cwd: bool) -> Vec<AgentProcessInfo> {
    use std::fs;
    let root = Path::new("/proc");
    let Ok(entries) = fs::read_dir(root) else {
        return Vec::new();
    };
    let mut candidates: Vec<(u32, String, PathBuf)> = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        if !name.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let Ok(comm) = fs::read_to_string(entry.path().join("comm")) else {
            continue;
        };
        let base = comm_basename(&comm);
        if allowed.iter().any(|a| a == &base) {
            if let Ok(pid) = name.parse::<u32>() {
                candidates.push((pid, base, entry.path()));
            }
        }
    }
    if candidates.is_empty() {
        return Vec::new();
    }
    // USER_HZ는 사실상 항상 100 — libc 의존 없이 Python 폴백값과 동일하게 둔다.
    let hz = 100.0f64;
    let uptime_s = if metrics {
        fs::read_to_string(root.join("uptime"))
            .ok()
            .and_then(|t| t.split_whitespace().next().map(str::to_string))
            .and_then(|v| v.parse::<f64>().ok())
    } else {
        None
    };
    let mem_total_kb = if metrics {
        fs::read_to_string(root.join("meminfo")).ok().and_then(|t| {
            t.lines()
                .find(|l| l.starts_with("MemTotal:"))
                .and_then(|l| l.split_whitespace().nth(1))
                .and_then(|v| v.parse::<f64>().ok())
        })
    } else {
        None
    };
    let mut infos = Vec::new();
    for (pid, name, p) in candidates {
        let mut info = AgentProcessInfo {
            name,
            pid,
            ..Default::default()
        };
        if metrics {
            // /proc/<pid>/stat — comm에 공백·괄호가 있을 수 있어 마지막 ')' 이후만 파싱.
            if let Ok(stat_text) = fs::read_to_string(p.join("stat")) {
                if let Some(rest) = stat_text.rsplit(')').next() {
                    let fields: Vec<&str> = rest.split_whitespace().collect();
                    // ')' 이후 인덱스는 필드번호-3: utime=14→11, stime=15→12, starttime=22→19.
                    if fields.len() > 19 {
                        let utime = fields[11].parse::<f64>().unwrap_or(0.0);
                        let stime = fields[12].parse::<f64>().unwrap_or(0.0);
                        let starttime = fields[19].parse::<f64>().unwrap_or(0.0);
                        if let Some(up) = uptime_s {
                            let elapsed = up - starttime / hz;
                            if elapsed > 1.0 {
                                info.cpu_pct = Some((utime + stime) / hz / elapsed * 100.0);
                                info.etime_seconds = Some(elapsed);
                            }
                        }
                    }
                }
            }
            if let Ok(status) = fs::read_to_string(p.join("status")) {
                for line in status.lines() {
                    if let Some(rest) = line.strip_prefix("VmRSS:") {
                        if let Some(kb) = rest
                            .split_whitespace()
                            .next()
                            .and_then(|v| v.parse::<f64>().ok())
                        {
                            info.rss_mb = Some(kb / 1024.0);
                            if let Some(total) = mem_total_kb {
                                info.mem_pct = Some(kb / total * 100.0);
                            }
                        }
                        break;
                    }
                }
            }
        }
        if cwd {
            // /proc/<pid>/cwd 심링크의 basename만 — 전체 경로는 읽어도 버린다.
            if let Ok(target) = std::fs::read_link(p.join("cwd")) {
                let base = target.file_name().and_then(|n| n.to_str()).unwrap_or("");
                info.cwd_base = base
                    .chars()
                    .map(|c| {
                        if c.is_alphanumeric() || matches!(c, '.' | '_' | '-') {
                            c
                        } else {
                            '-'
                        }
                    })
                    .collect::<String>()
                    .chars()
                    .take(64)
                    .collect();
            }
        }
        infos.push(info);
    }
    infos
}

/// 실행 중인 에이전트 CLI 이름+지표 목록(best-effort, argv 미수집).
pub fn scan_agent_process_details() -> Vec<AgentProcessInfo> {
    let allowed = process_names();
    if allowed.is_empty() {
        return Vec::new();
    }
    let metrics = process_metrics_enabled();
    let cwd = collect_cwd_enabled();
    #[cfg(target_os = "linux")]
    if Path::new("/proc").is_dir() {
        return proc_process_details(&allowed, metrics, cwd);
    }
    let _ = cwd; // ps 경로는 cwd를 수집하지 않는다(Python과 동일).
    ps_process_details(&allowed, metrics)
}

/// 이름별 그룹 요약 — "claude×2(cpu 12% mem 340MB) codex×1" 형태.
/// 지표가 하나도 없는 이름은 괄호 없이 이름×개수만 남긴다.
pub fn format_process_summary(infos: &[AgentProcessInfo]) -> String {
    let mut groups: std::collections::BTreeMap<&str, Vec<&AgentProcessInfo>> =
        std::collections::BTreeMap::new();
    for info in infos {
        groups.entry(info.name.as_str()).or_default().push(info);
    }
    let mut parts = Vec::new();
    for (name, members) in groups {
        let mut seg = format!("{name}×{}", members.len());
        let cpus: Vec<f64> = members.iter().filter_map(|i| i.cpu_pct).collect();
        let mem_mbs: Vec<f64> = members.iter().filter_map(|i| i.rss_mb).collect();
        let mem_pcts: Vec<f64> = members.iter().filter_map(|i| i.mem_pct).collect();
        let mut bits = Vec::new();
        if !cpus.is_empty() {
            bits.push(format!("cpu {:.0}%", cpus.iter().sum::<f64>()));
        }
        if !mem_mbs.is_empty() {
            bits.push(format!("mem {:.0}MB", mem_mbs.iter().sum::<f64>()));
        } else if !mem_pcts.is_empty() {
            bits.push(format!("mem {:.0}%", mem_pcts.iter().sum::<f64>()));
        }
        if !bits.is_empty() {
            seg.push_str(&format!("({})", bits.join(" ")));
        }
        parts.push(seg);
        if parts.len() >= PROC_SUMMARY_MAX_NAMES {
            break;
        }
    }
    parts.join(" ")
}

/// 감지 프로세스의 cwd basename 집합 — 중복 제거·순서 유지·상한.
/// basename 외의 경로 정보는 절대 포함하지 않는다.
pub fn project_basenames(infos: &[AgentProcessInfo]) -> Vec<String> {
    let mut seen: Vec<String> = Vec::new();
    for info in infos {
        let base = &info.cwd_base;
        if !base.is_empty() && !seen.iter().any(|s| s == base) {
            seen.push(base.chars().take(PROJECT_NAME_MAX).collect());
        }
        if seen.len() >= PROJECT_MAX_NAMES {
            break;
        }
    }
    seen
}

/// 짧은 호스트명 — 세션키에 안전한 문자만, 최대 128자.
pub fn hostname() -> String {
    let raw = std::env::var("HOSTNAME")
        .ok()
        .filter(|h| !h.is_empty())
        .or_else(|| {
            Command::new("hostname")
                .output()
                .ok()
                .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
                .filter(|h| !h.is_empty())
        })
        .unwrap_or_default();
    let name = raw.split('.').next().unwrap_or("");
    let cleaned: String = name
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || matches!(c, '.' | '_' | '-') {
                c
            } else {
                '-'
            }
        })
        .collect();
    let cleaned = cleaned.chars().take(128).collect::<String>();
    if cleaned.is_empty() {
        "localhost".to_string()
    } else {
        cleaned
    }
}

/// AGENTCENTER_LOCAL_HOST_LABEL — 호스트 세션 제목용 사람용 라벨.
pub fn host_label() -> String {
    let raw = std::env::var("AGENTCENTER_LOCAL_HOST_LABEL").unwrap_or_default();
    let raw = raw.trim();
    if raw.is_empty() {
        return String::new();
    }
    let cleaned: String = raw
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || matches!(c, '.' | '_' | '-') {
                c
            } else {
                '-'
            }
        })
        .collect();
    let collapsed = cleaned
        .split('-')
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("-");
    collapsed.chars().take(64).collect()
}

/// 호스트 세션 doing 조립 — Python `_host_snapshot`의 parts 순서와 동일.
/// `per_tool`은 (도구명, 세션수) 정렬 맵, `active`도 동일.
pub fn host_doing(
    per_tool: &[(String, usize)],
    per_tool_active: &[(String, usize)],
    infos: &[AgentProcessInfo],
    long_run: usize,
) -> String {
    let sess_txt = if per_tool.is_empty() {
        "none".to_string()
    } else {
        per_tool
            .iter()
            .map(|(k, v)| format!("{k}×{v}"))
            .collect::<Vec<_>>()
            .join(" ")
    };
    let proc_txt = {
        let s = format_process_summary(infos);
        if s.is_empty() {
            "-".to_string()
        } else {
            s
        }
    };
    let projects = project_basenames(infos);
    let mut parts = vec![format!("sessions {sess_txt}")];
    if !per_tool_active.is_empty() {
        parts.push(format!(
            "active {}",
            per_tool_active
                .iter()
                .map(|(k, v)| format!("{k}×{v}"))
                .collect::<Vec<_>>()
                .join(" ")
        ));
    }
    parts.push(format!("procs {proc_txt}"));
    if !projects.is_empty() {
        parts.push(format!("projects {}", projects.join(",")));
    }
    if long_run > 0 {
        parts.push(format!("⚠{long_run} long-run"));
    }
    // Python _clip(" · ".join(parts), 80)과 동일 규칙.
    crate::localdb::clip(&parts.join(" · "), 80)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn comm_basename_strips_path_and_lowercases() {
        assert_eq!(comm_basename("/usr/local/bin/Claude"), "claude");
        assert_eq!(comm_basename("  codex\n"), "codex");
        assert_eq!(comm_basename(""), "");
    }

    #[test]
    fn parse_ps_etime_variants() {
        assert_eq!(parse_ps_etime("01:23"), Some(83.0));
        assert_eq!(parse_ps_etime("01:02:03"), Some(3723.0));
        assert_eq!(parse_ps_etime("2-01:00:00"), Some(176400.0));
        assert_eq!(parse_ps_etime("bogus"), None);
    }

    #[test]
    fn parse_ps_detail_line_splits_first_five_fields() {
        let line = "  123  4.5  0.2  51200  01:02:03 /opt/homebrew/bin/claude";
        let (pid, cpu, _mem, rss, etime, comm) = parse_ps_detail_line(line).unwrap();
        assert_eq!(pid, 123);
        assert_eq!(cpu, 4.5);
        assert_eq!(rss, Some(51200));
        assert_eq!(etime, Some(3723.0));
        assert_eq!(comm, "/opt/homebrew/bin/claude");
        assert!(parse_ps_detail_line("short line").is_none());
    }

    #[test]
    fn format_process_summary_groups_and_sums() {
        let infos = vec![
            AgentProcessInfo {
                name: "claude".into(),
                cpu_pct: Some(10.0),
                rss_mb: Some(300.0),
                ..Default::default()
            },
            AgentProcessInfo {
                name: "claude".into(),
                cpu_pct: Some(2.0),
                mem_pct: Some(5.0),
                ..Default::default()
            },
            AgentProcessInfo {
                name: "codex".into(),
                ..Default::default()
            },
        ];
        let s = format_process_summary(&infos);
        assert_eq!(s, "claude×2(cpu 12% mem 300MB) codex×1");
        assert_eq!(format_process_summary(&[]), "");
    }

    #[test]
    fn project_basenames_dedupes_and_truncates() {
        let infos = vec![
            AgentProcessInfo {
                cwd_base: "agentcenter".into(),
                ..Default::default()
            },
            AgentProcessInfo {
                cwd_base: "agentcenter".into(),
                ..Default::default()
            },
            AgentProcessInfo {
                cwd_base: "other".into(),
                ..Default::default()
            },
        ];
        assert_eq!(project_basenames(&infos), vec!["agentcenter", "other"]);
    }

    #[test]
    fn host_doing_matches_python_part_order() {
        let infos = vec![AgentProcessInfo {
            name: "devin".into(),
            cpu_pct: Some(3.0),
            rss_mb: Some(500.0),
            ..Default::default()
        }];
        let doing = host_doing(
            &[("claude".into(), 2), ("codex".into(), 1)],
            &[("devin".into(), 1)],
            &infos,
            0,
        );
        assert!(doing.contains("sessions claude×2 codex×1"));
        assert!(doing.contains("active devin×1"));
        assert!(doing.contains("procs devin×1(cpu 3% mem 500MB)"));
        // Python len()은 문자 기준 — 바이트 길이가 아니라 chars count로 검증.
        assert!(doing.chars().count() <= 80);
    }

    #[test]
    fn hostname_is_safe_and_nonempty() {
        let h = hostname();
        assert!(!h.is_empty());
        assert!(h
            .chars()
            .all(|c| c.is_alphanumeric() || matches!(c, '.' | '_' | '-')));
    }

    /// 실제 호스트에서 ps/proc 스캔이 이름을 잡는지 확인 — `cargo test -p ac-sources live_procscan -- --ignored --nocapture`
    #[test]
    #[ignore]
    fn live_procscan_finds_agent_processes() {
        let infos = scan_agent_process_details();
        eprintln!("infos: {}", infos.len());
        for i in &infos {
            eprintln!(
                "  {} pid={:?} cpu={:?} mem={:?} rss={:?}MB etime={:?} cwd={:?}",
                i.name, i.pid, i.cpu_pct, i.mem_pct, i.rss_mb, i.etime_seconds, i.cwd_base
            );
        }
        eprintln!("summary: {}", format_process_summary(&infos));
        assert!(
            !infos.is_empty(),
            "no agent processes detected on this host"
        );
    }
}
