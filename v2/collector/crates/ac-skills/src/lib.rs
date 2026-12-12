//! Local skill inventory and safe path resolution.

pub mod inventory;
pub mod ops;
pub mod pathjail;

pub use inventory::{package_digest, scan_source, SkillItem, SkillSource};
pub use ops::{run_op, OpOutcome, OpStatus};
pub use pathjail::{resolve_skill_path, PathJailError};
