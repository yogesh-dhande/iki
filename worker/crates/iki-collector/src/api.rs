//! Collection travels over the self-hosted worker protocol; parts go directly to storage.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::sync::Arc;
use std::time::Duration;

use iki_protocol::{
    CollectionPartOut, HealthIn, Observation, Page_TrackedSource_, PartsIn, RegisterIn,
    RegisteredOut, TrackedSource, TransferIn, TransferOut, WorkerRule, fill, paths,
};
use serde::{Serialize, de::DeserializeOwned};
use ureq::Agent;
use ureq::http::{Response, Uri};
use ureq::tls::{RootCerts, TlsConfig, TlsProvider};

#[derive(Debug)]
pub(crate) struct Error {
    pub status: Option<u16>,
    pub message: String,
}

impl Error {
    pub fn local(error: impl std::fmt::Display) -> Self {
        Self {
            status: None,
            message: error.to_string(),
        }
    }
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

pub(crate) struct Api {
    base: String,
    token: String,
    server: Agent,
    storage: Agent,
}

fn agent(timeout: u64) -> Agent {
    let tls = TlsConfig::builder()
        .provider(TlsProvider::Rustls)
        .root_certs(RootCerts::PlatformVerifier)
        .unversioned_rustls_crypto_provider(Arc::new(rustls::crypto::ring::default_provider()))
        .build();
    Agent::config_builder()
        .tls_config(tls)
        .proxy(ureq::Proxy::try_from_env())
        .timeout_connect(Some(Duration::from_secs(10)))
        .timeout_global(Some(Duration::from_secs(timeout)))
        .max_redirects(0)
        .http_status_as_error(false)
        .user_agent(concat!("iki-collector/", env!("CARGO_PKG_VERSION")))
        .build()
        .new_agent()
}

fn read<R: DeserializeOwned>(
    response: Result<Response<ureq::Body>, ureq::Error>,
) -> Result<Option<R>, Error> {
    let mut reply = response.map_err(Error::local)?;
    let status = reply.status().as_u16();
    if status == 204 {
        return Ok(None);
    }
    if (200..300).contains(&status) {
        return reply
            .body_mut()
            .read_json::<R>()
            .map(Some)
            .map_err(Error::local);
    }
    let body: serde_json::Value = reply
        .body_mut()
        .with_config()
        .limit(64 * 1024)
        .read_json()
        .unwrap_or_default();
    let detail = body["errors"]
        .get(0)
        .and_then(|error| error["detail"].as_str())
        .or_else(|| body["detail"].as_str())
        .unwrap_or("Collection request failed.");
    Err(Error {
        status: Some(status),
        message: format!("{detail} ({status})"),
    })
}

fn content<R>(value: Option<R>) -> Result<R, Error> {
    value.ok_or_else(|| Error::local("The server sent an empty response."))
}

pub(crate) fn safe_url(raw: &str) -> Result<String, String> {
    let base = raw.trim_end_matches('/');
    let uri = base
        .parse::<Uri>()
        .map_err(|_| "Give a valid Iki server URL.")?;
    let local = matches!(uri.host(), Some("localhost" | "127.0.0.1" | "[::1]"));
    let cleartext = local || std::env::var("IKI_ALLOW_HTTP").as_deref() == Ok("1");
    if uri.host().is_none()
        || uri.path() != "/"
        || uri.query().is_some()
        || uri.authority().is_some_and(|a| a.as_str().contains('@'))
        || !matches!(uri.scheme_str(), Some("https"))
            && !(cleartext && matches!(uri.scheme_str(), Some("http")))
    {
        return Err("Use the Iki server's HTTPS origin.".to_owned());
    }
    Ok(base.to_owned())
}

impl Api {
    pub fn new(base: String, token: String) -> Self {
        Self {
            base,
            token,
            server: agent(20),
            storage: agent(90),
        }
    }

    fn post<B: Serialize, R: DeserializeOwned>(
        &self,
        path: &str,
        body: &B,
    ) -> Result<Option<R>, Error> {
        read(
            self.server
                .post(format!("{}{path}", self.base))
                .header("Authorization", format!("Bearer {}", self.token))
                .send_json(body),
        )
    }

