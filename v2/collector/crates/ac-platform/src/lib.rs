//! Platform boundaries: credential storage and default paths.
//!
//! Phase 1 (macOS) stores the credential in a 0600 file under the config dir.
//! Keychain/Credential Manager integration lands with the Windows/Linux phases.

pub mod credential;
pub mod machineid;
pub mod paths;

pub use credential::{Credential, CredentialStore};
pub use machineid::machine_fingerprint;
