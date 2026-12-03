//! A scan confines all reads to the folder the machine administrator allowed.

use std::collections::{BTreeSet, HashMap};
use std::fs::OpenOptions;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime};

use base64::{Engine, engine::general_purpose::STANDARD};
use cap_std::fs::{Dir, Metadata};
use iki_protocol::{
    CollectionObservation, CollectionPreviewFile, CollectionRuleConfigMode, CollectionWorkerRule,
    globs,
};
use jiff::Timestamp;
use sha2::{Digest, Sha256};

use crate::journal::{Journal, edition_key, remove_if_there};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Times {
    size: u64,
    modified: SystemTime,
    created: Option<SystemTime>,
    changed: Option<Timestamp>,
}

impl Times {
    fn read(metadata: &Metadata) -> io::Result<Self> {
        #[cfg(unix)]
        let changed = {
            use cap_std::fs::MetadataExt;
            let nanos =
                i128::from(metadata.ctime()) * 1_000_000_000 + i128::from(metadata.ctime_nsec());
            Timestamp::from_nanosecond(nanos).ok()
        };
        #[cfg(not(unix))]
        let changed = None;
        let created = if cfg!(windows) {
            metadata
                .created()
                .ok()
                .map(cap_std::time::SystemTime::into_std)
        } else {
            None
        };
        Ok(Self {
            size: metadata.len(),
            modified: metadata.modified()?.into_std(),
            created,
            changed,
        })
    }
}

#[derive(Default)]
pub(crate) struct Scanner {
    stable: HashMap<String, (Times, Instant)>,
    checked: HashMap<String, (Times, Instant)>,
}

fn complete_since(
    previous: Option<(Times, Instant)>,
    current: Times,
    now: Instant,
    window: Duration,
) -> (Instant, bool) {
    if let Some((seen, since)) = previous
        && seen == current
    {
        return (since, now.saturating_duration_since(since) >= window);
    }
    (now, false)
}

pub(crate) fn included(rule: &CollectionWorkerRule, path: &str) -> bool {
    let config = &rule.config;
    !config
        .marker_suffix
        .as_ref()
        .is_some_and(|suffix| path.ends_with(suffix))
        && config
            .include
            .as_ref()
            .is_none_or(|include| include.iter().any(|glob| globs::matches(glob, path)))
        && config
            .exclude
            .as_ref()
            .is_none_or(|exclude| !exclude.iter().any(|glob| globs::matches(glob, path)))
}

pub(crate) fn observation(rule: &CollectionWorkerRule, path: String) -> CollectionObservation {
    CollectionObservation {
        version: rule.version,
        relative_path: path,
        observed_at: Timestamp::now().to_string(),
        sha256: None,
        size: None,
        modified_at: None,
        created_at: None,
        changed_at: None,
        first_seen_at: None,
    }
}

fn timestamp(when: SystemTime) -> io::Result<String> {
    Ok(Timestamp::try_from(when)
        .map_err(io::Error::other)?
        .to_string())
}

fn path_component(name: &std::ffi::OsStr) -> io::Result<&str> {
    name.to_str()
        .filter(|s| !s.contains(['/', '\\', ':']) && !s.chars().any(char::is_control))
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidData,
                "An instrument filename cannot be represented as a collection path.",
            )
        })
}

fn stream(
    dir: &Dir,
    path: &str,
    before: Times,
    output: Option<&Path>,
) -> io::Result<Option<String>> {
    let mut file = dir.open(path)?;
    let opened = file.metadata()?;
    if !opened.is_file() || Times::read(&opened)? != before {
        return Ok(None);
    }
    let mut destination = output
        .map(|path| {
            let mut options = OpenOptions::new();
            options.write(true).create_new(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                options.mode(0o600);
            }
            options.open(path)
        })
        .transpose()?;
    let mut checksum = Sha256::new();
    let mut buffer = vec![0; 64 * 1024];
    let mut seen = 0;
    loop {
        let n = file.read(&mut buffer)?;
        if n == 0 {
            break;
        }
        seen += u64::try_from(n).map_err(io::Error::other)?;
        if seen > before.size {
            return Ok(None);
        }
        checksum.update(&buffer[..n]);
        if let Some(out) = &mut destination {
            out.write_all(&buffer[..n])?;
        }
    }
    let after = dir.symlink_metadata(path)?;
    if !after.is_file()
        || seen != before.size
        || Times::read(&after)? != before
        || Times::read(&file.metadata()?)? != before
    {
        return Ok(None);
    }
    if let Some(result) = destination {
        result.sync_all()?;
    }
    Ok(Some(hex::encode(checksum.finalize())))
}

