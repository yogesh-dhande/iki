//! The offline signature policy shared by Iki's worker updates and laptop installs.

use std::fs::File;
use std::path::Path;

use sigstore_verify::trust_root::{SIGSTORE_PRODUCTION_TRUSTED_ROOT, TrustedRoot};
use sigstore_verify::types::Bundle;
use sigstore_verify::{VerificationPolicy, Verifier};

const ISSUER: &str = "https://token.actions.githubusercontent.com";

/// The signing certificate must name the release workflow at the version's tag.
#[must_use]
pub fn identity(repository: &str, version: &str) -> String {
    format!("https://github.com/{repository}/.github/workflows/release.yml@refs/tags/v{version}")
}

/// Whether a version is safe to use in a release URL and archive path.
#[must_use]
pub fn is_version(version: &str) -> bool {
    !version.is_empty()
        && version.len() <= 64
        && version.starts_with(|c: char| c.is_ascii_digit())
        && version
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'+'))
}

/// Checks `artifact` was signed by `identity` through GitHub Actions, with `bundle`,
/// against Sigstore's public-good trusted root, offline.
///
/// # Errors
/// Returns an error if the root, bundle or artifact can't be read, or the signature
/// fails verification.
pub fn verify(artifact: &Path, bundle: &str, identity: &str) -> Result<(), String> {
    let root = TrustedRoot::from_json(SIGSTORE_PRODUCTION_TRUSTED_ROOT)
        .map_err(|e| format!("couldn't read Sigstore's trusted root: {e}"))?;
    let bundle =
        Bundle::from_json(bundle).map_err(|e| format!("it isn't a Sigstore bundle: {e}"))?;
    let policy = VerificationPolicy::any_identity()
        .require_identity(identity)
        .require_issuer(ISSUER);
    let file = File::open(artifact).map_err(|e| format!("couldn't read it: {e}"))?;
    Verifier::new(&root)
        .and_then(|verifier| verifier.verify_reader(file, &bundle, &policy))
        .map(|_| ())
        .map_err(|e| format!("its signature doesn't check out: {e}"))
}
