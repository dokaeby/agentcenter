//! 호스트 헬스 지표 — Python `collect_host_health` 포팅.
//!
//! cpu/mem/disk 각 항목은 독립 best-effort — 수집 불가 항목은 키 자체가
//! 빠진다. 값은 수치만(프롬프트·경로·프로세스 정보 금지).

use serde_json::{Map, Value};

pub const HEALTH_SECONDS_ENV: &str = "AGENTCENTER_LOCAL_HEALTH_SECONDS";
const HEALTH_DEFAULT_SECONDS: f64 = 300.0;

/// AGENTCENTER_LOCAL_HEALTH_SECONDS → 초. 0 이하이면 해제(Python과 동일).
pub fn health_seconds() -> f64 {
    let raw = std::env::var(HEALTH_SECONDS_ENV).unwrap_or_default();
    if raw.trim().is_empty() {
        return HEALTH_DEFAULT_SECONDS;
    }
    match raw.trim().parse::<f64>() {
        Ok(v) => v,
        // ac-sources는 로깅 계층이 없어 조용히 폴백(Python은 warning).
        Err(_) => HEALTH_DEFAULT_SECONDS,
    }
}

/// 수집 가능한 모든 지표 — Python은 부분 dict를 반환하므로 여기서도
/// 비어있지 않은 항목만 채운 Map을 돌려준다.
pub fn collect_host_health() -> Map<String, Value> {
    #[cfg(windows)]
    {
        windows_metrics()
    }
    #[cfg(not(windows))]
    {
        let mut out = Map::new();
        cpu_metrics(&mut out);
        mem_metrics(&mut out);
        disk_metrics(&mut out);
        out
    }
}

/// Windows — loadavg//proc/vm_stat/df가 없으므로 CIM 한 번 호출로
/// cpu·mem·disk를 함께 가져온다(300s 주기라 spawn 비용 무시 가능).
/// load1에 해당하는 지표는 Windows에 없어 생략한다.
#[cfg(windows)]
fn windows_metrics() -> Map<String, Value> {
    let mut out = Map::new();
    let script = concat!(
        "$os = Get-CimInstance Win32_OperatingSystem; ",
        "$cpu = (Get-CimInstance Win32_Processor | ",
        "Measure-Object LoadPercentage -Average).Average; ",
        "$disk = Get-CimInstance Win32_LogicalDisk -Filter \"DeviceID='$env:SystemDrive'\"; ",
        "[pscustomobject]@{ ",
        "cpu_load=$cpu; cpu_count=[int]$env:NUMBER_OF_PROCESSORS; ",
        "mem_total_mb=[math]::Round($os.TotalVisibleMemorySize/1024,1); ",
        "mem_avail_mb=[math]::Round($os.FreePhysicalMemory/1024,1); ",
        "disk_size_gb=[math]::Round($disk.Size/1GB,1); ",
        "disk_free_gb=[math]::Round($disk.FreeSpace/1GB,1) ",
        "} | ConvertTo-Json -Compress"
    );
    let Some(json) = crate::procscan::powershell_json(script) else {
        return out;
    };
    let num = |k: &str| json.get(k).and_then(|v| v.as_f64());
    if let Some(load) = num("cpu_load") {
        if load.is_finite() {
            put(&mut out, "cpu_load_pct", (load * 10.0).round() / 10.0);
        }
    }
    if let Some(n) = num("cpu_count") {
        if n > 0.0 {
            out.insert("cpu_count".to_string(), Value::from(n as u64));
        }
    }
    if let (Some(total), Some(avail)) = (num("mem_total_mb"), num("mem_avail_mb")) {
        if total > 0.0 {
            put(&mut out, "mem_total_mb", (total * 10.0).round() / 10.0);
            put(
                &mut out,
                "mem_used_pct",
                (((total - avail) / total) * 1000.0).round() / 10.0,
            );
        }
    }
    if let (Some(size), Some(free)) = (num("disk_size_gb"), num("disk_free_gb")) {
        if size > 0.0 {
            put(
                &mut out,
                "disk_used_pct",
                (((size - free) / size) * 1000.0).round() / 10.0,
            );
            put(&mut out, "disk_total_gb", (size * 10.0).round() / 10.0);
        }
    }
    out
}

