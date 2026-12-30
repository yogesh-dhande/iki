//! Calls to the server's worker API (ADR 0043), at the version of the protocol
//! `iki-protocol` speaks.
//!
//! HTTPS through rustls, checked against the operating system's certificates (with
//! `SSL_CERT_FILE` honoured on Linux), through `HTTPS_PROXY` when it's set. No redirects
//! are followed, so the token is only ever sent to the configured server.

use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

mod identity;
mod keys;
mod session;
pub mod token;
#[cfg(windows)]
pub mod windows_service;

pub use identity::federation_id;
pub use keys::hostname;
pub use session::{enroll, federate};

use serde::Serialize;
use serde::de::DeserializeOwned;
use ureq::Agent;
use ureq::tls::{ClientCert, PemItem, PrivateKey, RootCerts, TlsConfig, TlsProvider, parse_pem};

/// How a call failed, by what the worker should do about it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Error {
    /// 401: the token is missing, wrong or revoked. Nothing to do but stop.
    Unauthorized(String),
    /// 409 `stale_lease`: the worker doesn't hold this job any more. Drop it.
    Stale(String),
    /// Any other answer in the 400s: the request itself is wrong, so sending it again
    /// won't help.
    Refused {
        /// The HTTP status.
        status: u16,
        /// The API problem code.
        code: String,
        /// The API problem detail.
        detail: String,
        /// The whole problem body, for members such as `next_offset`.
        body: serde_json::Value,
    },
    /// The network, a timeout, 429 or the 500s: worth trying again shortly.
    Transient(String),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Unauthorized(detail) | Self::Stale(detail) | Self::Transient(detail) => {
                f.write_str(detail)
            }
            Self::Refused {
                status,
                code,
                detail,
                ..
            } => {
                write!(f, "{detail} ({status} {code})")
            }
        }
    }
}

/// A client for one server, with one token.
#[derive(Clone)]
pub struct Api {
    agent: Agent,
    base: String,
    credential: Credential,
}

#[derive(Clone)]
enum Credential {
    Plain(String),
    Key(Arc<Mutex<session::Session>>),
}

/// HTTPS as the worker makes it: rustls with the OS's certificates, `HTTPS_PROXY`, no
/// redirects, and every status answered rather than raised.
#[must_use]
pub fn agent_config() -> ureq::config::ConfigBuilder<ureq::typestate::AgentScope> {
    agent_with_certificate(None)
}

fn agent_with_certificate(
    certificate: Option<ClientCert>,
) -> ureq::config::ConfigBuilder<ureq::typestate::AgentScope> {
    let tls = TlsConfig::builder()
        .provider(TlsProvider::Rustls)
        .root_certs(RootCerts::PlatformVerifier)
        .client_cert(certificate)
        .unversioned_rustls_crypto_provider(Arc::new(rustls::crypto::aws_lc_rs::default_provider()))
        .build();
    Agent::config_builder()
        .tls_config(tls)
        .proxy(ureq::Proxy::try_from_env())
        .http_status_as_error(false)
        .max_redirects(0)
        .user_agent(concat!("iki-worker/", env!("CARGO_PKG_VERSION")))
        .timeout_connect(Some(Duration::from_secs(15)))
}

fn agent() -> Agent {
    agent_config()
        // The lease waits up to 30 seconds for work; anything slower than this is stuck.
        .timeout_global(Some(Duration::from_secs(60)))
        .build()
        .new_agent()
}

fn worker_agent() -> Result<Agent, Error> {
    let certificate = match (
        std::env::var_os("IKI_WORKER_TLS_CERT"),
        std::env::var_os("IKI_WORKER_TLS_KEY"),
    ) {
        (None, None) => None,
        (Some(chain), Some(key)) => {
            let raw_chain = std::fs::read(chain).map_err(session::local)?;
            let mut certificates = Vec::new();
            for item in parse_pem(&raw_chain) {
                if let PemItem::Certificate(item) = item.map_err(session::local)? {
                    certificates.push(item);
                }
            }
            if certificates.is_empty() {
                return Err(session::local(
                    "The worker TLS chain contains no certificates.",
                ));
            }
            let raw_key = std::fs::read(key).map_err(session::local)?;
            let key = PrivateKey::from_pem(&raw_key).map_err(session::local)?;
            Some(ClientCert::new_with_certs(&certificates, key))
        }
        _ => {
            return Err(session::local(
                "Set both IKI_WORKER_TLS_CERT and IKI_WORKER_TLS_KEY.",
            ));
        }
    };
    Ok(agent_with_certificate(certificate)
        .timeout_global(Some(Duration::from_secs(60)))
        .build()
        .new_agent())
}

impl Api {
    /// Connects to a test server with an opaque header value.
    #[must_use]
    pub fn new(base: &str, token: &str) -> Self {
        Self {
            agent: agent(),
            base: base.to_owned(),
            credential: Credential::Plain(token.to_owned()),
        }
    }

    /// Creates a proof-of-possession client for a saved registration.
    /// # Errors
    /// Returns an error if the key or TLS certificate cannot be opened.
    pub fn registered(saved: token::Saved, file: Option<PathBuf>) -> Result<Self, Error> {
        let base = saved.url.clone();
        Ok(Self {
            agent: worker_agent()?,
            base,
            credential: Credential::Key(Arc::new(Mutex::new(session::Session::open(saved, file)?))),
        })
    }