fn marker_ready(dir: &Dir, path: &str, suffix: &str, times: Times) -> io::Result<bool> {
    match dir.symlink_metadata(format!("{path}{suffix}")) {
        Ok(marker) => Ok(marker.is_file() && marker.modified()?.into_std() >= times.modified),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

pub(crate) struct ScanReport {
    pub waiting: usize,
    pub error: String,
}

fn source_key(rule: &CollectionWorkerRule) -> String {
    format!("{}\0{}", rule.id, rule.config.folder)
}

impl Scanner {
    fn capture(
        &mut self,
        root: &Dir,
        rule: &CollectionWorkerRule,
        path: &str,
        metadata: &Metadata,
        journal: &mut Journal,
    ) -> io::Result<bool> {
        let times = Times::read(metadata)?;
        let key = edition_key(rule);
        let modified = Timestamp::try_from(times.modified).map_err(io::Error::other)?;
        let cutoff = rule
            .effective_from
            .as_deref()
            .map(str::parse::<Timestamp>)
            .transpose()
            .map_err(io::Error::other)?;
        let previously_seen = journal
            .state
            .seen
            .get(&key)
            .is_some_and(|known| known.contains_key(path));
        let source = source_key(rule);
        let first = journal.state.first_seen.entry(source.clone()).or_default();
        let first_seen_at = first
            .entry(path.to_owned())
            .or_insert_with(|| Timestamp::now().to_string());
        if cutoff.is_some_and(|date| modified < date) && !previously_seen {
            return Ok(true);
        }
        let now = Instant::now();
        let window = Duration::from_secs(
            u64::try_from(rule.config.stable_seconds.unwrap_or(10)).map_err(io::Error::other)?,
        );
        let (since, stable) = complete_since(self.stable.get(path).copied(), times, now, window);
        self.stable.insert(path.to_owned(), (times, since));
        let ready = match rule.config.marker_suffix.as_deref() {
            Some(suffix) => marker_ready(root, path, suffix, times)?,
            None => stable,
        };
        if !ready {
            return Ok(false);
        }
        if self.checked.get(path).is_some_and(|(before, checked)| {
            *before == times && now.saturating_duration_since(*checked) < Duration::from_secs(120)
        }) {
            first.remove(path);
            return Ok(true);
        }
        let Some(hash) = stream(root, path, times, None)? else {
            return Ok(false);
        };
        if journal
            .state
            .seen
            .get(&key)
            .and_then(|files| files.get(path))
            .is_some_and(|previous| previous.present && previous.sha256.as_ref() == Some(&hash))
        {
            self.checked.insert(path.to_owned(), (times, now));
            first.remove(path);
            return Ok(true);
        }
        let mut report = observation(rule, path.to_owned());
        report.sha256 = Some(hash.clone());
        report.size = Some(i64::try_from(times.size).map_err(io::Error::other)?);
        report.modified_at = Some(modified.to_string());
        report.changed_at = times.changed.map(|value| value.to_string());
        report.first_seen_at = Some(first_seen_at.clone());
        report.created_at = times.created.map(timestamp).transpose()?;
        let spooled = match rule.config.mode.unwrap_or(CollectionRuleConfigMode::Upload) {
            CollectionRuleConfigMode::Upload => true,
            CollectionRuleConfigMode::InPlace => false,
            CollectionRuleConfigMode::Unknown => {
                return Err(io::Error::other(
                    "This rule uses an unknown collection mode.",
                ));
            }
        };
        if spooled {
            let target = journal.capture_path();
            remove_if_there(&target)?;
            if stream(root, path, times, Some(&target))? != Some(hash) {
                remove_if_there(&target)?;
                return Ok(false);
            }
        }
        journal.record(rule, report, spooled)?;
        if let Some(first) = journal.state.first_seen.get_mut(&source) {
            first.remove(path);
        }
        self.checked.insert(path.to_owned(), (times, now));
        Ok(true)
    }

    pub fn scan(
        &mut self,
        root: &Dir,
        rule: &CollectionWorkerRule,
        journal: &mut Journal,
    ) -> io::Result<ScanReport> {
        let mut report = ScanReport {
            waiting: 0,
            error: String::new(),
        };
        let mut found = BTreeSet::new();
        self.walk(root, rule, journal, &mut found, &mut report)?;
        if report.error.is_empty() {
            let missing: Vec<String> = journal
                .state
                .seen
                .get(&edition_key(rule))
                .into_iter()
                .flat_map(|seen| seen.iter())
                .filter(|(path, seen)| {
                    seen.present && included(rule, path) && !found.contains(*path)
                })
                .filter_map(|(path, _)| match root.symlink_metadata(path) {
                    Err(error) if error.kind() == io::ErrorKind::NotFound => Some(path.clone()),
                    _ => None,
                })
                .collect();
            for path in missing {
                journal.record(rule, observation(rule, path), false)?;
            }
        }
        self.stable.retain(|path, _| found.contains(path));
        self.checked.retain(|path, _| found.contains(path));
        if report.error.is_empty()
            && let Some(first) = journal.state.first_seen.get_mut(&source_key(rule))
        {
            first.retain(|path, _| found.contains(path));
        }
        Ok(report)
    }

    fn walk(
        &mut self,
        root: &Dir,
        rule: &CollectionWorkerRule,
        journal: &mut Journal,
        found: &mut BTreeSet<String>,
        report: &mut ScanReport,
    ) -> io::Result<()> {
        walk(root, rule, |relative, metadata| {
            found.insert(relative.to_owned());
            match self.capture(root, rule, relative, metadata, journal) {
                Ok(true) => {}
                Ok(false) => report.waiting += 1,
                Err(error) if error.kind() == io::ErrorKind::NotFound => report.waiting += 1,
                Err(error) => report.error = format!("{relative}: {error}"),
            }
            Ok(())
        })
    }
}

fn walk(
    root: &Dir,
    rule: &CollectionWorkerRule,
    mut file: impl FnMut(&str, &Metadata) -> io::Result<()>,
) -> io::Result<()> {
    let mut directories = vec![(root.try_clone()?, PathBuf::new())];
    while let Some((dir, prefix)) = directories.pop() {
        for entry in dir.entries()? {
            let entry = entry?;
            let name = entry.file_name();
            let path = prefix.join(path_component(&name)?);
            let relative = path
                .to_str()
                .ok_or_else(|| io::Error::other("Unrepresentable source path."))?
                .replace('\\', "/");
            let kind = entry.file_type()?;
            if kind.is_dir() {
                directories.push((entry.open_dir()?, path));
            } else if kind.is_file() && included(rule, &relative) {
                let metadata = match root.symlink_metadata(&relative) {
                    Ok(metadata) if metadata.is_file() => metadata,
                    Ok(_) => continue,
                    Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
                    Err(error) => return Err(error),
                };
                file(&relative, &metadata)?;
            }
        }
    }
    Ok(())
}

pub(crate) fn preview(
    root: &Dir,
    rule: &CollectionWorkerRule,
    mut report: impl FnMut(CollectionPreviewFile) -> io::Result<()>,
) -> io::Result<()> {
    let content_linking = rule
        .config
        .linking
        .as_ref()
        .is_some_and(|link| link.content_field.is_some());
    walk(root, rule, |relative, metadata| {
        let times = Times::read(metadata)?;
        let complete = if let Some(suffix) = rule.config.marker_suffix.as_deref() {
            marker_ready(root, relative, suffix, times)?
        } else {
            // An inventory cannot establish that an earlier mtime was observed twice.
            false
        };
        let csv = relative.to_ascii_lowercase().ends_with(".csv");
        let csv_prefix = if content_linking && csv {
            let mut data = Vec::new();
            root.open(relative)?
                .take(16 * 1024)
                .read_to_end(&mut data)?;
            Some(STANDARD.encode(data))
        } else {
            None
        };
        report(CollectionPreviewFile {
            relative_path: relative.to_owned(),
            size: i64::try_from(times.size).map_err(io::Error::other)?,
            complete,
            modified_at: timestamp(times.modified)?,
            csv_prefix,
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    struct Scratch(PathBuf);

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn marker_capture_is_durable_and_records_changes_and_removal() -> io::Result<()> {
        use cap_std::ambient_authority;
        use std::fs::{self, FileTimes, OpenOptions};

        fn mark_complete(source: &Path, marker: &Path) -> io::Result<()> {
            let modified = fs::metadata(source)?.modified()? + Duration::from_secs(1);
            OpenOptions::new()
                .write(true)
                .create(true)
                .truncate(true)
                .open(marker)?
                .set_times(FileTimes::new().set_modified(modified))
        }

        let scratch = Scratch(std::env::temp_dir().join(format!(
            "iki-collector-{}-{}",
            std::process::id(),
            Timestamp::now().as_nanosecond()
        )));
        let folder = scratch.0.join("instrument");
        let state = scratch.0.join("private-journal");
        fs::create_dir_all(folder.join("run"))?;
        let source = folder.join("run").join("plate.csv");
        let marker = folder.join("run").join("plate.csv.done");
        fs::write(&source, b"first chunk")?;
        let root = Dir::open_ambient_dir(&folder, ambient_authority())?;
        let mut rule: CollectionWorkerRule = serde_json::from_value(serde_json::json!({
            "id": "reader",
            "version": 1,
            "config": {
                "folder": folder,
                "instrument": "Reader",
                "marker_suffix": ".done",
                "include": ["**/*.csv"],
            }
        }))?;
        rule.effective_from = Some("9999-01-01T00:00:00Z".to_owned());
        let first_seen = {
            let mut journal = Journal::open(state.clone())?;
            let mut scanner = Scanner::default();
            assert_eq!(scanner.scan(&root, &rule, &mut journal)?.waiting, 0);
            assert!(journal.state.pending.is_empty());
            journal.save()?;
            journal.state.first_seen[&source_key(&rule)]["run/plate.csv"].clone()
        };
        {
            rule.version += 1;
            rule.effective_from = None;
            let mut journal = Journal::open(state.clone())?;
            let mut scanner = Scanner::default();
            assert_eq!(scanner.scan(&root, &rule, &mut journal)?.waiting, 1);
            assert!(journal.state.pending.is_empty());
            fs::write(&source, b"first chunk and final readings")?;
            mark_complete(&source, &marker)?;
            assert_eq!(scanner.scan(&root, &rule, &mut journal)?.waiting, 0);
            assert_eq!(journal.state.pending.len(), 1);
            assert_eq!(
                journal.state.pending[&0]
                    .observation
                    .first_seen_at
                    .as_deref(),
                Some(first_seen.as_str())
            );
            assert_eq!(fs::read(journal.spool(0))?, fs::read(&source)?);
            journal.save()?;
        }
        let mut journal = Journal::open(state)?;
        let mut scanner = Scanner::default();
        scanner.scan(&root, &rule, &mut journal)?;
        assert_eq!(journal.state.pending.len(), 1);
        fs::write(&source, b"corrected raw readings")?;
        mark_complete(&source, &marker)?;
        scanner.scan(&root, &rule, &mut journal)?;
        assert_eq!(journal.state.pending.len(), 2);
        assert_eq!(
            fs::read(journal.spool(0))?,
            b"first chunk and final readings"
        );
        assert_eq!(fs::read(journal.spool(1))?, b"corrected raw readings");
        fs::remove_file(&source)?;
        scanner.scan(&root, &rule, &mut journal)?;
        assert_eq!(journal.state.pending.len(), 3);
        assert_eq!(
            journal.state.pending[&2].observation.relative_path,
            "run/plate.csv"
        );
        assert_eq!(journal.state.pending[&2].observation.sha256, None);
        scanner.scan(&root, &rule, &mut journal)?;
        assert_eq!(journal.state.pending.len(), 3);
        Ok(())
    }

    proptest! {
        #[test]
        fn signed_size_or_time_changes_reset_the_stability_window(
            size in 0..u64::MAX,
            seconds in 1..3600_u64,
            change_size in any::<bool>(),
            change_time in any::<bool>(),
            elapsed in 0..7200_u64,
        ) {
            let start = Instant::now();
            let before = Times { size, created: None, changed: None, modified: SystemTime::UNIX_EPOCH };
            let after = Times {
                size: size + u64::from(change_size),
                modified: before.modified + Duration::from_secs(u64::from(change_time)),
                ..before
            };
            let now = start + Duration::from_secs(elapsed);
            let (since, complete) = complete_since(Some((before, start)), after, now, Duration::from_secs(seconds));
            prop_assert_eq!(complete, !change_size && !change_time && elapsed >= seconds);
            prop_assert_eq!(since, if change_size || change_time { now } else { start });
        }
    }
}
