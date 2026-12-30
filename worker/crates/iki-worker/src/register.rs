//! Registering a self-hosted worker (ADR 0112).
//!
//! A Compute admin makes a registration token for some teams' machines, with the labels
//! they get. `iki-worker register --url <server> --token-file <path>` registers this
//! machine with it once, as GitHub's `config.sh --url --token` does, and saves the
//! worker's key where only this user can read it. `iki-worker start` then needs
//! nothing else. `iki-worker deregister` revokes it and forgets the token.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use iki_protocol::{Capacity, RegisterIn, paths};

use crate::api::{self, Api, Error};
use crate::worker;

/// What to say to someone who ran a command self-hosted workers replaced.
pub const NO_SIGN_IN: &str = "iki-worker no longer signs in as you: a Compute admin \
    registers each machine that runs runs for a team. Ask them for a registration token \
    (Compute → Workers), then run iki-worker register --url https://iki.example.com \
    --token-file registration.txt on this machine.";

/// Where a registered worker keeps its token unless `IKI_WORKER_STATE` says: the user's
/// configuration directory, as the Iki CLI and `gh` do.
pub fn default_state_file(var: &dyn Fn(&str) -> Option<String>) -> Option<PathBuf> {
    let set = |name: &str| {
        var(name)
            .filter(|v| !v.trim().is_empty())
            .map(PathBuf::from)
    };
    let dir = if cfg!(windows) {
        set("APPDATA")?
    } else {
        set("XDG_CONFIG_HOME").or_else(|| set("HOME").map(|home| home.join(".config")))?
    };
    Some(dir.join("iki").join("worker.json"))
}

/// What `register` needs.
pub struct Options {
    pub url: String,
    pub token: String,
    pub state_file: PathBuf,
    pub name: String,
    pub capacity: Capacity,
}

fn tell(text: &str) {
    let _ = writeln!(std::io::stderr().lock(), "{text}");
}

/// Registers this machine and prints the public fingerprint for approval.
pub fn register(options: &Options) -> Result<(), String> {
    if worker::load_any(&options.state_file).is_some_and(|saved| !saved.id.is_empty()) {
        return Err(
            "This machine already has a worker. Deregister it before enrolling again.".to_owned(),
        );
    }
    let body = RegisterIn {
        collection_only: None,
        capacity: options.capacity.clone(),
        name: options.name.clone(),
        hostname: iki_worker_client::hostname(),
        operating_system: std::env::consts::OS.to_owned(),
        plugins: Vec::new(),
        version: env!("CARGO_PKG_VERSION").to_owned(),
    };
    let (saved, registered) = api::retrying(Instant::now() + Duration::from_secs(60), || {
        iki_worker_client::enroll(
            &options.url,
            &options.token,
            &body,
            Some(&options.state_file),
        )
    })
    .map_err(|error| worker::couldnt("Couldn't register with", &options.url, &error))?;
    tell(&format!(
        "Registered {} with {} as a {} worker. Status: {}. Key fingerprint: {}.",
        options.name, options.url, registered.tier, registered.admission, saved.fingerprint,
    ));
    Ok(())
}

/// Show the saved public fingerprint even before the server approves the machine.
pub fn status(state_file: &Path) -> Result<(), String> {
    let saved = worker::load_any(state_file).ok_or("This machine has no worker registration.")?;
    tell(&format!(
        "Worker {} at {}. Key fingerprint: {}.",
        saved.id, saved.url, saved.fingerprint
    ));
    Ok(())
}

/// Deregisters this machine's worker and forgets its key reference.
pub fn deregister(state_file: &Path) -> Result<(), String> {
    let Some(saved) = worker::load_any(state_file) else {
        tell("This machine has no worker registered.");
        return Ok(());
    };
    if !saved.id.is_empty() {
        let api = Api::registered(saved.clone(), Some(state_file.to_owned()))
            .map_err(|error| error.to_string())?;
        match api.post::<_, serde_json::Value>(paths::DEREGISTER, &serde_json::json!({})) {
            Ok(_) | Err(Error::Unauthorized(_)) => {}
            Err(error) => {
                return Err(format!("Couldn't deregister from {}: {error}", saved.url));
            }
        }
    }
    std::fs::remove_file(state_file).map_err(|error| {
        format!(
            "Couldn't remove the registration at {}: {error}",
            state_file.display()
        )
    })?;
    tell(&format!("Deregistered from {}.", saved.url));
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;

    use super::*;

    fn env(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<String> {
        let map: HashMap<String, String> = pairs
            .iter()
            .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
            .collect();
        move |name| map.get(name).cloned()
    }

    #[test]
    #[cfg(unix)]
    fn keeps_its_token_in_the_users_configuration() {
        assert_eq!(
            default_state_file(&env(&[("HOME", "/home/ada")])),
            Some(PathBuf::from("/home/ada/.config/iki/worker.json"))
        );
        assert_eq!(
            default_state_file(&env(&[("HOME", "/home/ada"), ("XDG_CONFIG_HOME", "/cfg")])),
            Some(PathBuf::from("/cfg/iki/worker.json"))
        );
        assert_eq!(default_state_file(&env(&[])), None);
    }

    #[test]
    fn says_where_signing_in_went() {
        assert!(NO_SIGN_IN.contains("iki-worker register --url"));
        assert!(NO_SIGN_IN.contains("Compute admin"));
    }
}
