//! The Iki release a laptop installs: the installer archive, checked against Sigstore
//! offline before anything in it is used, and the pins it carries for the laptop's guest.

use std::fs::File;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::Deserialize;
use sha2::{Digest, Sha256};
use sigstore_verify::trust_root::{SIGSTORE_PRODUCTION_TRUSTED_ROOT, TrustedRoot};
use sigstore_verify::types::Bundle;
use sigstore_verify::{VerificationPolicy, Verifier};

/// The GitHub repository whose release workflow signs Iki's releases, set when a release
/// is built (`IKI_RELEASE_REPOSITORY`). A build from source has none.
pub const REPOSITORY: Option<&str> = option_env!("IKI_RELEASE_REPOSITORY");
/// This iki-personal's own release: the one it installs unless told otherwise.
pub const VERSION: &str = env!("CARGO_PKG_VERSION");
const ISSUER: &str = "https://token.actions.githubusercontent.com";
const MAX_ARCHIVE: u64 = 512 << 20;
const MAX_BUNDLE: u64 = 1 << 20;
const MAX_PINNED: u64 = 4 << 30;
const MAX_METADATA: u64 = 4 << 20;

/// A file pinned by URL and SHA-256.
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
pub struct Pinned {
    pub url: String,
    pub sha256: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Lima {
    pub version: String,
    pub archives: std::collections::BTreeMap<String, Pinned>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Images {
    pub release: String,
    pub images: std::collections::BTreeMap<String, Pinned>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Wsl {
    pub minimum_version: String,
    pub qualified_version: String,
}

/// The laptop section of the installer's dependency lock (deploy/installer).
#[derive(Clone, Debug, Deserialize)]
pub struct Laptops {
    pub lima: Lima,
    pub ubuntu_cloud_image: Images,
    pub ubuntu_wsl: Images,
    pub wsl: Wsl,
}

#[derive(Clone, Debug, Deserialize)]
struct Lock {
    laptops: Laptops,
}

/// The laptop pins of the release this iki-personal was built with: enough for the
/// preflight, which downloads nothing. Installing uses the verified archive's own.
pub fn embedded() -> Result<Laptops, String> {
    let lock: Lock = serde_json::from_str(include_str!(
        "../../../../deploy/installer/dependencies.json"
    ))
    .map_err(|e| format!("this build's dependency lock doesn't read: {e}"))?;
    Ok(lock.laptops)
}

/// What a verified installer archive says about itself.
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
pub struct ReleaseInfo {
    pub tag: String,
    pub server_image: String,
}

/// A verified installer archive, and what it pins.
#[derive(Clone, Debug)]
pub struct Package {
    pub archive: PathBuf,
    pub sha256: String,
    pub version: String,
    pub release: ReleaseInfo,
    pub laptops: Laptops,
}

impl Package {
    /// The folder the archive unpacks to.
    pub fn folder(&self) -> String {
        format!("iki-installer-{}", self.version)
    }
}

/// The identity a release's signing certificate must name: the release workflow at the
/// version's tag.
pub fn identity(repository: &str, version: &str) -> String {
    format!("https://github.com/{repository}/.github/workflows/release.yml@refs/tags/v{version}")
}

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

pub fn sha256_file(path: &Path) -> Result<String, String> {
    let mut file =
        File::open(path).map_err(|e| format!("couldn't read {}: {e}", path.display()))?;
    let mut hash = Sha256::new();
    let mut buffer = vec![0; 1 << 20];
    loop {
        let read = file
            .read(&mut buffer)
            .map_err(|e| format!("couldn't read {}: {e}", path.display()))?;
        if read == 0 {
            return Ok(hex(&hash.finalize()));
        }
        hash.update(&buffer[..read]);
    }
}

pub fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write as _;
    bytes
        .iter()
        .fold(String::with_capacity(bytes.len() * 2), |mut out, b| {
            let _ = write!(out, "{b:02x}");
            out
        })
}

fn agent() -> ureq::Agent {
    use std::sync::Arc;
    use ureq::tls::{RootCerts, TlsConfig, TlsProvider};
    let tls = TlsConfig::builder()
        .provider(TlsProvider::Rustls)
        .root_certs(RootCerts::PlatformVerifier)
        .unversioned_rustls_crypto_provider(Arc::new(rustls::crypto::ring::default_provider()))
        .build();
    ureq::Agent::config_builder()
        .tls_config(tls)
        .proxy(ureq::Proxy::try_from_env())
        .https_only(true)
        .max_redirects(5)
        .http_status_as_error(false)
        .user_agent(concat!("iki-personal/", env!("CARGO_PKG_VERSION")))
        .timeout_connect(Some(Duration::from_secs(20)))
        .build()
        .new_agent()
}

/// Downloads `url` to `target` over HTTPS, no more than `limit` bytes.
fn download(url: &str, target: &Path, limit: u64) -> Result<(), String> {
    if !url.starts_with("https://") {
        return Err(format!("{url} isn't https://"));
    }
    let reply = agent()
        .get(url)
        .call()
        .map_err(|e| format!("couldn't download {url}: {e}"))?;
    let status = reply.status().as_u16();
    if status != 200 {
        return Err(format!("{url} answered {status}"));
    }
    let mut reader = reply.into_body().into_with_config().limit(limit).reader();
    let partial = target.with_extension("partial");
    let mut out = File::create(&partial).map_err(|e| e.to_string())?;
    std::io::copy(&mut reader, &mut out).map_err(|e| format!("couldn't download {url}: {e}"))?;
    out.sync_all().map_err(|e| e.to_string())?;
    drop(out);
    std::fs::rename(&partial, target).map_err(|e| e.to_string())
}

/// A pinned file in `cache`, downloaded once and kept only if its SHA-256 matches.
pub fn fetch_pinned(pin: &Pinned, cache: &Path, say: &mut dyn Write) -> Result<PathBuf, String> {
    let name = pin
        .url
        .rsplit('/')
        .next()
        .filter(|n| !n.is_empty() && !n.starts_with('.') && !n.contains(['\\', ':']))
        .ok_or_else(|| format!("{} names no file", pin.url))?;
    std::fs::create_dir_all(cache)
        .map_err(|e| format!("couldn't create {}: {e}", cache.display()))?;
    let target = cache.join(format!(
        "{}-{name}",
        &pin.sha256[..12.min(pin.sha256.len())]
    ));
    if target.exists() && sha256_file(&target)? == pin.sha256 {
        return Ok(target);
    }
    let _ = writeln!(say, "Downloading {}", pin.url);
    download(&pin.url, &target, MAX_PINNED)?;
    let found = sha256_file(&target)?;
    if found != pin.sha256 {
        let _ = std::fs::remove_file(&target);
        return Err(format!(
            "{} has SHA-256 {found}, not the pinned {}: it was changed, or the download broke. \
             Try again; if it persists, report it.",
            pin.url, pin.sha256
        ));
    }
    Ok(target)
}

/// Reads one small file from the archive's top folder.
fn member(archive: &Path, folder: &str, name: &str) -> Result<Vec<u8>, String> {
    let file = File::open(archive).map_err(|e| format!("couldn't read the archive: {e}"))?;
    let mut tar = tar::Archive::new(flate2::read::GzDecoder::new(file));
    let wanted = Path::new(folder).join(name);
    for entry in tar
        .entries()
        .map_err(|e| format!("it isn't an installer archive: {e}"))?
    {
        let entry = entry.map_err(|e| format!("it isn't an installer archive: {e}"))?;
        if entry.path().map_err(|e| e.to_string())?.as_ref() != wanted.as_path() {
            continue;
        }
        if !entry.header().entry_type().is_file() || entry.size() > MAX_METADATA {
            return Err(format!("its {name} isn't a small regular file"));
        }
        let mut buffer = Vec::new();
        entry
            .take(MAX_METADATA)
            .read_to_end(&mut buffer)
            .map_err(|e| format!("couldn't unpack {name}: {e}"))?;
        return Ok(buffer);
    }
    Err(format!("it has no {}", wanted.display()))
}

/// Reads a verified archive's release and laptop pins.
fn open(archive: &Path, version: &str) -> Result<Package, String> {
    let folder = format!("iki-installer-{version}");
    let release: ReleaseInfo = serde_json::from_slice(&member(archive, &folder, "release.json")?)
        .map_err(|e| format!("its release.json doesn't read: {e}"))?;
    if release.tag != format!("v{version}") {
        return Err(format!("it holds release {}, not v{version}", release.tag));
    }
    let lock: Lock = serde_json::from_slice(&member(archive, &folder, "dependencies.json")?)
        .map_err(|e| format!("its dependency lock has no laptop pins: {e}"))?;
    Ok(Package {
        archive: archive.to_path_buf(),
        sha256: sha256_file(archive)?,
        version: version.to_owned(),
        release,
        laptops: lock.laptops,
    })
}

/// The version an archive's name says it holds.
pub fn version_of(archive: &Path) -> Result<String, String> {
    let name = archive
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or_default();
    name.strip_prefix("iki-installer-")
        .and_then(|rest| rest.strip_suffix(".tar.gz"))
        .filter(|v| is_version(v))
        .map(str::to_owned)
        .ok_or_else(|| format!("{name} isn't named iki-installer-VERSION.tar.gz"))
}

/// An installer archive the person names, with its Sigstore bundle beside it. A build
/// from source can't check signatures: it takes only an archive whose checksum file
/// matches, and says so.
pub fn local(archive: &Path, say: &mut dyn Write) -> Result<Package, String> {
    let version = version_of(archive)?;
    let mut bundle_path = archive.as_os_str().to_owned();
    bundle_path.push(".sigstore.json");
    let bundle_path = PathBuf::from(bundle_path);
    if let Some(repository) = REPOSITORY {
        let bundle = read_limited(&bundle_path, MAX_BUNDLE).map_err(|e| {
            format!(
                "{e}. Download the archive's .sigstore.json from the same release and keep it \
                 beside the archive."
            )
        })?;
        verify(archive, &bundle, &identity(repository, &version))
            .map_err(|e| format!("{} is refused: {e}", archive.display()))?;
        return open(archive, &version);
    }
    let mut sums = archive.as_os_str().to_owned();
    sums.push(".sha256");
    let expected = read_limited(Path::new(&sums), 4096)?;
    let expected = expected.split_whitespace().next().unwrap_or_default();
    if sha256_file(archive)? != expected {
        return Err(format!(
            "{} doesn't match its .sha256 file",
            archive.display()
        ));
    }
    let _ = writeln!(
        say,
        "This iki-personal was built from source, so it can't check a release's signature. \
         It installs {} only because its checksum matches: use only an archive you built.",
        archive.display()
    );
    open(archive, &version)
}

/// This iki-personal's own release, downloaded from the repository that signed it and
/// checked against Sigstore before use.
pub fn download_release(
    version: &str,
    cache: &Path,
    say: &mut dyn Write,
) -> Result<Package, String> {
    let repository = REPOSITORY.ok_or(
        "this iki-personal was built from source, so it can't check a release's signature: \
         name an archive you built with --archive",
    )?;
    if !is_version(version) {
        return Err(format!("{version} isn't a release version"));
    }
    std::fs::create_dir_all(cache)
        .map_err(|e| format!("couldn't create {}: {e}", cache.display()))?;
    let name = format!("iki-installer-{version}.tar.gz");
    let base = format!("https://github.com/{repository}/releases/download/v{version}");
    let archive = cache.join(&name);
    let bundle = cache.join(format!("{name}.sigstore.json"));
    let _ = writeln!(say, "Downloading {base}/{name}");
    download(&format!("{base}/{name}"), &archive, MAX_ARCHIVE)?;
    download(&format!("{base}/{name}.sigstore.json"), &bundle, MAX_BUNDLE)?;
    let text = read_limited(&bundle, MAX_BUNDLE)?;
    verify(&archive, &text, &identity(repository, version))
        .map_err(|e| format!("the downloaded {name} is refused: {e}"))?;
    let _ = writeln!(
        say,
        "Its signature checks out: Iki's release workflow built v{version}."
    );
    open(&archive, version)
}

fn read_limited(path: &Path, limit: u64) -> Result<String, String> {
    let file = File::open(path).map_err(|e| format!("couldn't read {}: {e}", path.display()))?;
    let mut text = String::new();
    file.take(limit)
        .read_to_string(&mut text)
        .map_err(|e| format!("couldn't read {}: {e}", path.display()))?;
    Ok(text)
}

#[cfg(test)]
pub mod tests {
    use super::*;

    /// An installer archive with the repository's own dependency lock.
    pub fn archive(dir: &Path, version: &str) -> PathBuf {
        let lock = std::fs::read(
            Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../../deploy/installer/dependencies.json"),
        )
        .expect("the installer's lock");
        let release = serde_json::json!({
            "tag": format!("v{version}"),
            "chart": format!("iki-{version}.tgz"),
            "chart_sha256": "a".repeat(64),
            "server_image": format!("ghcr.io/yogesh-dhande/iki-server@sha256:{}", "b".repeat(64)),
        });
        let path = dir.join(format!("iki-installer-{version}.tar.gz"));
        let file = File::create(&path).expect("archive");
        let mut tar = tar::Builder::new(flate2::write::GzEncoder::new(
            file,
            flate2::Compression::fast(),
        ));
        for (name, payload) in [
            ("release.json", serde_json::to_vec(&release).expect("json")),
            ("dependencies.json", lock),
            ("install.py", b"print('install')\n".to_vec()),
        ] {
            let mut header = tar::Header::new_gnu();
            header.set_size(payload.len() as u64);
            header.set_mode(0o644);
            header.set_cksum();
            tar.append_data(
                &mut header,
                format!("iki-installer-{version}/{name}"),
                payload.as_slice(),
            )
            .expect("entry");
        }
        tar.into_inner().expect("gzip").finish().expect("archive");
        let sum = sha256_file(&path).expect("sum");
        std::fs::write(
            dir.join(format!("iki-installer-{version}.tar.gz.sha256")),
            format!("{sum}  iki-installer-{version}.tar.gz\n"),
        )
        .expect("sum file");
        path
    }

    #[test]
    fn names_the_release_workflow_at_the_versions_tag() {
        assert_eq!(
            identity("yogesh-dhande/iki", "0.4.0"),
            "https://github.com/yogesh-dhande/iki/.github/workflows/release.yml@refs/tags/v0.4.0"
        );
        assert!(is_version("0.4.0-rc.1"));
        assert!(!is_version("../0.4.0") && !is_version("v0.4.0") && !is_version(""));
    }

    #[test]
    fn refuses_what_the_release_workflow_didnt_sign() {
        let dir = tempdir();
        let path = archive(&dir, "0.4.0");
        let refused = verify(&path, "{}", &identity("yogesh-dhande/iki", "0.4.0"));
        assert!(refused.is_err());
        let forged = serde_json::json!({
            "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
            "verificationMaterial": {"certificate": {"rawBytes": "AAAA"}, "tlogEntries": []},
            "messageSignature": {"messageDigest": {"algorithm": "SHA2_256", "digest": "AAAA"}, "signature": "AAAA"}
        });
        assert!(
            verify(
                &path,
                &forged.to_string(),
                &identity("yogesh-dhande/iki", "0.4.0")
            )
            .is_err()
        );
    }

    #[test]
    fn reads_the_release_and_its_laptop_pins_from_a_checked_archive() {
        let dir = tempdir();
        let path = archive(&dir, "0.4.0");
        let mut said = Vec::new();
        let package =
            local(&path, &mut said).expect("a build from source takes a matching archive");
        assert_eq!(package.release.tag, "v0.4.0");
        assert_eq!(package.folder(), "iki-installer-0.4.0");
        assert!(String::from_utf8_lossy(&said).contains("can't check a release's signature"));
        let lima = &package.laptops.lima.archives["arm64"];
        assert!(
            lima.url
                .starts_with("https://github.com/lima-vm/lima/releases/download/")
        );
        assert_eq!(lima.sha256.len(), 64);
        assert!(package.laptops.ubuntu_wsl.images.contains_key("amd64"));
        // A changed archive no longer matches its checksum.
        let mut bytes = std::fs::read(&path).expect("archive");
        bytes.push(0);
        std::fs::write(&path, bytes).expect("tamper");
        assert!(
            local(&path, &mut Vec::new())
                .unwrap_err()
                .contains("doesn't match")
        );
    }

    #[test]
    fn an_archive_holds_the_release_its_name_says() {
        let dir = tempdir();
        let path = archive(&dir, "0.4.0");
        let renamed = dir.join("iki-installer-0.5.0.tar.gz");
        std::fs::rename(&path, &renamed).expect("rename");
        assert!(open(&renamed, "0.5.0").unwrap_err().contains("it has no"));
        assert!(version_of(Path::new("installer.tar.gz")).is_err());
    }

    pub fn tempdir() -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "iki-personal-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or_default()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        dir
    }
}
