//! Collection travels over the self-hosted worker protocol; parts go directly to storage.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::time::Duration;

use iki_protocol::{
    CollectionPartOut, CollectionPartsIn, HealthIn, Observation, PreviewFile, PreviewIn,
    RegisterIn, RegisteredOut, TrackedSource, TrackedSourcePage, TransferIn, TransferOut,
    WorkerRule, fill, paths,
};
use iki_worker_client::{Api as WorkerApi, Error as WorkerError, agent_config};
use ureq::Agent;
use ureq::http::Uri;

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

impl From<WorkerError> for Error {
    fn from(error: WorkerError) -> Self {
        let status = match &error {
            WorkerError::Refused { status, .. } => Some(*status),
            WorkerError::Unauthorized(_) => Some(401),
            WorkerError::Stale(_) => Some(409),
            WorkerError::Transient(_) => None,
        };
        let message = match &error {
            WorkerError::Refused { body, .. } => body["errors"]
                .get(0)
                .and_then(|entry| entry["detail"].as_str())
                .map_or_else(|| error.to_string(), str::to_owned),
            _ => error.to_string(),
        };
        Self { status, message }
    }
}

pub(crate) struct Api {
    server: WorkerApi,
    storage: Agent,
}

fn content<R>(value: Option<R>) -> Result<R, Error> {
    value.ok_or_else(|| Error::local("The server sent an empty response."))
}

pub(crate) fn safe_url(raw: &str) -> Result<String, String> {
    let cleartext = std::env::var("IKI_ALLOW_HTTP").as_deref() == Ok("1");
    let base = iki_worker_client::token::server_url(raw, cleartext)?;
    let uri = base
        .parse::<Uri>()
        .map_err(|_| "Give a valid Iki server URL.")?;
    if uri.host().is_none() || uri.path() != "/" || uri.query().is_some() {
        return Err("Use the Iki server's HTTPS origin.".to_owned());
    }
    Ok(base)
}

impl Api {
    pub fn new(base: &str, token: &str) -> Self {
        Self {
            server: WorkerApi::new(base, token),
            storage: agent_config()
                .timeout_global(Some(Duration::from_secs(90)))
                .build()
                .new_agent(),
        }
    }

    pub fn register(&self, registration: &RegisterIn) -> Result<RegisteredOut, Error> {
        content(self.server.post(paths::REGISTER, registration)?)
    }

    pub fn rules(&self) -> Result<Vec<WorkerRule>, Error> {
        content(self.server.get(paths::COLLECTION_RULES)?)
    }

    pub fn health(
        &self,
        rule: &WorkerRule,
        backlog: usize,
        error: &str,
        folder_missing: bool,
    ) -> Result<(), Error> {
        self.server.post::<_, serde_json::Value>(
            &fill(paths::COLLECTION_RULES_HEALTH, &[&rule.id]),
            &HealthIn {
                version: rule.version,
                backlog: Some(i64::try_from(backlog.min(2_147_483_647)).map_err(Error::local)?),
                error: Some(error.chars().take(2000).collect()),
                folder_missing: Some(folder_missing),
            },
        )?;
        Ok(())
    }

    pub fn preview(
        &self,
        rule: &WorkerRule,
        preview_id: &str,
        files: Vec<PreviewFile>,
    ) -> Result<(), Error> {
        let path = fill(paths::COLLECTION_RULES_PREVIEW, &[&rule.id]);
        for (index, batch) in files.chunks(16).enumerate() {
            self.server.post::<_, serde_json::Value>(
                &path,
                &PreviewIn {
                    version: rule.version,
                    preview_id: preview_id.to_owned(),
                    files: Some(batch.to_vec()),
                    finished: Some(false),
                    reset: Some(index == 0),
                },
            )?;
        }
        self.server.post::<_, serde_json::Value>(
            &path,
            &PreviewIn {
                version: rule.version,
                preview_id: preview_id.to_owned(),
                files: None,
                finished: Some(true),
                reset: Some(files.is_empty()),
            },
        )?;
        Ok(())
    }

    pub fn sources(&self, rule: &WorkerRule) -> Result<Vec<TrackedSource>, Error> {
        let mut sources = Vec::new();
        let mut cursor = None::<String>;
        let path = fill(paths::COLLECTION_RULES_SOURCES, &[&rule.id]);
        loop {
            let version = rule.version.to_string();
            let mut query = vec![("version", version.as_str()), ("limit", "100")];
            if let Some(value) = &cursor {
                query.push(("cursor", value));
            }
            let page: TrackedSourcePage = content(self.server.get_query(&path, &query)?)?;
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
        content(self.server.post(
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
        let parts: Vec<CollectionPartOut> = content(self.server.post(
            &fill(
                paths::COLLECTION_RULES_FILES_PARTS,
                &[&rule.id, &transfer.id],
            ),
            &CollectionPartsIn {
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
                .send(ureq::SendBody::from_reader(&mut input))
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
        self.server.post::<_, TransferOut>(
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
