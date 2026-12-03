//! The in-memory access token for a registered worker.

use std::path::PathBuf;
use std::time::{Duration, Instant};

use iki_protocol::{
    RegisterIn, RegisteredOut, WorkerRotateIn, WorkerTokenIn, WorkerTokenOut, paths,
};
use serde_json::Value;
use ureq::Agent;

use crate::identity::identity_token;
use crate::keys::{Key, now};
use crate::token::{Replacement, Saved, load_any, save};
use crate::{Error, worker_agent};

const ROTATE_AFTER: u64 = 90 * 24 * 60 * 60;
const REFRESH_MARGIN: u64 = 30;

pub(crate) struct Session {
    state: Saved,
    key: Key,
    file: Option<PathBuf>,
    access: Option<Access>,
}

struct Access {
    token: String,
    refresh_at: Instant,
}

impl Access {
    fn new(supplied: WorkerTokenOut) -> Result<Self, Error> {
        let seconds = u64::try_from(supplied.expires_in)
            .map_err(|_| Error::Transient("The token lifetime was invalid.".to_owned()))?;
        Ok(Self {
            token: supplied.access_token,
            refresh_at: Instant::now()
                + Duration::from_secs(seconds.saturating_sub(REFRESH_MARGIN)),
        })
    }
}

impl Session {
    pub(crate) fn open(saved: Saved, file: Option<PathBuf>) -> Result<Self, Error> {
        #[cfg(windows)]
        if file.is_some() && matches!(saved.key, crate::token::KeyLocation::File { .. }) {
            return Err(local(
                "A persistent Windows worker needs a TPM or DPAPI-wrapped key.",
            ));
        }
        let key = Key::open(&saved.key).map_err(local)?;
        if key.fingerprint() != saved.fingerprint {
            return Err(Error::Unauthorized(
                "The worker key's fingerprint changed.".to_owned(),
            ));
        }
        Ok(Self {
            key,
            state: saved,
            file,
            access: None,
        })
    }

    fn remember(&mut self, state: Saved) -> Result<(), Error> {
        if let Some(file) = &self.file {
            save(file, &state).map_err(local)?;
        }
        self.state = state;
        Ok(())
    }

    fn exchange(&self, agent: &Agent, key: &Key) -> Result<Access, Error> {
        let url = format!("{}{}", self.state.url, paths::TOKEN);
        let body = WorkerTokenIn {
            worker_id: self.state.id.clone(),
            assertion: key.assertion(&self.state.id, &url).map_err(local)?,
            identity: self
                .state
                .federation
                .as_ref()
                .map(|_| identity_token())
                .transpose()?,
        };
        let proof = key.proof("POST", &url, None, None).map_err(local)?;
        let token = crate::read(agent.post(&url).header("DPoP", proof).send_json(&body))?
            .ok_or_else(|| Error::Transient("The token exchange returned no token.".to_owned()))?;
        Access::new(token)
    }

    fn use_replacement(&mut self, key: Key, replacement: Replacement) -> Result<(), Error> {
        let updated = Saved {
            key: replacement.key,
            fingerprint: replacement.fingerprint,
            created: replacement.created,
            replacement: None,
            ..self.state.clone()
        };
        let old = self.state.key.clone();
        self.remember(updated)?;
        self.key = key;
        old.delete();
        Ok(())
    }

    fn ensure_access(&mut self, agent: &Agent) -> Result<(), Error> {
        if self
            .access
            .as_ref()
            .is_some_and(|access| Instant::now() < access.refresh_at)
        {
            return Ok(());
        }
        // A process can stop after the server commits the switch, before the state
        // file moves the replacement into place. First try that saved key.
        if let Some(replacement) = self.state.replacement.clone() {
            let key = Key::open(&replacement.key).map_err(local)?;
            match self.exchange(agent, &key) {
                Ok(access) => {
                    self.use_replacement(key, replacement)?;
                    self.access = Some(access);
                    return Ok(());
                }
                Err(Error::Unauthorized(_)) => {}
                Err(error) => return Err(error),
            }
        }
        let access = self.exchange(agent, &self.key)?;
        self.access = Some(access);

        if now().map_err(local)?.saturating_sub(self.state.created) >= ROTATE_AFTER
            && self.rotate(agent).is_err()
            && let Some(replacement) = self.state.replacement.clone()
        {
            // A lost reply may be hiding a completed switch. Recover it before sending
            // any work with credentials the server may already have invalidated.
            let previous = self.access.take();
            let key = Key::open(&replacement.key).map_err(local)?;
            match self.exchange(agent, &key) {
                Ok(access) => {
                    self.use_replacement(key, replacement)?;
                    self.access = Some(access);
                }
                Err(Error::Unauthorized(_)) => self.access = previous,
                Err(error) => return Err(error),
            }
        }
        Ok(())
    }

