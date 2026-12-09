//! Skill directory inventory — mirrors the Python collector's sync payload.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::SystemTime;

use chrono::{TimeZone, Utc};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SkillItem {
    pub name: String,
    pub relpath: String,
    pub enabled: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub description: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub version: Option<String>,
    #[serde(default)]
    pub allowed_tools: Vec<String>,
    pub file_count: u64,
    pub size_bytes: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mtime: Option<String>,
    pub has_skill_md: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub parse_error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SkillSource {
    pub id: String,
    pub path: String,
    pub reachable: bool,
    pub skills: Vec<SkillItem>,
}

fn rfc3339(time: SystemTime) -> Option<String> {
    time.duration_since(SystemTime::UNIX_EPOCH)
        .ok()
        .and_then(|d| {
            Utc.timestamp_opt(d.as_secs() as i64, d.subsec_nanos())
                .single()
        })
        .map(|t| t.to_rfc3339_opts(chrono::SecondsFormat::Millis, true))
}

fn frontmatter(text: &str) -> (Option<String>, Option<String>, Vec<String>) {
    let mut name = None;
    let mut description = None;
    let mut tools = Vec::new();
    let mut lines = text.lines();
    if lines.next().map(str::trim) != Some("---") {
        return (name, description, tools);
    }
    for line in lines {
        let line = line.trim();
        if line == "---" {
            break;
        }
        if let Some(v) = line.strip_prefix("name:") {
            name = Some(v.trim().trim_matches('"').to_string());
        } else if let Some(v) = line.strip_prefix("description:") {
            description = Some(v.trim().trim_matches('"').to_string());
        } else if let Some(v) = line.strip_prefix("allowed-tools:") {
            tools = v
                .trim()
                .trim_start_matches('[')
                .trim_end_matches(']')
                .split(',')
                .map(|s| s.trim().trim_matches('"').to_string())
                .filter(|s| !s.is_empty())
                .collect();
        }
    }
    (name, description, tools)
}

/// 디렉터리 중첩 깊이 상한 — 비정상적으로 깊은 트리의 스택 고갈 방지.
/// 상한을 넘는 디렉터리는 크기 집계에서 제외한다.
const MAX_DIR_DEPTH: usize = 64;

fn dir_stats(root: &Path) -> (u64, u64) {
    let (mut count, mut size) = (0u64, 0u64);
    // 재귀 대신 명시 스택 — 깊이 상한으로 순회 범위를 제한한다.
    let mut stack = vec![(root.to_path_buf(), 0usize)];
    while let Some((dir, depth)) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let Ok(meta) = entry.metadata() else { continue };
            if meta.file_type().is_symlink() {
                continue;
            }
            if meta.is_dir() {
                if depth < MAX_DIR_DEPTH {
                    stack.push((entry.path(), depth + 1));
                }
            } else {
                count += 1;
                size += meta.len();
            }
        }
    }
    (count, size)
}

pub fn scan_skill_dir(dir: &Path, enabled: bool, relpath: &str) -> SkillItem {
    let name = dir
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or(relpath)
        .to_string();
    let skill_md = dir.join("SKILL.md");
    let (mut description, version, mut allowed_tools) = (None, None, Vec::new());
    let mut parse_error = None;
    let mut has_skill_md = false;
    if let Ok(text) = fs::read_to_string(&skill_md) {
        has_skill_md = true;
        let (fm_name, fm_desc, tools) = frontmatter(&text);
        description = fm_desc.or(fm_name);
        allowed_tools = tools;
    } else if skill_md.exists() {
        parse_error = Some("SKILL.md could not be read".into());
    }
    let (file_count, size_bytes) = dir_stats(dir);
    let mtime = fs::metadata(dir)
        .and_then(|m| m.modified())
        .ok()
        .and_then(rfc3339);
    SkillItem {
        name,
        relpath: relpath.to_string(),
        enabled,
        description,
        version,
        allowed_tools,
        file_count,
        size_bytes,
        mtime,
        has_skill_md,
        parse_error,
    }
}

fn scan_children(root: &Path, enabled: bool, prefix: &str) -> Vec<SkillItem> {
    let mut out = Vec::new();
    let Ok(entries) = fs::read_dir(root) else {
        return out;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() || !meta.is_dir() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if name.starts_with('.') {
            continue;
        }
        let relpath = if prefix.is_empty() {
            name.to_string()
        } else {
            format!("{prefix}/{name}")
        };
        out.push(scan_skill_dir(&path, enabled, &relpath));
    }
    out
}

pub fn scan_source(id: &str, root: &Path) -> SkillSource {
    if !root.is_dir() {
        return SkillSource {
            id: id.to_string(),
            path: root.display().to_string(),
            reachable: false,
            skills: Vec::new(),
        };
    }
    let mut skills = scan_children(root, true, "");
    skills.extend(scan_children(&root.join(".disabled"), false, ".disabled"));
    skills.sort_by(|a, b| a.relpath.cmp(&b.relpath));
    SkillSource {
        id: id.to_string(),
        path: root.display().to_string(),
        reachable: true,
        skills,
    }
}

/// 기본 스킬 루트(플랫폼 공통 홈 기준).
pub fn default_roots(home: &Path) -> Vec<(&'static str, PathBuf)> {
    vec![
        ("agents", home.join(".agents/skills")),
        ("claude", home.join(".claude/skills")),
        ("codex", home.join(".codex/skills")),
        ("devin", home.join(".config/devin/skills")),
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scans_skill_md_disabled_and_missing() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        fs::create_dir_all(root.join("ok")).unwrap();
        fs::write(
            root.join("ok/SKILL.md"),
            "---\nname: my-skill\ndescription: does things\nallowed-tools: [Read, Bash]\n---\nbody\n",
        )
        .unwrap();
        fs::create_dir_all(root.join(".disabled/off")).unwrap();
        fs::write(root.join(".disabled/off/SKILL.md"), "---\nname: off\n---\n").unwrap();
        fs::create_dir_all(root.join("empty")).unwrap();

        let source = scan_source("agents", root);
        assert!(source.reachable);
        assert_eq!(source.skills.len(), 3);
        let ok = source.skills.iter().find(|s| s.name == "ok").unwrap();
        assert!(ok.enabled && ok.has_skill_md);
        assert_eq!(ok.description.as_deref(), Some("does things"));
        assert_eq!(ok.allowed_tools, vec!["Read", "Bash"]);
        let off = source.skills.iter().find(|s| s.name == "off").unwrap();
        assert!(!off.enabled);
        assert_eq!(off.relpath, ".disabled/off");
        let empty = source.skills.iter().find(|s| s.name == "empty").unwrap();
        assert!(!empty.has_skill_md);
    }

    #[test]
    fn missing_root_is_unreachable() {
        let source = scan_source("agents", Path::new("/definitely/not/here"));
        assert!(!source.reachable);
        assert!(source.skills.is_empty());
    }

    #[test]
    fn dir_stats_stops_at_depth_limit() {
        let dir = tempfile::tempdir().unwrap();
        let mut deep = dir.path().to_path_buf();
        for _ in 0..(MAX_DIR_DEPTH + 2) {
            deep = deep.join("d");
        }
        fs::create_dir_all(&deep).unwrap();
        fs::write(deep.join("hidden.txt"), "x").unwrap();
        fs::write(dir.path().join("top.txt"), "x").unwrap();
        // hidden.txt는 깊이 상한 밖 — top.txt 1개만 집계된다.
        assert_eq!(dir_stats(dir.path()), (1, 1));
    }
}
