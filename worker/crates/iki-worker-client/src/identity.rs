//! Fetch a fresh platform assertion without persisting a cloud credential.

use std::path::PathBuf;
use std::time::Duration;

use serde::Deserialize;
use ureq::Agent;

use crate::{Error, session::local};

const MAX_IDENTITY: usize = 12_000;

/// Whether the worker was configured to enroll with a workload identity.
#[must_use]
pub fn federation_id() -> Option<String> {
    configured("IKI_WORKER_FEDERATION_ID")
}

fn configured(name: &str) -> Option<String> {
    std::env::var(name)
        .ok()
        .filter(|value| !value.trim().is_empty())
}

pub(crate) fn identity_token() -> Result<String, Error> {
    let provider = configured("IKI_WORKER_IDENTITY_PROVIDER");
    let assertion = match provider.as_deref().unwrap_or("file") {
        "file" => projected()?,
        "gcp" => google()?,
        "azure" => azure()?,
        _ => {
            return Err(local(
                "Set IKI_WORKER_IDENTITY_PROVIDER to file, gcp, or azure.",
            ));
        }
    };
    let raw = assertion.trim();
    if raw.is_empty() || raw.len() > MAX_IDENTITY || !raw.bytes().all(|b| b.is_ascii_graphic()) {
        return Err(local(
            "The workload provider returned an invalid identity token.",
        ));
    }
    Ok(raw.to_owned())
}

fn projected() -> Result<String, Error> {
    let file = [
        "IKI_WORKER_IDENTITY_TOKEN_FILE",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
        "AZURE_FEDERATED_TOKEN_FILE",
    ]
    .into_iter()
    .find_map(|name| std::env::var_os(name).map(PathBuf::from))
    .ok_or_else(|| local("Set IKI_WORKER_IDENTITY_TOKEN_FILE to a projected OIDC token."))?;
    std::fs::read_to_string(file).map_err(local)
}

fn metadata_agent() -> Agent {
    // A runtime service may have a corporate HTTPS proxy. Metadata is link-local
    // and must bypass it, and redirects must never carry a metadata header elsewhere.
    Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .timeout_global(Some(Duration::from_secs(5)))
        .build()
        .new_agent()
}

fn audience() -> Result<String, Error> {
    configured("IKI_WORKER_IDENTITY_AUDIENCE")
        .ok_or_else(|| local("Set IKI_WORKER_IDENTITY_AUDIENCE."))
}

fn google() -> Result<String, Error> {
    metadata_agent()
        .get("http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/identity")
        .header("Metadata-Flavor", "Google")
        .query("audience", audience()?)
        .call()
        .map_err(|error| Error::Transient(error.to_string()))?
        .body_mut()
        .with_config()
        .limit(MAX_IDENTITY as u64)
        .read_to_string()
        .map_err(local)
}

fn azure() -> Result<String, Error> {
    #[derive(Deserialize)]
    struct ManagedIdentity {
        access_token: String,
    }

    let agent = metadata_agent();
    let request = agent
        .get("http://169.254.169.254/metadata/identity/oauth2/token")
        .header("Metadata", "true")
        .query("api-version", "2018-02-01")
        .query("resource", audience()?);
    let request = match configured("AZURE_CLIENT_ID") {
        Some(client) => request.query("client_id", client),
        None => request,
    };
    let response: ManagedIdentity = request
        .call()
        .map_err(|error| Error::Transient(error.to_string()))?
        .body_mut()
        .with_config()
        .limit(2 * MAX_IDENTITY as u64)
        .read_json()
        .map_err(local)?;
    Ok(response.access_token)
}
