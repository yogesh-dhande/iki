//! The worker's durable, private queue. A snapshot is committed before anything is sent.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};

use iki_protocol::{CollectionObservation, CollectionWorkerRule};
use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize, Default)]
#[serde(default)]
pub(crate) struct State {
    pub rules: Vec<CollectionWorkerRule>,
    pub seen: BTreeMap<String, BTreeMap<String, Seen>>,
    pub first_seen: BTreeMap<String, BTreeMap<String, String>>,
    pub pending: BTreeMap<u64, Pending>,
    next: u64,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Seen {
    pub present: bool,
    pub sha256: Option<String>,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Pending {
    pub rule: String,
    pub observation: CollectionObservation,
    pub spooled: bool,
    #[serde(default)]
    pub next_part: i64,
    #[serde(default)]
    pub failed: String,
}

pub(crate) struct Journal {
    pub state: State,
    dir: PathBuf,
    _lock: File,
}

pub(crate) fn private_dir(path: &Path) -> io::Result<()> {
    let mut builder = fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)
}

pub(crate) fn write_json(path: &Path, value: &impl Serialize) -> io::Result<()> {
    let bytes = serde_json::to_vec(value)?;
    let partial = path.with_extension("partial");
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    // A process interrupted during its preceding write may have left this temporary file.
    remove_if_there(&partial)?;
    let mut file = options.open(&partial)?;
    file.write_all(&bytes)?;
    file.sync_all()?;
    drop(file);
    fs::rename(partial, path)?;
    #[cfg(unix)]
    if let Some(parent) = path.parent().filter(|dir| !dir.as_os_str().is_empty()) {
        File::open(parent)?.sync_all()?;
    }
    Ok(())
}

pub(crate) fn remove_if_there(path: &Path) -> io::Result<()> {
    match fs::remove_file(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

impl Journal {
    pub fn open(dir: PathBuf) -> io::Result<Self> {
        private_dir(&dir)?;
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(dir.join("lock"))?;
        lock.try_lock().map_err(io::Error::other)?;
        let state = match fs::read(dir.join("journal.json")) {
            Ok(bytes) => serde_json::from_slice::<State>(&bytes)?,
            Err(error) if error.kind() == io::ErrorKind::NotFound => State::default(),
            Err(error) => return Err(error),
        };
        let journal = Self {
            state,
            dir,
            _lock: lock,
        };
        journal.clean_spool()?;
        Ok(journal)
    }

    pub fn save(&self) -> io::Result<()> {
        write_json(&self.dir.join("journal.json"), &self.state)
    }

    pub fn spool(&self, id: u64) -> PathBuf {
        self.dir.join(format!("{id}.spool"))
    }

    pub fn capture_path(&self) -> PathBuf {
        self.dir.join("capture.partial")
    }

    pub fn record(
        &mut self,
        rule: &CollectionWorkerRule,
        observation: CollectionObservation,
        spooled: bool,
    ) -> io::Result<()> {
        let id = self.state.next;
        if spooled {
            fs::rename(self.capture_path(), self.spool(id))?;
        }
        self.state.next += 1;
        self.state
            .seen
            .entry(edition_key(rule))
            .or_default()
            .insert(
                observation.relative_path.clone(),
                Seen {
                    present: observation.sha256.is_some(),
                    sha256: observation.sha256.clone(),
                },
            );
        self.state.pending.insert(
            id,
            Pending {
                rule: rule.id.clone(),
                observation,
                spooled,
                next_part: 1,
                failed: String::new(),
            },
        );
        Ok(())
    }

    pub fn clean_spool(&self) -> io::Result<()> {
        let needed: BTreeSet<_> = self
            .state
            .pending
            .iter()
            .filter(|(_, event)| event.spooled)
            .map(|(id, _)| self.spool(*id))
            .collect();
        for entry in fs::read_dir(&self.dir)? {
            let path = entry?.path();
            if path.extension().is_some_and(|ext| ext == "spool") && !needed.contains(&path) {
                remove_if_there(&path)?;
            }
        }
        remove_if_there(&self.capture_path())
    }
}

pub(crate) fn edition_key(rule: &CollectionWorkerRule) -> String {
    format!("{}:{}", rule.id, rule.version)
}
