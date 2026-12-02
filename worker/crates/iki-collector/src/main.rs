//! A self-hosted worker that watches instrument folders and submits their verified bytes.

mod api;
mod journal;
mod scan;

use std::collections::{HashMap, HashSet};
use std::env;
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::mpsc::{SyncSender, sync_channel};
use std::time::Duration;

use cap_std::{ambient_authority, fs::Dir};
use iki_protocol::{Capacity, RegisterIn, TransferOutState, WorkerRule};
use iki_worker_client::token::{self, Saved};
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

fn register(state: &Path, server: &str, name: &str) -> Result<(), String> {
    if state.exists() {
        return Err("The collector is already registered. Use a separate state file for a new registration.".to_owned());
    }
    let mut token = String::new();
    io::stdin()
        .read_to_string(&mut token)
        .map_err(|err| err.to_string())?;
    let token = token.trim();
    if !token.starts_with("iki_wreg_") || token.chars().any(char::is_whitespace) {
        return Err("Pass the self-hosted registration token on standard input.".to_owned());
    }
    let url = api::safe_url(server)?;
    let registered = Api::new(&url, token)
        .register(&RegisterIn {
            collection_only: Some(true),
            capacity: Capacity {
                cpu: 1.0,
                memory: 0,
                gpu_count: None,
                gpu_memory: None,
                scratch_disk: None,
            },
            name: name.to_owned(),
            plugins: Vec::new(),
            version: env!("CARGO_PKG_VERSION").to_owned(),
        })
        .map_err(|err| err.to_string())?;
    if registered.tier != "self_hosted" {
        return Err("Use a registration token for a self-hosted worker.".to_owned());
    }
    if let Some(parent) = state.parent().filter(|p| !p.as_os_str().is_empty()) {
        journal::private_dir(parent).map_err(|err| err.to_string())?;
    }
    token::save(
        state,
        &Saved {
            url,
            id: registered.id,
            token: registered.token,
        },
    )
    .map_err(|err| err.to_string())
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
    rule: &WorkerRule,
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
            TransferOutState::Ready | TransferOutState::Missing | TransferOutState::Skipped => {
                journal.state.pending.remove(&id);
                // Save the acknowledgement before deleting the only local copy of a queued file.
                journal.save().map_err(Error::local)?;
                journal::remove_if_there(&journal.spool(id)).map_err(Error::local)?;
            }
            TransferOutState::Pending => {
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
            TransferOutState::Checking | TransferOutState::Scanning => {}
            TransferOutState::Retry => {
                *error = reply
                    .error
                    .unwrap_or_else(|| "Iki deferred the transfer.".to_owned());
            }
            TransferOutState::Failed => {
                *error = reply
                    .error
                    .unwrap_or_else(|| "Iki rejected a collected file.".to_owned());
                if let Some(entry) = journal.state.pending.get_mut(&id) {
                    entry.failed.clone_from(error);
                }
            }
            TransferOutState::Unknown => {
                return Err(Error::local(
                    "The server returned an unknown collection state.",
                ));
            }
        }
    }
    Ok(())
}

fn rule_health(journal: &Journal, rule: &WorkerRule) -> (usize, String) {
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
            error = "This worker has pending observations for an earlier rule version.".to_owned();
        } else if !event.failed.is_empty() {
            error.clone_from(&event.failed);
        }
    }
    (backlog, error)
}

fn reconcile(api: &Api, rule: &WorkerRule, journal: &mut Journal) -> Result<(), Error> {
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
    rule: &WorkerRule,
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

fn report_health(health: &mut Health, rule: &WorkerRule, new: Health) {
    if !new.error.is_empty() && new.error != health.error {
        eprintln!("Collection rule {}: {}", rule.id, new.error);
    }
    *health = new;
}

fn adopt_rules(journal: &mut Journal, rules: Vec<WorkerRule>) {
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

fn run(state: &Path) -> Result<(), String> {
    let registration =
        token::load_any(state).ok_or("The collector's worker registration could not be read.")?;
    let api = Api::new(&api::safe_url(&registration.url)?, &registration.token);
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
    let mut scanners: HashMap<String, Scanner> = HashMap::new();
    let mut reconciled = HashSet::new();
    let mut health = HashMap::<String, Health>::new();
    loop {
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
            let last = health.entry(rule.id.clone()).or_default();
            let Some(leased) =
                claim(&api, &rule, last, online).map_err(|error| error.to_string())?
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
                    report_health(last, &rule, new);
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
            if let Some(preview_id) = &rule.preview_id {
                if leased {
                    let error = scan::preview(&root, &rule)
                        .map_err(Error::local)
                        .and_then(|files| api.preview(&rule, preview_id, files))
                        .err()
                        .map_or_else(String::new, |error| error.to_string());
                    report_health(
                        last,
                        &rule,
                        Health {
                            error,
                            ..Health::default()
                        },
                    );
                }
                continue;
            }
            if rule.started_at.is_none() {
                continue;
            }
            let key = edition_key(&rule);
            if leased && !reconciled.contains(&key) && reconcile(&api, &rule, &mut journal).is_ok()
            {
                reconciled.insert(key.clone());
            }
            let scan = scanners
                .entry(key)
                .or_default()
                .scan(&root, &rule, &mut journal);
            let (waiting, mut error) = match scan {
                Ok(report) => (report.waiting, report.error),
                Err(error) => (0, error.to_string()),
            };
            journal.save().map_err(|err| err.to_string())?;
            if leased && let Err(failure) = send_events(&api, &rule, &mut journal, &mut error) {
                error = failure.to_string();
            }
            let (backlog, queued_error) = rule_health(&journal, &rule);
            if error.is_empty() {
                error = queued_error;
            }
            report_health(
                last,
                &rule,
                Health {
                    backlog: backlog + waiting,
                    error,
                    folder_missing: false,
                },
            );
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
        if changes.recv_timeout(RESCAN).is_ok() {
            std::thread::sleep(DEBOUNCE);
            let _ = changes.try_recv();
        }
    }
}

fn execute(args: &[String]) -> Result<(), String> {
    match args {
        [command, url, name] if command == "register" => register(&state_file()?, url, name),
        [command] if command == "start" => run(&state_file()?),
        [flag] if flag == "--version" => {
            println!("iki-collector {}", env!("CARGO_PKG_VERSION")); // CLI output.
            Ok(())
        }
        _ => Err("Usage: iki-collector register <server-url> <name> (token on stdin) | start | --version".to_owned()),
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
