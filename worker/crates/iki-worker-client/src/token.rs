//! Saved worker credentials, shared by the compute worker and the collector.

use serde::{Deserialize, Serialize};
use std::io::Write;
use std::path::Path;

/// What `IKI_WORKER_STATE` holds: the worker's own token, for the server it's for.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Saved {
    /// The server this token belongs to.
    pub url: String,
    /// The worker ID on that server.
    pub id: String,
    /// The worker credential.
    pub token: String,
}

/// The saved token, whichever server it's for.
#[must_use]
pub fn load_any(path: &Path) -> Option<Saved> {
    let text = std::fs::read(path).ok()?;
    serde_json::from_slice::<Saved>(&text).ok()
}

/// Writes the token where only this user can read it, replacing the file in one step.
///
/// # Errors
/// Returns an I/O error if the state file cannot be written or replaced.
pub fn save(path: &Path, saved: &Saved) -> std::io::Result<()> {
    if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty()) {
        std::fs::create_dir_all(dir)?;
    }
    let partial = path.with_extension("partial");
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let mut file = options.open(&partial)?;
    file.write_all(&serde_json::to_vec(saved).map_err(std::io::Error::other)?)?;
    file.sync_all()?;
    drop(file);
    std::fs::rename(partial, path)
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