fn put(map: &mut Map<String, Value>, key: &str, value: f64) {
    // Python round(x, n) 대응 — JSON 수치로는 표시 자릿수만 맞추면 충분.
    map.insert(key.to_string(), Value::from(value));
}

/// load average + cpu 수 — Python `os.getloadavg`+`os.cpu_count` 대응.
#[cfg(not(windows))]
fn cpu_metrics(out: &mut Map<String, Value>) {
    let Some(load1) = loadavg1() else { return };
    let ncpu = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1);
    put(out, "load1", (load1 * 100.0).round() / 100.0);
    out.insert("cpu_count".to_string(), Value::from(ncpu as u64));
    // load1/cpu_count를 대략적 포화율(%)로 환산 — 100% 초과도 허용.
    put(
        out,
        "cpu_load_pct",
        (load1 / ncpu as f64 * 1000.0).round() / 10.0,
    );
}

/// Linux /proc/loadavg 첫 필드, macOS `sysctl -n vm.loadavg`("{ a b c }").
#[cfg(not(windows))]
fn loadavg1() -> Option<f64> {
    #[cfg(target_os = "linux")]
    if let Ok(text) = std::fs::read_to_string("/proc/loadavg") {
        return text.split_whitespace().next()?.parse().ok();
    }
    if cfg!(target_os = "macos") {
        let out = std::process::Command::new("sysctl")
            .args(["-n", "vm.loadavg"])
            .output()
            .ok()?;
        if !out.status.success() {
            return None;
        }
        let text = String::from_utf8_lossy(&out.stdout);
        // "{ 2.77 2.97 2.59 }" — 첫 번째 수치 토큰.
        return text
            .split_whitespace()
            .find_map(|tok| tok.parse::<f64>().ok().filter(|v| v.is_finite()));
    }
    None
}

/// Linux /proc/meminfo → MemTotal/MemAvailable.
#[cfg(not(windows))]
fn meminfo_metrics(out: &mut Map<String, Value>) -> bool {
    let Ok(text) = std::fs::read_to_string("/proc/meminfo") else {
        return false;
    };
    let mut vals = std::collections::HashMap::new();
    for line in text.lines() {
        let Some((key, rest)) = line.split_once(':') else {
            continue;
        };
        if let Some(first) = rest.split_whitespace().next() {
            if let Ok(v) = first.parse::<i64>() {
                vals.insert(key.trim().to_string(), v);
            }
        }
    }
    let total_kb = vals.get("MemTotal").copied().unwrap_or(0);
    if total_kb <= 0 {
        return false;
    }
    let avail_kb = vals.get("MemAvailable").copied().unwrap_or(0);
    put(
        out,
        "mem_total_mb",
        (total_kb as f64 / 1024.0 * 10.0).round() / 10.0,
    );
    if avail_kb > 0 {
        put(
            out,
            "mem_used_pct",
            ((total_kb - avail_kb) as f64 / total_kb as f64 * 1000.0).round() / 10.0,
        );
    }
    true
}

