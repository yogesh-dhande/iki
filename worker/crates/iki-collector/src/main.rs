//! A self-hosted worker that watches instrument folders and submits their verified bytes.

mod api;
mod journal;
mod scan;

use std::collections::{HashMap, HashSet};
use std::env;
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{RecvTimeoutError, SyncSender, sync_channel};
use std::time::Duration;

use cap_std::{ambient_authority, fs::Dir};
use iki_protocol::{Capacity, CollectionTransferOutState, CollectionWorkerRule, RegisterIn};
use iki_worker_client::token;
use notify::{Event, EventKind, RecommendedWatcher, RecursiveMode, Watcher};

use crate::api::{Api, Error, UploadProgress};
use crate::journal::{Journal, Seen, edition_key};
use crate::scan::Scanner;

const RESCAN: Duration = Duration::from_secs(10);
const DEBOUNCE: Duration = Duration::from_secs(1);

fn state_file() -> Result<PathBuf, String> {
    if let Some(path) = env::var_os("IKI_WORKER_STATE") {
        return Ok(PathBuf::from(path));
    }
    let base = if cfg!(windows) {
        env::var_os("APPDATA").map(PathBuf::from)
    } else {
        env::var_os("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .or_else(|| env::var_os("HOME").map(|home| PathBuf::from(home).join(".config")))
    };
    base.map(|dir| dir.join("iki").join("collector.json"))
        .ok_or_else(|| "Set IKI_WORKER_STATE to the collector's private state file.".to_owned())
}

fn register(
    state: &Path,
    server: &str,
    name: &str,
    token_file: Option<&Path>,
) -> Result<(), String> {
    if token::load_any(state).is_some_and(|worker| !worker.id.is_empty()) {
        return Err("The collector is already registered. Use a separate state file for a new registration.".to_owned());
    }
    let token = token::registration_token(token_file, &|name| env::var(name).ok())?
        .ok_or("Provide the registration token in a file or in IKI_REGISTRATION_TOKEN.")?;
    if !token.starts_with("iki_wreg_") || !token.bytes().all(|byte| byte.is_ascii_graphic()) {
        return Err("Use an Iki registration token for self-hosted file collection.".to_owned());
    }
    let url = api::safe_url(server)?;
    if let Some(parent) = state.parent().filter(|p| !p.as_os_str().is_empty()) {
        journal::private_dir(parent).map_err(|err| err.to_string())?;
    }
    let (saved, registered) = iki_worker_client::enroll(
        &url,
        &token,
        &RegisterIn {
            collection_only: Some(true),
            capacity: Capacity {
                cpu: 1.0,
                memory: 0,
                gpu_count: None,
                gpu_memory: None,
                scratch_disk: None,
            },
            name: name.to_owned(),
            hostname: iki_worker_client::hostname(),
            operating_system: env::consts::OS.to_owned(),
            plugins: Vec::new(),
            version: env!("CARGO_PKG_VERSION").to_owned(),
        },
        Some(state),
    )
    .map_err(|err| err.to_string())?;
    eprintln!(
        "Collector {} at {}. Status: {}. Key fingerprint: {}.",
        saved.id, url, registered.admission, saved.fingerprint,
    );
    Ok(())
}

fn watcher(sender: SyncSender<()>) -> notify::Result<RecommendedWatcher> {
    notify::recommended_watcher(move |event: notify::Result<Event>| {
        if event.is_err() || event.is_ok_and(|event| !matches!(event.kind, EventKind::Access(_))) {
            let _ = sender.try_send(());
        }
    })
}

fn open_source(folder: &Path, private: &[PathBuf]) -> io::Result<(PathBuf, Dir)> {
    if !folder.is_absolute() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "This folder is not absolute on this worker.",
        ));
    }
    let canonical = fs::canonicalize(folder)?;
    if private
        .iter()
        .any(|path| path.starts_with(&canonical) || canonical.starts_with(path))
    {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "A watched folder cannot contain the worker's private state.",
        ));
    }
    let dir = Dir::open_ambient_dir(&canonical, ambient_authority())?;
    Ok((canonical, dir))
}

