//! What a version of an environment's volume holds, as a short, comparable record (ADR
//! 0373). A setup build reports one for each volume it filled once its script succeeds,
//! and `iki-worker manifest <dir>` reads a version back for a restore check.
//!
//! The format is defined once, in the server's `iki_server.runs.volume_manifests`, and
//! followed here; both are tested against the same example:
//!
//! - Walk the tree; skip `lost+found` at its top (a disk's file system makes it).
//!   Directories aren't entries: a bucket can't hold an empty one.
//! - A regular file is `{"path","sha256","size","type":"file"}`, a symbolic link
//!   `{"path","target","type":"symlink"}`, never followed. Paths are relative, separated
//!   by `/`. A device, FIFO or socket, or a name that isn't UTF-8, is refused.
//! - Entries sorted by path bytes, each compact JSON with sorted keys and a newline.
//! - `files` (files and links), `bytes` (the files' sizes) and `sha256` of the listing.

use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::path::Path;

use serde::Serialize;
use sha2::{Digest, Sha256};

use crate::files::hex;

/// A disk's own directory, at its top, that no setup script writes.
const SKIPPED_AT_TOP: &str = "lost+found";
/// Where Kubernetes reads a container's termination message from.
const TERMINATION_LOG: &str = "/dev/termination-log";
/// The most of a file read at once.
const BUFFER: usize = 8 * 1024 * 1024;

/// What a volume holds.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Manifest {
    pub bytes: u64,
    pub files: u64,
    pub sha256: String,
}

/// One file or link, as the listing writes it: its keys are in sorted order.
#[derive(Serialize)]
#[serde(untagged)]
enum Entry {
    File {
        path: String,
        sha256: String,
        size: u64,
        #[serde(rename = "type")]
        kind: &'static str,
    },
    Link {
        path: String,
        target: String,
        #[serde(rename = "type")]
        kind: &'static str,
    },
}

fn utf8(name: &std::ffi::OsStr, under: &str, what: &str) -> Result<String, String> {
    name.to_str()
        .map(str::to_owned)
        .ok_or_else(|| format!("{under}{}: {what} isn't UTF-8", name.to_string_lossy()))
}

fn hash_file(path: &Path, buffer: &mut [u8]) -> Result<(String, u64), String> {
    let mut file = std::fs::File::open(path).map_err(|e| e.to_string())?;
    let mut digest = Sha256::new();
    let mut size = 0u64;
    loop {
        let read = match file.read(buffer) {
            Ok(0) => break,
            Ok(read) => read,
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(error.to_string()),
        };
        digest.update(&buffer[..read]);
        size += read as u64;
    }
    Ok((hex(&digest.finalize()), size))
}

fn walk(
    directory: &Path,
    under: &str,
    entries: &mut BTreeMap<Vec<u8>, Entry>,
    buffer: &mut [u8],
) -> Result<(), String> {
    let found = std::fs::read_dir(directory)
        .map_err(|e| format!("{}: couldn't be read: {e}", directory.display()))?;
    for item in found {
        let item = item.map_err(|e| format!("{}: couldn't be read: {e}", directory.display()))?;
        let name = utf8(&item.file_name(), under, "its name")?;
        if under.is_empty() && name == SKIPPED_AT_TOP {
            continue;
        }
        let path = format!("{under}{name}");
        let kind = item
            .file_type()
            .map_err(|e| format!("{path}: couldn't be read: {e}"))?;
        if kind.is_dir() {
            walk(&item.path(), &format!("{path}/"), entries, buffer)?;
        } else if kind.is_symlink() {
            let target = std::fs::read_link(item.path())
                .map_err(|e| format!("{path}: couldn't be read: {e}"))?;
            let target = utf8(target.as_os_str(), "", &format!("{path}'s link target"))?;
            entries.insert(
                path.clone().into_bytes(),
                Entry::Link {
                    path,
                    target,
                    kind: "symlink",
                },
            );
        } else if kind.is_file() {
            let (sha256, size) = hash_file(&item.path(), buffer)
                .map_err(|e| format!("{path}: couldn't be read: {e}"))?;
            entries.insert(
                path.clone().into_bytes(),
                Entry::File {
                    path,
                    sha256,
                    size,
                    kind: "file",
                },
            );
        } else {
            return Err(format!(
                "{path}: not a regular file, directory or symbolic link"
            ));
        }
    }
    Ok(())
}

/// The manifest of everything under `root`.
pub fn of(root: &Path) -> Result<Manifest, String> {
    if !root.is_dir() {
        return Err(format!("{} isn't a directory.", root.display()));
    }
    let mut entries = BTreeMap::new();
    let mut buffer = vec![0u8; BUFFER];
    walk(root, "", &mut entries, &mut buffer)?;
    let mut listing = Sha256::new();
    let mut bytes = 0u64;
    for entry in entries.values() {
        if let Entry::File { size, .. } = entry {
            bytes += size;
        }
        let line = serde_json::to_string(entry).map_err(|e| e.to_string())?;
        listing.update(line.as_bytes());
        listing.update(b"\n");
    }
    Ok(Manifest {
        bytes,
        files: entries.len() as u64,
        sha256: hex(&listing.finalize()),
    })
}