/// macOS vm_stat + sysctl hw.memsize — Python `_vm_stat_metrics` 포팅.
/// used ≈ active + wired + compressor 페이지(공식 pressure와 다른 근사치).
#[cfg(not(windows))]
fn vm_stat_metrics(out: &mut Map<String, Value>) -> bool {
    let stat = std::process::Command::new("vm_stat").output().ok();
    let mem = std::process::Command::new("sysctl")
        .args(["-n", "hw.memsize"])
        .output()
        .ok();
    let (Some(stat), Some(mem)) = (stat, mem) else {
        return false;
    };
    if !stat.status.success() || !mem.status.success() {
        return false;
    }
    let total_bytes: i64 = String::from_utf8_lossy(&mem.stdout)
        .lines()
        .next()
        .and_then(|l| l.trim().parse().ok())
        .unwrap_or(0);
    if total_bytes <= 0 {
        return false;
    }
    let stat_text = String::from_utf8_lossy(&stat.stdout);
    // "page size of 16384 bytes" — 없으면 16384(Python과 동일 폴백).
    let page_size = stat_text
        .split("page size of ")
        .nth(1)
        .and_then(|rest| rest.split_whitespace().next())
        .and_then(|n| n.parse::<i64>().ok())
        .unwrap_or(16384);
    if page_size <= 0 {
        return false;
    }
    let mut pages = std::collections::HashMap::new();
    for line in stat_text.lines() {
        let Some((key, rest)) = line.split_once(':') else {
            continue;
        };
        // "760018." → 760018 — 콤마·마침표 제거 후 첫 토큰.
        let num = rest
            .trim()
            .trim_end_matches('.')
            .replace(',', "")
            .split_whitespace()
            .next()
            .and_then(|n| n.parse::<i64>().ok());
        if let Some(n) = num {
            pages.insert(key.trim().to_lowercase(), n);
        }
    }
    let used_pages = pages.get("pages active").copied().unwrap_or(0)
        + pages.get("pages wired down").copied().unwrap_or(0)
        + pages
            .get("pages occupied by compressor")
            .copied()
            .unwrap_or(0);
    let total_pages = total_bytes / page_size;
    if total_pages <= 0 {
        return false;
    }
    put(
        out,
        "mem_total_mb",
        (total_bytes as f64 / (1024.0 * 1024.0) * 10.0).round() / 10.0,
    );
    put(
        out,
        "mem_used_pct",
        ((used_pages as f64 / total_pages as f64) * 1000.0)
            .round()
            .min(1000.0)
            / 10.0,
    );
    true
}

#[cfg(not(windows))]
fn mem_metrics(out: &mut Map<String, Value>) {
    // Linux /proc/meminfo 우선, 없으면 macOS vm_stat 경로(Python과 동일 순서).
    let _ = meminfo_metrics(out) || vm_stat_metrics(out);
}

/// `df -kP /` — POSIX 출력의 1024-blocks/Used/Available 컬럼.
/// Python shutil.disk_usage 대응: used = total - available(f_bavail).
#[cfg(not(windows))]
fn disk_metrics(out: &mut Map<String, Value>) {
    let Ok(result) = std::process::Command::new("df").args(["-kP", "/"]).output() else {
        return;
    };
    if !result.status.success() {
        return;
    }
    let text = String::from_utf8_lossy(&result.stdout);
    let Some(line) = text.lines().nth(1) else {
        return;
    };
    let fields: Vec<&str> = line.split_whitespace().collect();
    // Filesystem 1024-blocks Used Available Capacity Mounted-on
    if fields.len() < 6 {
        return;
    }
    let (Ok(total_kb), Ok(avail_kb)) = (fields[1].parse::<f64>(), fields[3].parse::<f64>()) else {
        return;
    };
    if total_kb <= 0.0 {
        return;
    }
    let used_kb = (total_kb - avail_kb).max(0.0);
    put(
        out,
        "disk_used_pct",
        (used_kb / total_kb * 1000.0).round() / 10.0,
    );
    put(
        out,
        "disk_total_gb",
        (total_kb * 1024.0 / (1024.0 * 1024.0 * 1024.0) * 10.0).round() / 10.0,
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn collect_returns_only_numeric_values() {
        let metrics = collect_host_health();
        for (k, v) in &metrics {
            assert!(v.is_number(), "metric {k} must be numeric, got {v}");
        }
        assert!(metrics.len() <= 32);
    }

    #[test]
    #[ignore]
    fn live_collect_reports_this_host() {
        let metrics = collect_host_health();
        eprintln!("{metrics:?}");
        assert!(metrics.contains_key("cpu_count"));
    }
}