fn send_events(
    api: &Api,
    rule: &CollectionWorkerRule,
    journal: &mut Journal,
    error: &mut String,
) -> Result<(), Error> {
    let pending: Vec<_> = journal
        .state
        .pending
        .iter()
        .filter(|(_, entry)| {
            entry.rule == rule.id
                && entry.observation.version == rule.version
                && entry.failed.is_empty()
        })
        .map(|(id, _)| *id)
        .collect();
    // Let new folders and the heartbeat make progress even with a large replay.
    for id in pending.into_iter().take(16) {
        let Some(entry) = journal.state.pending.get(&id) else {
            continue;
        };
        if !entry.failed.is_empty() {
            continue;
        }
        let reply = match api.observe(rule, &entry.observation) {
            Ok(reply) => reply,
            Err(err) if err.status == Some(422) => {
                *error = err.to_string();
                if let Some(entry) = journal.state.pending.get_mut(&id) {
                    entry.failed.clone_from(error);
                }
                continue;
            }
            Err(err) if err.status == Some(409) => {
                *error = err.to_string();
                continue;
            }
            Err(err) => return Err(err),
        };
        match reply.state {
            CollectionTransferOutState::Ready
            | CollectionTransferOutState::Missing
            | CollectionTransferOutState::Skipped => {
                journal.state.pending.remove(&id);
                // Save the acknowledgement before deleting the only local copy of a queued file.
                journal.save().map_err(Error::local)?;
                journal::remove_if_there(&journal.spool(id)).map_err(Error::local)?;
            }
            CollectionTransferOutState::Pending => {
                let file = File::open(journal.spool(id)).map_err(Error::local)?;
                let next = match api.upload(rule, &reply, file, entry.next_part) {
                    Ok(UploadProgress::More(next)) => next,
                    Ok(UploadProgress::Verifying) => 1,
                    Err(err) => {
                        if let Some(entry) = journal.state.pending.get_mut(&id) {
                            entry.next_part = 1;
                        }
                        return Err(err);
                    }
                };
                if let Some(entry) = journal.state.pending.get_mut(&id) {
                    entry.next_part = next;
                }
                // A slow upload cannot hold the pass up for the remaining candidates.
                break;
            }
            CollectionTransferOutState::Checking | CollectionTransferOutState::Scanning => {}
            CollectionTransferOutState::Retry => {
                *error = reply
                    .error
                    .unwrap_or_else(|| "Iki deferred the transfer.".to_owned());
            }
            CollectionTransferOutState::Failed => {
                *error = reply
                    .error
                    .unwrap_or_else(|| "Iki rejected a collected file.".to_owned());
                if let Some(entry) = journal.state.pending.get_mut(&id) {
                    entry.failed.clone_from(error);
                }
            }
            CollectionTransferOutState::Unknown => {
                return Err(Error::local(
                    "The server returned an unknown collection state.",
                ));
            }
        }
    }
    Ok(())
}

fn rule_health(journal: &Journal, rule: &CollectionWorkerRule) -> (usize, String) {
    let mut backlog = 0;
    let mut error = String::new();
    for event in journal
        .state
        .pending
        .values()
        .filter(|item| item.rule == rule.id)
    {
        backlog += 1;
        if event.observation.version != rule.version {
            "This worker has pending observations for an earlier rule version."
                .clone_into(&mut error);
        } else if !event.failed.is_empty() {
            error.clone_from(&event.failed);
        }
    }
    (backlog, error)
}

fn reconcile(api: &Api, rule: &CollectionWorkerRule, journal: &mut Journal) -> Result<(), Error> {
    let seen = journal.state.seen.entry(edition_key(rule)).or_default();
    for source in api.sources(rule)? {
        seen.entry(source.relative_path).or_insert(Seen {
            present: true,
            sha256: None,
        });
    }
    Ok(())
}

#[derive(Default)]
struct Health {
    backlog: usize,
    error: String,
    folder_missing: bool,
}

fn claim(
    api: &Api,
    rule: &CollectionWorkerRule,
    health: &Health,
    online: bool,
) -> Result<Option<bool>, Error> {
    if !online {
        return Ok(Some(false));
    }
    match api.health(rule, health.backlog, &health.error, health.folder_missing) {
        Ok(()) => Ok(Some(true)),
        Err(error) if matches!(error.status, Some(404 | 409)) => Ok(None),
        Err(error) if error.status == Some(401) => Err(error),
        Err(_) => Ok(Some(false)),
    }
}

