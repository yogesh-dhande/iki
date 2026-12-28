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
    verify_with_root(artifact, bundle, identity, SIGSTORE_PRODUCTION_TRUSTED_ROOT)
}

/// [`verify`] against the Sigstore instance `root` names, a `trusted_root.json`: the
/// signing certificate must chain to its authority with its SCT, and the bundle's entry
/// must be in its transparency log. Nothing is fetched.
///
/// # Errors
/// As [`verify`].
pub fn verify_with_root(
    artifact: &Path,
    bundle: &str,
    identity: &str,
    root: &str,
) -> Result<(), String> {
    let root = TrustedRoot::from_json(root)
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

#[cfg(test)]
mod tests {
    use super::*;

    /// A release manifest signed as `example/iki`'s v0.4.2 by a Sigstore of the test's own,
    /// and that Sigstore's trusted root: `scripts/ci/fake_sigstore.py MANIFEST IDENTITY
    /// --trusted-root ROOT` wrote them, with keys it made and kept nowhere.
    const MANIFEST: &[u8] = include_bytes!("../tests/fixtures/iki-release-manifest.json");
    const BUNDLE: &str = include_str!("../tests/fixtures/iki-release-manifest.json.sigstore.json");
    const ROOT: &str = include_str!("../tests/fixtures/trusted_root.json");

    fn manifest(name: &str, payload: &[u8]) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("iki-release-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("iki-release-manifest.json");
        std::fs::write(&path, payload).unwrap();
        path
    }

    #[test]
    fn verifies_a_kept_release_manifest_offline_against_the_root_it_was_signed_under() {
        let path = manifest("kept", MANIFEST);
        let signer = identity("example/iki", "0.4.2");
        verify_with_root(&path, BUNDLE, &signer, ROOT).unwrap();
        // Another tag's workflow, another repository's, or a changed manifest: refused.
        let refused = verify_with_root(&path, BUNDLE, &identity("example/iki", "0.4.3"), ROOT);
        assert!(refused.unwrap_err().contains("signature"));
        assert!(verify_with_root(&path, BUNDLE, &identity("other/iki", "0.4.2"), ROOT).is_err());
        let mut changed = MANIFEST.to_vec();
        changed.extend_from_slice(b" ");
        let tampered = manifest("tampered", &changed);
        assert!(verify_with_root(&tampered, BUNDLE, &signer, ROOT).is_err());
        // Sigstore's public instance never issued its certificate.
        assert!(verify(&path, BUNDLE, &signer).is_err());
        std::fs::remove_dir_all(path.parent().unwrap()).unwrap();
        std::fs::remove_dir_all(tampered.parent().unwrap()).unwrap();
    }
}