    fn rotate(&mut self, agent: &Agent) -> Result<(), Error> {
        let (replacement, key) = if let Some(pending) = self.state.replacement.clone() {
            let key = Key::open(&pending.key).map_err(local)?;
            (pending, key)
        } else {
            let (location, key) = Key::generate(self.file.is_some()).map_err(local)?;
            let plan = Replacement {
                key: location,
                fingerprint: key.fingerprint(),
                created: now().map_err(local)?,
            };
            self.remember(Saved {
                replacement: Some(plan.clone()),
                ..self.state.clone()
            })?;
            (plan, key)
        };
        let access = self.access.as_ref().ok_or_else(|| {
            Error::Unauthorized("Rotation needs a current worker access token.".to_owned())
        })?;
        let url = format!("{}{}", self.state.url, paths::KEYS_ROTATE);
        let audience = format!("{url}#{}", replacement.fingerprint);
        let proof = self
            .key
            .proof("POST", &url, Some(&access.token), None)
            .map_err(local)?;
        let body = WorkerRotateIn {
            public_key: serde_json::from_value(key.jwk().clone()).map_err(local)?,
            authorization: self
                .key
                .assertion(&self.state.id, &audience)
                .map_err(local)?,
            possession: key.assertion(&self.state.id, &audience).map_err(local)?,
        };
        crate::read::<Value>(
            agent
                .post(&url)
                .header("Authorization", format!("DPoP {}", access.token))
                .header("DPoP", proof)
                .send_json(&body),
        )?;
        // Invalidate the old local token as soon as the server confirmed the rotation.
        self.access = None;
        self.use_replacement(key, replacement)?;
        self.access = Some(self.exchange(agent, &self.key)?);
        Ok(())
    }

    pub(crate) fn headers(
        &mut self,
        agent: &Agent,
        method: &str,
        url: &str,
    ) -> Result<(String, Option<String>), Error> {
        self.ensure_access(agent)?;
        if self.access.is_none() {
            self.ensure_access(agent)?;
        }
        let access = self.access.as_ref().ok_or_else(|| {
            Error::Unauthorized("The server did not grant a worker access token.".to_owned())
        })?;
        let proof = self
            .key
            .proof(method, url, Some(&access.token), None)
            .map_err(local)?;
        Ok((format!("DPoP {}", access.token), Some(proof)))
    }
}

pub(crate) fn local(error: impl std::fmt::Display) -> Error {
    Error::Unauthorized(error.to_string())
}

/// Enroll a new worker with a bootstrap credential and keep its key. Only the new public
/// key and proof cross the network.
/// # Errors
/// Returns an error for a refused enrollment, an unsafe state file, or a key store failure.
pub fn enroll(
    url: &str,
    token: &str,
    body: &RegisterIn,
    file: Option<&std::path::Path>,
) -> Result<(Saved, RegisteredOut), Error> {
    register(url, token, body, file, None)
}

/// Enroll using the current machine's platform identity and a local proof key.
/// # Errors
/// Returns an error when the platform or Iki declines the enrollment.
pub fn federate(
    url: &str,
    federation: &str,
    body: &RegisterIn,
    file: Option<&std::path::Path>,
) -> Result<(Saved, RegisteredOut), Error> {
    register(url, &identity_token()?, body, file, Some(federation))
}

fn register(
    url: &str,
    credential: &str,
    body: &RegisterIn,
    file: Option<&std::path::Path>,
    federation: Option<&str>,
) -> Result<(Saved, RegisteredOut), Error> {
    let pending = file.and_then(load_any).filter(|saved| {
        saved.id.is_empty() && saved.url == url && saved.federation.as_deref() == federation
    });
    let (pending, key) = if let Some(pending) = pending {
        let key = Key::open(&pending.key).map_err(local)?;
        if key.fingerprint() != pending.fingerprint {
            return Err(local("The enrollment key's fingerprint changed."));
        }
        (pending, key)
    } else {
        let (location, key) = Key::generate(file.is_some()).map_err(local)?;
        let pending = Saved {
            url: url.to_owned(),
            id: String::new(),
            key: location,
            federation: federation.map(str::to_owned),
            fingerprint: key.fingerprint(),
            created: now().map_err(local)?,
            replacement: None,
        };
        if let Some(file) = file {
            save(file, &pending).map_err(local)?;
        }
        (pending, key)
    };
    let endpoint = format!(
        "{url}{}",
        if federation.is_some() {
            paths::FEDERATE
        } else {
            paths::REGISTER
        }
    );
    let mut body = serde_json::to_value(body).map_err(local)?;
    if let Some(federation) = federation {
        body["federation_id"] = federation.into();
        body["identity"] = credential.into();
    }
    let body = serde_json::to_vec(&body).map_err(local)?;
    let proof = key
        .proof("POST", &endpoint, Some(credential), Some(&body))
        .map_err(local)?;
    let agent = worker_agent()?;
    let request = agent
        .post(&endpoint)
        .header("DPoP", proof)
        .header("Content-Type", "application/json");
    let request = if federation.is_some() {
        request
    } else {
        request.header("Authorization", format!("Bearer {credential}"))
    };
    let registered: RegisteredOut = crate::read(request.send(body))?
        .ok_or_else(|| Error::Transient("The server returned an empty enrollment.".to_owned()))?;
    if registered.key_fingerprint != pending.fingerprint {
        return Err(local(
            "The server reported a different registration fingerprint.",
        ));
    }
    let saved = Saved {
        id: registered.id.clone(),
        ..pending
    };
    if let Some(file) = file {
        save(file, &saved).map_err(local)?;
    }
    Ok((saved, registered))
}