fn report_health(health: &mut Health, rule: &CollectionWorkerRule, new: Health) {
    if !new.error.is_empty() && new.error != health.error {
        eprintln!("Collection rule {}: {}", rule.id, new.error);
    }
    *health = new;
}

fn adopt_rules(journal: &mut Journal, rules: Vec<CollectionWorkerRule>) {
    for next in &rules {
        let date_edit = journal.state.rules.iter().any(|old| {
            old.id == next.id
                && old.version != next.version
                && next.started_at.is_some()
                && old.started_at == next.started_at
        });
        if date_edit {
            for pending in journal
                .state
                .pending
                .values_mut()
                .filter(|entry| entry.rule == next.id)
            {
                pending.observation.version = next.version;
            }
        }
    }
    journal.state.rules = rules;
}

#[derive(Default)]
struct RuleProgress {
    edition: Option<i64>,
    reconciled: bool,
    scanner: Scanner,
    health: Health,
}

fn send_preview(api: &Api, rule: &CollectionWorkerRule, root: &Dir, id: &str) -> Result<(), Error> {
    let mut files = Vec::with_capacity(16);
    api.preview_batch(rule, id, Vec::new(), true, false)?;
    scan::preview(root, rule, |file| {
        files.push(file);
        if files.len() == 16 {
            api.preview_batch(rule, id, std::mem::take(&mut files), false, false)
                .map_err(|err| io::Error::other(err.to_string()))?;
        }
        Ok(())
    })
    .map_err(Error::local)?;
    api.preview_batch(rule, id, files, false, true)
}

fn process_rule(
    api: &Api,
    rule: &CollectionWorkerRule,
    root: &Dir,
    leased: bool,
    journal: &mut Journal,
    progress: &mut RuleProgress,
) -> Result<Health, String> {
    if let Some(preview_id) = &rule.preview_id {
        let error = if leased {
            send_preview(api, rule, root, preview_id)
                .err()
                .map_or_else(String::new, |error| error.to_string())
        } else {
            String::new()
        };
        return Ok(Health {
            error,
            ..Health::default()
        });
    }
    if rule.started_at.is_none() {
        return Ok(Health::default());
    }
    if progress.edition != Some(rule.version) {
        progress.edition = Some(rule.version);
        progress.scanner = Scanner::default();
        progress.reconciled = false;
    }
    if leased && !progress.reconciled {
        progress.reconciled = reconcile(api, rule, journal).is_ok();
    }
    let (waiting, mut error) = match progress.scanner.scan(root, rule, journal) {
        Ok(report) => (report.waiting, report.error),
        Err(error) => (0, error.to_string()),
    };
    journal.save().map_err(|err| err.to_string())?;
    if leased && let Err(failure) = send_events(api, rule, journal, &mut error) {
        error = failure.to_string();
    }
    let (backlog, queued_error) = rule_health(journal, rule);
    if error.is_empty() {
        error = queued_error;
    }
    Ok(Health {
        backlog: backlog + waiting,
        error,
        folder_missing: false,
    })
}

