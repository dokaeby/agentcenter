//! Shared domain types: events, run status, errors.

pub mod civil;
pub mod error;
pub mod event;

pub use civil::{civil_from_days, days_from_civil};
pub use error::CollectorError;
pub use event::{
    event_id, EventEnvelope, EventPayload, EventType, RunStatus, TaskItemWire, TaskPhaseWire,
    TaskSnapshotWire, Usage,
};
