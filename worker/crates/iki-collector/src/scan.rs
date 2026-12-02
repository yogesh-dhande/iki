//! A scan confines all reads to the folder the machine administrator allowed.

use std::collections::{BTreeSet, HashMap};
use std::fs::OpenOptions;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime};

use cap_std::fs::{Dir, Metadata};
use iki_protocol::{Observation, RuleConfigMode, WorkerRule, globs};
use jiff::Timestamp;
use sha2::{Digest, Sha256};

use crate::journal::{Journal, edition_key, remove_if_there};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Times {
    size: u64,
    modified: SystemTime,
    created: Option<SystemTime>,
}

impl Times {
    fn read(metadata: &Metadata) -> io::Result<Self> {
        Ok(Self {
            size: metadata.len(),
            modified: metadata.modified()?.into_std(),
            created: metadata
                .created()
                .ok()
                .map(cap_std::time::SystemTime::into_std),
        })
    }
}

#[derive(Default)]
pub(crate) struct Scanner {
    stable: HashMap<String, (Times, Instant)>,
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

pub(crate) fn included(rule: &WorkerRule, path: &str) -> bool {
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

pub(crate) fn observation(rule: &WorkerRule, path: String) -> Observation {
    Observation {
        version: rule.version,
        relative_path: path,
        observed_at: Timestamp::now().to_string(),
        sha256: None,
        size: None,
        modified_at: None,
        created_at: None,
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
    Ok(Some(format!("{:x}", checksum.finalize())))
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

impl Scanner {
    fn capture(
        &mut self,
        root: &Dir,
        rule: &WorkerRule,
        path: &str,
        metadata: &Metadata,
        journal: &mut Journal,
    ) -> io::Result<bool> {
        let times = Times::read(metadata)?;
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
        let Some(hash) = stream(root, path, times, None)? else {
            return Ok(false);
        };
        if journal
            .state
            .seen
            .get(&edition_key(rule))
            .and_then(|files| files.get(path))
            .is_some_and(|previous| previous.present && previous.sha256.as_ref() == Some(&hash))
        {
            return Ok(true);
        }
        let mut report = observation(rule, path.to_owned());
        report.sha256 = Some(hash.clone());
        report.size = Some(i64::try_from(times.size).map_err(io::Error::other)?);
        report.modified_at = Some(timestamp(times.modified)?);
        report.created_at = times.created.map(timestamp).transpose()?;
        let spooled = match rule.config.mode.unwrap_or(RuleConfigMode::Upload) {
            RuleConfigMode::Upload => true,
            RuleConfigMode::InPlace => false,
            RuleConfigMode::Unknown => {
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
        Ok(true)
    }

    pub fn scan(
        &mut self,
        root: &Dir,
        rule: &WorkerRule,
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
        Ok(report)
    }

    fn walk(
        &mut self,
        root: &Dir,
        rule: &WorkerRule,
        journal: &mut Journal,
        found: &mut BTreeSet<String>,
        report: &mut ScanReport,
    ) -> io::Result<()> {
        let mut directories = vec![(root.try_clone()?, PathBuf::new())];
        while let Some((dir, prefix)) = directories.pop() {
            for entry in dir.entries()? {
                let entry = entry?;
                let name = entry.file_name();
                let Ok(component) = path_component(&name) else {
                    report.error = "A filename in the watched folder cannot be represented as a collection path.".to_owned();
                    continue;
                };
                let path = prefix.join(component);
                let Some(relative) = path.to_str().map(|text| text.replace('\\', "/")) else {
                    continue;
                };
                let kind = entry.file_type()?;
                if kind.is_dir() {
                    directories.push((entry.open_dir()?, path));
                } else if kind.is_file() && included(rule, &relative) {
                    found.insert(relative.clone());
                    let result = root.symlink_metadata(&relative).and_then(|metadata| {
                        if metadata.is_file() {
                            self.capture(root, rule, &relative, &metadata, journal)
                        } else {
                            Ok(false)
                        }
                    });
                    match result {
                        Ok(true) => {}
                        Ok(false) => report.waiting += 1,
                        Err(error) if error.kind() == io::ErrorKind::NotFound => {
                            report.waiting += 1
                        }
                        Err(error) => report.error = format!("{relative}: {error}"),
                    }
                }
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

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
            let before = Times { size, created: None, modified: SystemTime::UNIX_EPOCH };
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