    fn headers(&self, method: &str, url: &str) -> Result<(String, String), Error> {
        match &self.credential {
            Credential::Plain(token) => Ok((format!("Bearer {token}"), String::new())),
            Credential::Key(session) => {
                let (authorization, proof) = session
                    .lock()
                    .map_err(|_| session::local("The worker session could not be locked."))?
                    .headers(&self.agent, method, url)?;
                Ok((authorization, proof.unwrap_or_default()))
            }
        }
    }

    /// POSTs `body` as JSON to `path` (from `iki_protocol::paths`, filled). `None` is a
    /// 204: no content.
    ///
    /// # Errors
    /// Returns an error if the server refuses the request or the response cannot be read.
    pub fn post<B: Serialize, R: DeserializeOwned>(
        &self,
        path: &str,
        body: &B,
    ) -> Result<Option<R>, Error> {
        let url = format!("{}{path}", self.base);
        let (authorization, proof) = self.headers("POST", &url)?;
        let reply = self
            .agent
            .post(&url)
            .header("Authorization", authorization)
            .header("DPoP", proof)
            .header("Accept", "application/json")
            .send_json(body);
        read(reply)
    }

    /// GETs JSON from `path`, as `post` does.
    ///
    /// # Errors
    /// Returns an error if the server refuses the request or the response cannot be read.
    pub fn get<R: DeserializeOwned>(&self, path: &str) -> Result<Option<R>, Error> {
        self.get_query(path, &[])
    }

    /// GETs JSON from `path` with URL-encoded query parameters.
    ///
    /// # Errors
    /// Returns an error if the server refuses the request or the response cannot be read.
    pub fn get_query<R: DeserializeOwned>(
        &self,
        path: &str,
        query: &[(&str, &str)],
    ) -> Result<Option<R>, Error> {
        let url = format!("{}{path}", self.base);
        let (authorization, proof) = self.headers("GET", &url)?;
        let request = self
            .agent
            .get(&url)
            .header("Authorization", authorization)
            .header("DPoP", proof)
            .header("Accept", "application/json");
        let request = query.iter().fold(request, |request, (name, value)| {
            request.query(*name, *value)
        });
        read(request.call())
    }

    /// GETs `path`'s body to read as it arrives, such as a plugin's bundle. A failure reads
    /// as it does for `post`.
    ///
    /// # Errors
    /// Returns an error if the server refuses the request or the response cannot be read.
    pub fn download(&self, path: &str) -> Result<ureq::Body, Error> {
        let url = format!("{}{path}", self.base);
        let (authorization, proof) = self.headers("GET", &url)?;
        let reply = self
            .agent
            .get(&url)
            .header("Authorization", authorization)
            .header("DPoP", proof)
            .call()
            .map_err(|error| Error::Transient(error.to_string()))?;
        if reply.status().as_u16() == 200 {
            return Ok(reply.into_body());
        }
        Err(read::<serde_json::Value>(Ok(reply))
            .err()
            .unwrap_or_else(|| {
                Error::Transient("The server's answer to a download was empty.".to_owned())
            }))
    }

    /// PUTs `body` as JSON to `path`, as `post` does.
    ///
    /// # Errors
    /// Returns an error if the server refuses the request or the response cannot be read.
    pub fn put<B: Serialize, R: DeserializeOwned>(
        &self,
        path: &str,
        body: &B,
    ) -> Result<Option<R>, Error> {
        let url = format!("{}{path}", self.base);
        let (authorization, proof) = self.headers("PUT", &url)?;
        let reply = self
            .agent
            .put(&url)
            .header("Authorization", authorization)
            .header("DPoP", proof)
            .header("Accept", "application/json")
            .send_json(body);
        read(reply)
    }
}

fn read<R: DeserializeOwned>(
    reply: Result<ureq::http::Response<ureq::Body>, ureq::Error>,
) -> Result<Option<R>, Error> {
    let mut reply = reply.map_err(|error| Error::Transient(error.to_string()))?;
    let status = reply.status().as_u16();
    if status == 204 {
        return Ok(None);
    }
    if (200..300).contains(&status) {
        return reply
            .body_mut()
            .read_json::<R>()
            .map(Some)
            .map_err(|error| {
                Error::Transient(format!("The server's answer didn't parse: {error}"))
            });
    }
    let body: serde_json::Value = reply
        .body_mut()
        .with_config()
        .limit(64 * 1024)
        .read_json()
        .unwrap_or(serde_json::Value::Null);
    let text = |key: &str| {
        body.get(key)
            .and_then(serde_json::Value::as_str)
            .unwrap_or_default()
    };
    let detail = match text("detail") {
        "" => format!("The server answered {status}."),
        detail => detail.to_owned(),
    };
    Err(match (status, text("code")) {
        (401, _) => Error::Unauthorized(detail),
        (409, "stale_lease") => Error::Stale(detail),
        (429 | 500.., _) => Error::Transient(detail),
        (_, code) => Error::Refused {
            status,
            code: code.to_owned(),
            detail,
            body,
        },
    })
}

/// How long to wait before try number `attempt` (from 1): 1, 2, 4… seconds up to 30, give
/// or take a fifth so a fleet that lost the server together doesn't come back together.
#[must_use]
pub fn backoff(attempt: u32) -> Duration {
    let base = 1u64 << attempt.saturating_sub(1).min(5);
    let millis = base.min(30) * 1000;
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| u64::from(d.subsec_nanos()));
    let spread = millis / 5;
    Duration::from_millis(millis - spread + nanos % (2 * spread + 1))
}