fn run(state: &Path, stop: &AtomicBool) -> Result<(), String> {
    let registration =
        token::load_any(state).ok_or("The collector's worker registration could not be read.")?;
    api::safe_url(&registration.url)?;
    let api = Api::registered(registration, state.to_owned()).map_err(|error| error.to_string())?;
    let dir = state.with_extension("collection");
    let mut journal =
        Journal::open(dir.clone()).map_err(|err| format!("Open the collection journal: {err}"))?;
    let private = [state.to_owned(), dir]
        .into_iter()
        .map(fs::canonicalize)
        .collect::<io::Result<Vec<_>>>()
        .map_err(|error| error.to_string())?;
    let (event, changes) = sync_channel(1);
    let mut watch = watcher(event).ok();
    let mut watching = HashSet::new();
    let mut progress = HashMap::<String, RuleProgress>::new();
    while !stop.load(Ordering::SeqCst) {
        let online = match api.rules() {
            Ok(rules) => {
                if rules != journal.state.rules {
                    adopt_rules(&mut journal, rules);
                    journal.save().map_err(|err| err.to_string())?;
                }
                true
            }
            Err(error) if error.status == Some(401) => return Err(error.to_string()),
            Err(error) => {
                eprintln!("Collection server unavailable: {error}");
                false
            }
        };
        let mut active_watches = HashSet::new();
        for rule in journal.state.rules.clone() {
            let state = progress.entry(rule.id.clone()).or_default();
            let Some(leased) =
                claim(&api, &rule, &state.health, online).map_err(|error| error.to_string())?
            else {
                continue;
            };
            let (path, root) = match open_source(Path::new(&rule.config.folder), &private) {
                Ok(source) => source,
                Err(error) => {
                    let new = Health {
                        backlog: rule_health(&journal, &rule).0,
                        folder_missing: matches!(
                            error.kind(),
                            io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
                        ),
                        error: error.to_string(),
                    };
                    report_health(&mut state.health, &rule, new);
                    continue;
                }
            };
            if let Some(watcher) = &mut watch {
                if !watching.contains(&path)
                    && watcher.watch(&path, RecursiveMode::Recursive).is_ok()
                {
                    watching.insert(path.clone());
                }
                active_watches.insert(path);
            }
            let new = process_rule(&api, &rule, &root, leased, &mut journal, state)?;
            report_health(&mut state.health, &rule, new);
        }
        if let Some(watch) = &mut watch {
            watching.retain(|path| {
                if active_watches.contains(path) {
                    true
                } else {
                    let _ = watch.unwatch(path);
                    false
                }
            });
        }
        journal.save().map_err(|err| err.to_string())?;
        match changes.recv_timeout(RESCAN) {
            Ok(()) => {
                std::thread::sleep(DEBOUNCE);
                let _ = changes.try_recv();
            }
            Err(RecvTimeoutError::Disconnected) => std::thread::sleep(RESCAN),
            Err(RecvTimeoutError::Timeout) => {}
        }
    }
    Ok(())
}

#[cfg(windows)]
fn windows_service(settings: PathBuf) -> Result<(), String> {
    #[derive(serde::Deserialize)]
    struct ServiceSettings {
        server: String,
        name: String,
        token_file: PathBuf,
        state_file: PathBuf,
    }

    iki_worker_client::windows_service::dispatch(move |stop| {
        while !stop.load(Ordering::Relaxed) {
            let contents = match fs::read(&settings) {
                Ok(contents) => contents,
                Err(error) if error.kind() == io::ErrorKind::NotFound => {
                    std::thread::sleep(DEBOUNCE);
                    continue;
                }
                Err(error) => return Err(error.to_string()),
            };
            let config: ServiceSettings =
                serde_json::from_slice(&contents).map_err(|error| error.to_string())?;
            if token::load_any(&config.state_file).is_none_or(|worker| worker.id.is_empty()) {
                if !config
                    .token_file
                    .try_exists()
                    .map_err(|error| error.to_string())?
                {
                    std::thread::sleep(DEBOUNCE);
                    continue;
                }
                register(
                    &config.state_file,
                    &config.server,
                    &config.name,
                    Some(&config.token_file),
                )?;
            }
            return run(&config.state_file, stop);
        }
        Ok(())
    })
}

fn execute(args: &[String]) -> Result<(), String> {
    match args {
        [command, url, name] if command == "register" => register(&state_file()?, url, name, None),
        [command, url, name, flag, file] if command == "register" && flag == "--token-file" => {
            register(&state_file()?, url, name, Some(Path::new(file)))
        }
        [command] if command == "status" => {
            let saved = token::load_any(&state_file()?).ok_or("This machine has no collector registration.")?;
            writeln!(io::stdout().lock(), "Collector {} at {}. Key fingerprint: {}.", saved.id, saved.url, saved.fingerprint)
                .map_err(|error| error.to_string())
        }
        [command] if command == "start" => run(&state_file()?, &AtomicBool::new(false)),
        #[cfg(windows)]
        [command, settings] if command == "service" => windows_service(PathBuf::from(settings)),
        [flag] if flag == "--version" => {
            writeln!(io::stdout().lock(), "iki-collector {}", env!("CARGO_PKG_VERSION"))
                .map_err(|error| error.to_string())
        }
        _ => Err("Usage: iki-collector register <server-url> <name> [--token-file <path>] | status | start | --version".to_owned()),
    }
}

fn main() -> ExitCode {
    match execute(&env::args().skip(1).collect::<Vec<_>>()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("iki-collector: {error}");
            ExitCode::FAILURE
        }
    }
}