    pub fn register(&self, registration: &RegisterIn) -> Result<RegisteredOut, Error> {
        content(self.post(paths::REGISTER, registration)?)
    }

    pub fn rules(&self) -> Result<Vec<WorkerRule>, Error> {
        content(read(
            self.server
                .get(format!("{}{}", self.base, paths::COLLECTION_RULES))
                .header("Authorization", format!("Bearer {}", self.token))
                .call(),
        )?)
    }

    pub fn health(&self, rule: &WorkerRule, backlog: usize, error: &str) -> Result<(), Error> {
        self.post::<_, serde_json::Value>(
            &fill(paths::COLLECTION_RULES_HEALTH, &[&rule.id]),
            &HealthIn {
                version: rule.version,
                backlog: Some(i64::try_from(backlog.min(2_147_483_647)).map_err(Error::local)?),
                error: Some(error.chars().take(2000).collect()),
            },
        )?;
        Ok(())
    }

    pub fn sources(&self, rule: &WorkerRule) -> Result<Vec<TrackedSource>, Error> {
        let mut sources = Vec::new();
        let mut cursor = None::<String>;
        let path = fill(paths::COLLECTION_RULES_SOURCES, &[&rule.id]);
        loop {
            let mut request = self
                .server
                .get(format!("{}{path}", self.base))
                .header("Authorization", format!("Bearer {}", self.token))
                .query("version", rule.version.to_string())
                .query("limit", "100");
            if let Some(value) = &cursor {
                request = request.query("cursor", value);
            }
            let page: Page_TrackedSource_ = content(read(request.call())?)?;
            sources.extend(page.items);
            cursor = page.next_cursor;
            if cursor.is_none() {
                return Ok(sources);
            }
        }
    }

    pub fn observe(
        &self,
        rule: &WorkerRule,
        observation: &Observation,
    ) -> Result<TransferOut, Error> {
        content(self.post(
            &fill(paths::COLLECTION_RULES_OBSERVE, &[&rule.id]),
            observation,
        )?)
    }

    pub fn upload(
        &self,
        rule: &WorkerRule,
        transfer: &TransferOut,
        mut file: File,
        start: i64,
    ) -> Result<UploadProgress, Error> {
        let size = transfer.size.unwrap_or(0);
        let part_size = transfer.part_size.unwrap_or(0);
        if size <= 0 || part_size <= 0 {
            return Err(Error::local(
                "The server returned invalid upload part sizes.",
            ));
        }
        let part_count = (size - 1) / part_size + 1;
        let start = start.clamp(1, part_count);
        let end = start;
        let parts: Vec<CollectionPartOut> = content(self.post(
            &fill(
                paths::COLLECTION_RULES_FILES_PARTS,
                &[&rule.id, &transfer.id],
            ),
            &PartsIn {
                version: rule.version,
                numbers: (start..=end).collect(),
            },
        )?)?;
        for part in parts {
            if !(start..=end).contains(&part.number) {
                return Err(Error::local(
                    "The server returned an unexpected upload part.",
                ));
            }
            let offset = u64::try_from((part.number - 1) * part_size).map_err(Error::local)?;
            let bytes = u64::try_from(part.size).map_err(Error::local)?;
            file.seek(SeekFrom::Start(offset)).map_err(Error::local)?;
            let mut input = (&mut file).take(bytes);
            // Do not return a signed URL or its query parameters in worker health or logs.
            let response = self
                .storage
                .put(part.url)
                .header("Content-Length", bytes.to_string())
                .send(&mut input)
                .map_err(|_| Error::local("The upload part could not reach storage."))?;
            if !response.status().is_success() {
                return Err(Error::local(format!(
                    "Storage returned {} for an upload part.",
                    response.status()
                )));
            }
        }
        if end < part_count {
            return Ok(UploadProgress::More(end + 1));
        }
        self.post::<_, TransferOut>(
            &fill(
                paths::COLLECTION_RULES_FILES_COMPLETE,
                &[&rule.id, &transfer.id],
            ),
            &TransferIn {
                version: rule.version,
            },
        )?;
        Ok(UploadProgress::Verifying)
    }
}

pub(crate) enum UploadProgress {
    More(i64),
    Verifying,
}
