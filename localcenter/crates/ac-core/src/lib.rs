//! Shared domain types: events, run status, errors.

pub mod error;
pub mod event;

pub use error::CollectorError;
pub use event::{event_id, EventEnvelope, EventPayload, EventType, RunStatus, Usage};
