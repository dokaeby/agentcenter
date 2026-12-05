//! Local session sources. Phase 1 ships the Claude Code JSONL source.
//!
//! 파서는 순수 함수, 파일 IO는 `scan_claude_dir`에만 둔다.

pub mod claude;
pub mod opencode;

pub use claude::{
    diff_claude, diff_snapshots, redact_secrets, scan_claude_dir, ClaudeDiff, Snapshot, ToolStep,
};
pub use opencode::{scan_opencode_db, OPENCODE_CLIENT, OPENCODE_PREFIX};
