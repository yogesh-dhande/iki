//! Registration state and bootstrap credentials for both kinds of self-hosted workers.

use serde::{Deserialize, Serialize};
use std::io::Write;
use std::path::{Path, PathBuf};

pub use crate::keys::KeyLocation;
use crate::keys::random_id;

/// A replacement key saved before asking the server to switch keys.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Replacement {
    /// The replacement's location.
    pub key: KeyLocation,
    /// The replacement's fingerprint.
    pub fingerprint: String,
    /// Seconds since the Unix epoch when the replacement was made.
    pub created: u64,
}

/// Where to find the registered worker's key. Access tokens live in memory.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Saved {
    /// The server this registration belongs to.
    pub url: String,
    /// A server worker ID. Empty while an enrollment is in flight.
    pub id: String,
    /// OIDC federation used for enrollment, when configured.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub federation: Option<String>,
    /// The private key or its platform handle.
    pub key: KeyLocation,
    /// The public fingerprint reported to the operator.
    pub fingerprint: String,
    /// Seconds since the Unix epoch when the key was made.
    pub created: u64,
    /// A key whose rotation could have committed before the last process stopped.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub replacement: Option<Replacement>,
}

/// Load this account's saved registration.
#[must_use]
pub fn load_any(path: &Path) -> Option<Saved> {
    let file = std::fs::File::open(path).ok()?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if file.metadata().ok()?.permissions().mode() & 0o077 != 0 {
            return None;
        }
    }
    serde_json::from_reader(file).ok()
}

/// Writes the registration atomically. Fallback private keys live in this 0600 file.
/// # Errors
/// Returns an I/O error if the worker cannot write or replace its state.
pub fn save(path: &Path, saved: &Saved) -> std::io::Result<()> {
    if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty()) {
        std::fs::create_dir_all(dir)?;
    }
    let partial = path.with_extension(format!(
        "{}.partial",
        random_id().map_err(|error| std::io::Error::other(error.0))?,
    ));
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let write = || -> std::io::Result<()> {
        let mut file = options.open(&partial)?;
        file.write_all(&serde_json::to_vec(saved).map_err(std::io::Error::other)?)?;
        file.sync_all()?;
        drop(file);
        std::fs::rename(&partial, path)
    };
    let result = write();
    if result.is_err() {
        let _ = std::fs::remove_file(partial);
    }
    result
}

/// Read a bootstrap token from an explicit file, a configured file, or the environment.
/// # Errors
/// Returns an error when a configured file is unreadable.
pub fn registration_token(
    file: Option<&Path>,
    var: &dyn Fn(&str) -> Option<String>,
) -> Result<Option<String>, String> {
    let fallback = var("IKI_REGISTRATION_TOKEN_FILE").map(PathBuf::from);
    let value = match file.or(fallback.as_deref()) {
        Some(path) => Some(std::fs::read_to_string(path).map_err(|error| {
            format!(
                "Couldn't read the registration token file {}: {error}",
                path.display()
            )
        })?),
        None => var("IKI_REGISTRATION_TOKEN"),
    };
    Ok(value
        .map(|token| token.trim().to_owned())
        .filter(|token| !token.is_empty()))
}

const URL_RULE: &str = "IKI_URL must be the server's https:// address, such as \
    https://iki.example.com (plain http:// is allowed only for localhost).";

/// The server's base URL, or why it's not acceptable. Plain HTTP would send the worker's
/// token and every result in the clear, so it's allowed only on this machine, unless
/// `allow_http` (a development cluster) says otherwise.
///
/// # Errors
/// Returns a message if the server address or transport is unsuitable.
pub fn server_url(raw: &str, allow_http: bool) -> Result<String, String> {
    let url = raw.trim().trim_end_matches('/');
    let (scheme, rest) = url.split_once("://").ok_or(URL_RULE)?;
    let authority = rest.split(['/', '?', '#']).next().unwrap_or_default();
    if authority.is_empty() || authority.contains('@') {
        return Err(URL_RULE.to_owned());
    }
    let host = if let Some(bracketed) = authority.strip_prefix('[') {
        bracketed.split(']').next().unwrap_or_default()
    } else {
        authority.split(':').next().unwrap_or_default()
    };
    match scheme.to_ascii_lowercase().as_str() {
        "https" => Ok(url.to_owned()),
        "http" if allow_http || matches!(host, "localhost" | "127.0.0.1" | "::1") => {
            Ok(url.to_owned())
        }
        _ => Err(URL_RULE.to_owned()),
    }
}