/// `iki-worker manifest <dir>`: prints the manifest as JSON, and leaves it as the
/// container's termination message when there is one, for whoever started it to read.
pub fn print(root: &Path) -> Result<(), String> {
    let manifest = of(root)?;
    let json = serde_json::to_string(&manifest).map_err(|e| e.to_string())?;
    writeln!(std::io::stdout(), "{json}").map_err(|e| format!("Couldn't print it: {e}"))?;
    if Path::new(TERMINATION_LOG).exists() {
        std::fs::write(TERMINATION_LOG, &json)
            .map_err(|e| format!("Couldn't write {TERMINATION_LOG}: {e}"))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use super::*;

    struct Dir(PathBuf);

    impl Dir {
        fn new(name: &str) -> Self {
            let dir =
                std::env::temp_dir().join(format!("iki-manifest-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).unwrap();
            Self(dir)
        }
    }

    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    /// The example the server's tests use too (`test_volume_versions.py`): the two
    /// implementations must agree on it, byte for byte.
    fn example(root: &Path) {
        std::fs::create_dir_all(root.join("pdb/mmcif")).unwrap();
        std::fs::create_dir_all(root.join("lost+found")).unwrap();
        std::fs::write(root.join("lost+found/ignored"), b"ext4's").unwrap();
        std::fs::write(root.join("pdb/mmcif/1abc.cif"), b"data_1ABC\n").unwrap();
        std::fs::write(root.join("pdb/seqres.txt"), b">1abc_A mol:protein\nMKV\n").unwrap();
        std::fs::write(root.join("README"), "Données de référence\n").unwrap();
        std::os::unix::fs::symlink("pdb/seqres.txt", root.join("current")).unwrap();
        std::fs::create_dir_all(root.join("empty")).unwrap();
    }

    #[test]
    fn the_example_matches_the_servers() {
        let dir = Dir::new("example");
        example(&dir.0);
        let manifest = of(&dir.0).unwrap();
        assert_eq!(manifest.files, 4);
        assert_eq!(manifest.bytes, 58);
        assert_eq!(
            manifest.sha256,
            "fcf9e4603dfb5034e0d6df80bdd7bb42d668e14ad8f1ee7ad8f5e99b175ed010"
        );
    }

    #[test]
    fn it_is_the_same_however_the_tree_was_written() {
        let (a, b) = (Dir::new("order-a"), Dir::new("order-b"));
        std::fs::write(a.0.join("b"), b"2").unwrap();
        std::fs::write(a.0.join("a"), b"1").unwrap();
        std::fs::write(b.0.join("a"), b"1").unwrap();
        std::fs::write(b.0.join("b"), b"2").unwrap();
        assert_eq!(of(&a.0).unwrap(), of(&b.0).unwrap());
        std::fs::write(b.0.join("b"), b"3").unwrap();
        assert_ne!(of(&a.0).unwrap().sha256, of(&b.0).unwrap().sha256);
    }

    #[test]
    fn a_link_is_recorded_by_its_target_and_never_followed() {
        let dir = Dir::new("link");
        std::fs::create_dir_all(dir.0.join("data")).unwrap();
        std::fs::write(dir.0.join("data/big"), b"0123456789").unwrap();
        // Out of the volume: following it would read what isn't the volume's.
        std::os::unix::fs::symlink("/etc", dir.0.join("outside")).unwrap();
        let with = of(&dir.0).unwrap();
        assert_eq!((with.files, with.bytes), (2, 10));
        std::fs::remove_file(dir.0.join("outside")).unwrap();
        std::os::unix::fs::symlink("/usr", dir.0.join("outside")).unwrap();
        assert_ne!(of(&dir.0).unwrap().sha256, with.sha256);
    }

    #[test]
    fn an_empty_directory_and_lost_and_found_arent_contents() {
        let dir = Dir::new("empty");
        std::fs::write(dir.0.join("a"), b"1").unwrap();
        let before = of(&dir.0).unwrap();
        std::fs::create_dir_all(dir.0.join("empty/deeper")).unwrap();
        std::fs::create_dir_all(dir.0.join("lost+found")).unwrap();
        std::fs::write(dir.0.join("lost+found/x"), b"y").unwrap();
        assert_eq!(of(&dir.0).unwrap(), before);
        // Only at the top: anywhere else it's the script's.
        std::fs::create_dir_all(dir.0.join("sub/lost+found")).unwrap();
        std::fs::write(dir.0.join("sub/lost+found/x"), b"y").unwrap();
        assert_eq!(of(&dir.0).unwrap().files, 2);
    }

    #[test]
    fn a_special_file_is_refused() {
        let dir = Dir::new("fifo");
        let fifo = dir.0.join("pipe");
        rustix::fs::mknodat(
            rustix::fs::CWD,
            &fifo,
            rustix::fs::FileType::Fifo,
            rustix::fs::Mode::from_raw_mode(0o600),
            0,
        )
        .unwrap();
        let error = of(&dir.0).unwrap_err();
        assert!(error.contains("pipe: not a regular file"), "{error}");
    }

    #[test]
    fn a_name_that_isnt_utf8_is_refused() {
        use std::os::unix::ffi::OsStrExt;
        let dir = Dir::new("utf8");
        let name = std::ffi::OsStr::from_bytes(b"caf\xe9");
        if std::fs::write(dir.0.join(name), b"1").is_err() {
            return; // a file system that refuses such names itself
        }
        let error = of(&dir.0).unwrap_err();
        assert!(error.contains("isn't UTF-8"), "{error}");
    }

    #[test]
    fn a_missing_volume_is_an_error() {
        assert!(of(Path::new("/nonexistent/iki-volume")).is_err());
    }
}
