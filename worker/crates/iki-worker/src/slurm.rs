//! A Slurm cluster's worker (ADR 0133): on the cluster's login node, it leases the jobs
//! the deployment's Slurm templates place on the cluster, many at once, and submits each
//! with `sbatch` rather than running it itself.
//!
//! Each job is staged on the login node into its own directory under
//! `IKI_SLURM_WORK_DIR`, on a file system the compute nodes share, so they need no way to
//! Iki or object storage: its input files, `input.json`, its plugin's code, and the
//! command to run (`step.json`). Its secrets and proxy credentials go in `secrets.json`,
//! which the job reads once and deletes; the worker's own token is never there. On its
//! node, `iki-worker slurm-step` runs the command in the environment's image under
//! Apptainer (`step`), pulled by its digest once its signature checks out (`image`).
//!
//! While it waits in the cluster's queue and runs, the worker renews its lease, says what
//! Slurm reports of it, and streams the log its command writes. One `squeue` asks after
//! every job the worker holds, every `IKI_SLURM_POLL_SECONDS`. One heartbeat renews every
//! job's lease (ADR 0440), and one long-poll watches every job for cancels, besides the
//! heartbeat, so a cancelled run is `scancel`led at once (ADR 0167). Once a job has left the queue, `sacct` says how it ended and what it
//! used, which the server prices it by; its results go up from the login node.
//!
//! The worker can restart while its jobs wait and run: their leases outlast it, and each
//! job's directory keeps what it needs (`slurm.json`) to pick the job up again, and how
//! far its log has reached the server (`log.json`), to carry on from there, with why its
//! command said it failed up to there. A job whose
//! lease went elsewhere meanwhile is `scancel`led; one whose server can't be reached waits
//! until it can say.

pub mod commands;
pub mod image;
pub mod step;

use std::collections::{BTreeMap, BTreeSet};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::ExitStatus;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, PoisonError, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use iki_protocol::{
    FailInReason, HeartbeatIn, HeartbeatInState, HeartbeatOut, HeartbeatsIn, HeartbeatsOut,
    RunInput, RunInputJobSlurm, SlurmAllocIn, SlurmIn, SlurmInState, SlurmUsageIn, fill, paths,
};
use serde::{Deserialize, Serialize};

use crate::api::{self, Api, Error};
use crate::config::Config;
use crate::job::{self, Dirs, Ended, Held, Host, Job, Plan, Ran, Renewal, Report, Stop};
use crate::logs;
use crate::plugins;
use crate::say;
use commands::{Accounted, Phase, Queued, Slurm};

/// How a cluster's worker is set up, from `IKI_SLURM_*`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Settings {
    /// Where each job's directory goes, on a file system the compute nodes mount at the
    /// same path.
    pub work_dir: PathBuf,
    /// Where images are kept as SIF files, shared by every job.
    pub image_cache: PathBuf,
    pub slurm: Slurm,
    pub tools: image::Tools,
    /// The most jobs it holds at once. The templates' `max_concurrent` limits them too.
    pub max_jobs: usize,
    /// How often it asks `squeue` after its jobs.
    pub poll_every: Duration,
}

impl Settings {
    /// The settings, if `IKI_SLURM_WORK_DIR` says this worker submits to Slurm.
    pub fn from_env(get: &dyn Fn(&str) -> Option<String>) -> Result<Option<Self>, String> {
        let Some(work_dir) = get("IKI_SLURM_WORK_DIR").map(PathBuf::from) else {
            return Ok(None);
        };
        if !work_dir.is_absolute() {
            return Err(
                "IKI_SLURM_WORK_DIR must be an absolute directory that the cluster's \
                 compute nodes mount at the same path."
                    .to_owned(),
            );
        }
        let number = |name: &str, default: u64| -> Result<u64, String> {
            get(name).map_or(Ok(default), |raw| {
                raw.parse::<u64>()
                    .ok()
                    .filter(|n| *n > 0)
                    .ok_or_else(|| format!("{name} must be a whole number above 0."))
            })
        };
        Ok(Some(Self {
            image_cache: get("IKI_SLURM_IMAGE_CACHE")
                .map_or_else(|| work_dir.join("images"), PathBuf::from),
            slurm: Slurm {
                bin: get("IKI_SLURM_BIN").map(PathBuf::from),
            },
            tools: image::Tools {
                // Compute nodes run it by the path the login node finds it at: a batch
                // job's PATH is the node's, not the worker's.
                apptainer: found(
                    &get("IKI_APPTAINER").unwrap_or_else(|| "apptainer".to_owned()),
                    get("PATH").as_deref(),
                )
                .ok_or(
                    "Couldn't find apptainer on PATH: install Apptainer on the login node and \
                     compute nodes, at the same path, or set IKI_APPTAINER.",
                )?,
                cosign: get("IKI_COSIGN").unwrap_or_else(|| "cosign".to_owned()),
            },
            max_jobs: match number("IKI_SLURM_MAX_JOBS", 100)? {
                n if n > MAX_JOBS as u64 => {
                    return Err(format!("IKI_SLURM_MAX_JOBS must be at most {MAX_JOBS}."));
                }
                n => usize::try_from(n).unwrap_or(100),
            },
            poll_every: Duration::from_secs(number("IKI_SLURM_POLL_SECONDS", 15)?),
            work_dir,
        }))
    }
}

/// The most jobs a worker holds at once: as many as one watch for cancels covers.
const MAX_JOBS: usize = 1000;

/// `program`'s absolute path: as given if it's a path, else the first on `path`.
fn found(program: &str, path: Option<&str>) -> Option<String> {
    if program.contains('/') {
        return Some(program.to_owned());
    }
    std::env::split_paths(path?)
        .map(|dir| dir.join(program))
        .find(|candidate| candidate.is_file())
        .map(|candidate| candidate.to_string_lossy().into_owned())
}

/// A directory only this user can read, made if it isn't there.
pub fn private_dir(dir: &Path) -> std::io::Result<()> {
    let mut builder = std::fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
    builder.create(dir)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700))?;
    }
    Ok(())
}

/// Writes `bytes` to `path` where only this user can read it, replacing it in one step.
fn write_private(path: &Path, bytes: &[u8], mode: u32) -> std::io::Result<()> {
    use std::io::Write;
    let partial = path.with_extension("partial");
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, mode);
    #[cfg(not(unix))]
    let _ = mode;
    let mut file = options.open(&partial)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    std::fs::rename(partial, path)
}

/// What a job's directory keeps, to pick the job up again after a restart.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
struct Kept {
    job: String,
    lease_token: String,
    /// Its Slurm job's name, `iki-<run>-<attempt>`, to find it by if the worker stopped
    /// between submitting it and noting its ID.
    name: String,
    slurm_id: Option<String>,
    heartbeat_every: i64,
}

const KEPT: &str = "slurm.json";
/// How far the job's log has reached the server (`logs::Marks`).
const LOG_MARKS: &str = "log.json";
/// The batch script's note of how the command exited, for a cluster without accounting.
const EXIT: &str = "exit";

/// Recovery state belongs to the login worker, outside the command's bind mount.
fn control_dir(dirs: &Dirs) -> &Path {
    &dirs.control
}

fn keep(dirs: &Dirs, kept: &Kept) -> Result<(), String> {
    let bytes = serde_json::to_vec(kept).map_err(|e| e.to_string())?;
    write_private(&control_dir(dirs).join(KEPT), &bytes, 0o600)
        .map_err(|e| format!("Couldn't note the job in its directory: {e}"))
}

/// The name note already exists. Only give the attempt back as failed if
/// Slurm accepted cancellation. Otherwise follow the ID we have in memory.
fn remember_submission(slurm: &Slurm, dirs: &Dirs, kept: &Kept, id: &str) -> Result<(), String> {
    let submitted = Kept {
        slurm_id: Some(id.to_owned()),
        ..kept.clone()
    };
    if let Err(error) = keep(dirs, &submitted) {
        match slurm.cancel(id) {
            Ok(()) => return Err(format!("{error} Asked Slurm to cancel job {id}.")),
            Err(cancel) => say::warn(
                "Couldn't save or cancel the Slurm job. Continuing to follow it.",
                &[("slurm_job", &id), ("detail", &error), ("cancel", &cancel)],
            ),
        }
    }
    Ok(())
}

/// Keeps how far the job's log has reached the server in its directory, before each
/// chunk is sent.
fn keep_log_marks(host: &Job, dirs: &Dirs) {
    let path = control_dir(dirs).join(LOG_MARKS);
    let job = host.id.clone();
    host.keep_log_marks(move |marks| {
        let written = serde_json::to_vec(marks)
            .map_err(std::io::Error::other)
            .and_then(|bytes| write_private(&path, &bytes, 0o600));
        if let Err(error) = written {
            say::warn(
                "Couldn't note how far a job's log has gone.",
                &[("job", &job), ("detail", &error)],
            );
        }
    });
}

/// The marks a job's directory keeps, if it has any.
fn log_marks(dirs: &Dirs) -> logs::Marks {
    std::fs::read(control_dir(dirs).join(LOG_MARKS))
        .ok()
        .and_then(|bytes| serde_json::from_slice(&bytes).ok())
        .unwrap_or_default()
}

// --- Asking after every job at once --------------------------------------------------------

/// What `squeue` last said of a job.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Seen {
    Queued(Queued),
    /// It's left the queue.
    Gone,
}

/// Asks `squeue` after every job the worker holds, in one call, every so often.
struct Poller {
    slurm: Slurm,
    every: Duration,
    tracked: Mutex<BTreeSet<String>>,
    seen: Mutex<BTreeMap<String, Seen>>,
}

impl Poller {
    fn start(slurm: Slurm, every: Duration, stopping: Arc<AtomicBool>) -> Arc<Self> {
        let poller = Arc::new(Self {
            slurm,
            every,
            tracked: Mutex::default(),
            seen: Mutex::default(),
        });
        let polling = Arc::clone(&poller);
        thread::spawn(move || {
            while !stopping.load(Ordering::SeqCst) {
                polling.poll();
                let until = Instant::now() + polling.every;
                while Instant::now() < until && !stopping.load(Ordering::SeqCst) {
                    thread::sleep(Duration::from_millis(100));
                }
            }
        });
        poller
    }

    fn poll(&self) {
        let ids: Vec<String> = self
            .tracked
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .iter()
            .cloned()
            .collect();
        if ids.is_empty() {
            return;
        }
        match self.slurm.queued(&ids) {
            Ok(mut found) => {
                let mut seen = self.seen.lock().unwrap_or_else(PoisonError::into_inner);
                for id in ids {
                    let now = found.remove(&id).map_or(Seen::Gone, Seen::Queued);
                    seen.insert(id, now);
                }
            }
            Err(error) => say::warn(
                "Couldn't ask squeue after the jobs; asking again soon.",
                &[("detail", &error)],
            ),
        }
    }

    fn track(&self, id: &str) {
        self.tracked
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .insert(id.to_owned());
    }

    fn forget(&self, id: &str) {
        self.tracked
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .remove(id);
        self.seen
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .remove(id);
    }

    fn seen(&self, id: &str) -> Option<Seen> {
        self.seen
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(id)
            .cloned()
    }
}

// --- Watching every job for cancels at once -----------------------------------------------

/// What a watch of several jobs answers (`paths::WATCH`, an async view the generated types
/// don't cover).
#[derive(Debug, Default, Deserialize)]
struct WatchedOut {
    #[serde(default)]
    cancel_requested: Vec<String>,
    #[serde(default)]
    stale: Vec<String>,
}

/// Holds one long-poll for every job the worker holds, which answers the moment any of
/// their runs is cancelled (ADR 0167): a cancel reaches the cluster at once, and still
/// does when heartbeats fail. A server without it leaves cancels to heartbeats.
struct Watcher {
    /// Each job it watches, and whether the server has already said what became of it.
    jobs: Mutex<BTreeMap<String, (Arc<Job>, bool)>>,
}

/// Seconds a watch waits for news.
const WATCH_WAIT: u32 = 25;

impl Watcher {
    fn start(api: Api, stopping: Arc<AtomicBool>) -> Arc<Self> {
        let watcher = Arc::new(Self {
            jobs: Mutex::default(),
        });
        let watching = Arc::clone(&watcher);
        thread::spawn(move || {
            let path = format!("{}?wait={WATCH_WAIT}", paths::WATCH);
            let mut failures = 0;
            while !stopping.load(Ordering::SeqCst) {
                let leases = watching.leases();
                if leases.is_empty() {
                    pause(Duration::from_secs(1), &stopping);
                    continue;
                }
                let body = serde_json::json!({ "jobs": leases });
                match api.post::<_, WatchedOut>(&path, &body) {
                    Ok(answer) => {
                        failures = 0;
                        watching.heard(&answer.unwrap_or_default());
                    }
                    Err(Error::Transient(_)) => {
                        failures += 1;
                        pause(api::backoff(failures), &stopping);
                    }
                    // A server without it, or one that won't say: heartbeats still carry
                    // cancels, and a newer server may say later.
                    Err(error) => {
                        say::warn(
                            "Couldn't watch the cluster's jobs for cancels; leaving them to \
                             heartbeats for now.",
                            &[("detail", &error)],
                        );
                        pause(Duration::from_secs(300), &stopping);
                    }
                }
            }
        });
        watcher
    }

    /// Each job to ask after, by its ID, with its lease token: those the server hasn't
    /// said anything of.
    fn leases(&self) -> BTreeMap<String, String> {
        self.jobs
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .iter()
            .filter(|(_, (_, told))| !told)
            .map(|(id, (job, _))| (id.clone(), job.lease_token.clone()))
            .collect()
    }

    /// Acts on what the server said: a cancelled run's job stops, and one the worker
    /// doesn't hold any more is let go, as their heartbeats would say.
    fn heard(&self, answer: &WatchedOut) {
        let mut jobs = self.jobs.lock().unwrap_or_else(PoisonError::into_inner);
        for (ids, cancelled) in [(&answer.cancel_requested, true), (&answer.stale, false)] {
            for id in ids {
                let Some((job, told)) = jobs.get_mut(id) else {
                    continue;
                };
                *told = true;
                if cancelled {
                    job.cancel();
                } else {
                    job.lost(&Error::Stale(
                        "The server says this worker doesn't hold the job any more.".into(),
                    ));
                }
            }
        }
    }

    /// Watches `job` until what's returned is dropped.
    fn watch(self: &Arc<Self>, job: &Arc<Job>) -> Watching {
        self.jobs
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .insert(job.id.clone(), (Arc::clone(job), false));
        Watching {
            watcher: Arc::clone(self),
            id: job.id.clone(),
        }
    }
}

/// A job the watcher watches, until this is dropped.
struct Watching {
    watcher: Arc<Watcher>,
    id: String,
}

impl Drop for Watching {
    fn drop(&mut self) {
        self.watcher
            .jobs
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .remove(&self.id);
    }
}

// --- Renewing every job's lease at once ---------------------------------------------------

/// What the server said of one job in a heartbeat of several.
#[derive(Debug, Clone)]
enum Beaten {
    /// Its lease is renewed.
    Held(HeartbeatOut),
    /// The worker doesn't hold it any more.
    Stale,
    /// The server no longer takes the worker's token.
    Unauthorized(String),
    /// The server refused to say, with why.
    Refused(String),
}

/// A job the beater renews the lease of.
struct Beating {
    lease_token: String,
    /// The job, once it's held; a job being picked up again has only its lease so far.
    job: Option<Arc<Job>>,
    every: Duration,
    /// Those waiting for what the server says of it next.
    waiting: Vec<mpsc::Sender<Beaten>>,
}

/// Renews the lease of every job the worker holds in one heartbeat
/// (`paths::HEARTBEAT`), as one watch covers them all for cancels (ADR 0440): a worker
/// holding 1,000 jobs sends three heartbeats a minute, not 3,000. Each job hears what the
/// server said of it, as its own heartbeat would tell it: its run was cancelled, or its
/// lease is gone.
struct Beater {
    jobs: Mutex<BTreeMap<String, Beating>>,
    /// Someone is waiting for the server's word on a job.
    asked: Condvar,
}

/// Those waiting to hear what the server says of each job next.
type Waiting = BTreeMap<String, Vec<mpsc::Sender<Beaten>>>;

/// A heartbeat about to go.
struct Round {
    body: HeartbeatsIn,
    waiting: Waiting,
    /// How often every job's lease is renewed.
    every: Duration,
    /// Whether it's of every job, rather than only of those someone is waiting to hear of.
    every_job: bool,
}

/// The soonest a heartbeat follows the one before, for a job being picked up again.
const SOONEST: Duration = Duration::from_secs(1);

impl Beater {
    fn start(api: Api, stopping: Arc<AtomicBool>) -> Arc<Self> {
        let beater = Arc::new(Self {
            jobs: Mutex::default(),
            asked: Condvar::new(),
        });
        let beating = Arc::clone(&beater);
        thread::spawn(move || beating.run(&api, &stopping));
        beater
    }

    fn run(&self, api: &Api, stopping: &AtomicBool) {
        let mut next = Instant::now();
        let mut last = Instant::now()
            .checked_sub(SOONEST)
            .unwrap_or_else(Instant::now);
        let mut failures = 0;
        while !stopping.load(Ordering::SeqCst) {
            let Some(round) = self.due(next, last, failures, stopping) else {
                continue;
            };
            last = Instant::now();
            let ids: Vec<String> = round.body.jobs.keys().cloned().collect();
            // Only a heartbeat of every job puts off the next; one of a few, sooner, doesn't.
            let after = |wait: Duration| if round.every_job { last + wait } else { next };
            match api.post::<_, HeartbeatsOut>(paths::HEARTBEAT, &round.body) {
                Ok(Some(answer)) => {
                    failures = 0;
                    self.heard(&ids, &answer, round.waiting);
                    next = after(round.every);
                }
                Ok(None) => {
                    failures += 1;
                    self.again(round.waiting);
                    next = after(api::backoff(failures).min(round.every));
                }
                Err(Error::Transient(detail)) => {
                    failures += 1;
                    let wait = api::backoff(failures).min(round.every);
                    say::warn(
                        "The cluster's heartbeat failed; trying again.",
                        &[
                            ("jobs", &ids.len()),
                            ("detail", &detail),
                            ("in_seconds", &wait.as_secs()),
                        ],
                    );
                    self.again(round.waiting);
                    next = after(wait);
                }
                Err(Error::Unauthorized(detail)) => {
                    self.told(&ids, &Beaten::Unauthorized(detail), round.waiting);
                    next = after(round.every);
                }
                Err(Error::Refused { detail, .. } | Error::Stale(detail)) => {
                    say::warn(
                        "The server refused the cluster's heartbeat.",
                        &[("jobs", &ids.len()), ("detail", &detail)],
                    );
                    self.told(&ids, &Beaten::Refused(detail), round.waiting);
                    next = after(round.every);
                }
            }
        }
    }

    /// Waits until a heartbeat is due, and says what it holds: every job's at `next`,
    /// or sooner, only those of jobs someone is waiting to hear of. None if the worker is
    /// stopping, or a while passes first.
    fn due(
        &self,
        next: Instant,
        last: Instant,
        failures: u32,
        stopping: &AtomicBool,
    ) -> Option<Round> {
        let mut jobs = self.jobs.lock().unwrap_or_else(PoisonError::into_inner);
        let now = Instant::now();
        let all = now >= next;
        let asked =
            failures == 0 && now >= last + SOONEST && jobs.values().any(|b| !b.waiting.is_empty());
        let renewable = jobs.values().any(renewing);
        if stopping.load(Ordering::SeqCst) || !renewable || !(all || asked) {
            let wait = if renewable {
                next.saturating_duration_since(now)
                    .clamp(Duration::from_millis(10), SOONEST)
            } else {
                SOONEST
            };
            drop(self.asked.wait_timeout(jobs, wait));
            return None;
        }
        let every = jobs
            .values()
            .map(|b| b.every)
            .min()
            .unwrap_or(Duration::from_secs(20));
        let mut body = BTreeMap::new();
        let mut waiting = BTreeMap::new();
        for (id, beating) in jobs.iter_mut() {
            if !renewing(beating) || (!all && beating.waiting.is_empty()) {
                continue;
            }
            let beat = beating.job.as_ref().map_or_else(
                || HeartbeatIn {
                    lease_token: beating.lease_token.clone(),
                    state: None,
                    execution: None,
                },
                |job| job.beat(),
            );
            body.insert(id.clone(), beat);
            waiting.insert(id.clone(), std::mem::take(&mut beating.waiting));
        }
        Some(Round {
            body: HeartbeatsIn { jobs: body },
            waiting,
            every,
            every_job: all,
        })
    }

    /// Acts on what the server said of each job, as its own heartbeat's answer would be
    /// acted on, and tells those waiting.
    fn heard(&self, ids: &[String], answer: &HeartbeatsOut, mut waiting: Waiting) {
        let jobs = self.jobs.lock().unwrap_or_else(PoisonError::into_inner);
        for id in ids {
            let said = if let Some(beat) = answer.jobs.get(id) {
                Beaten::Held(beat.clone())
            } else if answer.stale.contains(id) {
                Beaten::Stale
            } else {
                let why = answer
                    .refused
                    .get(id)
                    .cloned()
                    .unwrap_or_else(|| "The server said nothing of the job.".to_owned());
                say::warn(
                    "The server refused a job's heartbeat.",
                    &[("job", id), ("detail", &why)],
                );
                Beaten::Refused(why)
            };
            if let Some(job) = jobs.get(id).and_then(|b| b.job.as_ref()) {
                tell(job, &said);
            }
            for sender in waiting.remove(id).unwrap_or_default() {
                let _ = sender.send(said.clone());
            }
        }
    }

    /// Tells every job in `ids`, and those waiting, the same.
    fn told(&self, ids: &[String], said: &Beaten, waiting: Waiting) {
        let jobs = self.jobs.lock().unwrap_or_else(PoisonError::into_inner);
        for id in ids {
            if let Some(job) = jobs.get(id).and_then(|b| b.job.as_ref()) {
                tell(job, said);
            }
        }
        for sender in waiting.into_values().flatten() {
            let _ = sender.send(said.clone());
        }
    }

    /// Those waiting go on waiting, for the next heartbeat.
    fn again(&self, waiting: Waiting) {
        let mut jobs = self.jobs.lock().unwrap_or_else(PoisonError::into_inner);
        for (id, senders) in waiting {
            if let Some(beating) = jobs.get_mut(&id) {
                beating.waiting.extend(senders);
            }
        }
    }

    /// Renews `job`'s lease every `every` seconds, until what's returned is dropped.
    fn beat(self: &Arc<Self>, job: &Arc<Job>, every: i64) -> Renewing {
        self.jobs
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .insert(
                job.id.clone(),
                Beating {
                    lease_token: job.lease_token.clone(),
                    job: Some(Arc::clone(job)),
                    every: job::every_seconds(every),
                    waiting: Vec::new(),
                },
            );
        Renewing {
            beater: Arc::clone(self),
            id: job.id.clone(),
        }
    }

    /// Renews a job's lease when the worker picks the job up again, asking until the
    /// server says: a server that can't be reached now, or is busy, says nothing of the
    /// lease, and the job runs on meanwhile. The jobs picked up together are asked after
    /// in one heartbeat.
    fn reclaim(self: &Arc<Self>, kept: &Kept, interrupted: &AtomicBool) -> Reclaimed {
        let (sender, answers) = mpsc::channel();
        {
            let mut jobs = self.jobs.lock().unwrap_or_else(PoisonError::into_inner);
            jobs.entry(kept.job.clone())
                .or_insert_with(|| Beating {
                    lease_token: kept.lease_token.clone(),
                    job: None,
                    every: job::every_seconds(kept.heartbeat_every),
                    waiting: Vec::new(),
                })
                .waiting
                .push(sender);
        }
        self.asked.notify_all();
        let _asking = Asking {
            beater: Arc::clone(self),
            id: kept.job.clone(),
        };
        loop {
            match answers.recv_timeout(Duration::from_millis(100)) {
                Ok(Beaten::Held(beat)) => return Reclaimed::Held(beat),
                Ok(Beaten::Stale) => {
                    return Reclaimed::Gone(Error::Stale(
                        "The server says this worker doesn't hold the job any more.".into(),
                    ));
                }
                Ok(Beaten::Unauthorized(detail)) => {
                    return Reclaimed::Gone(Error::Unauthorized(detail));
                }
                Ok(Beaten::Refused(detail)) => {
                    say::warn(
                        "The server refused a job's heartbeat; following it anyway.",
                        &[("job", &kept.job), ("detail", &detail)],
                    );
                    return Reclaimed::Unsure;
                }
                Err(_) if interrupted.load(Ordering::SeqCst) => return Reclaimed::Stopping,
                Err(_) => {}
            }
        }
    }
}

/// Whether a heartbeat asks after it: a job its worker still holds, or one being picked
/// up again.
fn renewing(beating: &Beating) -> bool {
    beating
        .job
        .as_ref()
        .is_none_or(|job| !job.is_finished() && !job.is_lost())
}

/// Acts on what the server said of a job it holds.
fn tell(job: &Job, said: &Beaten) {
    match said {
        Beaten::Held(beat) if beat.cancel_requested => job.cancel(),
        Beaten::Stale => job.lost(&Error::Stale(
            "The server says this worker doesn't hold the job any more.".into(),
        )),
        Beaten::Unauthorized(detail) => job.lost(&Error::Unauthorized(detail.clone())),
        Beaten::Held(_) | Beaten::Refused(_) => {}
    }
}

/// A job whose lease the beater renews, until this is dropped.
struct Renewing {
    beater: Arc<Beater>,
    id: String,
}

impl Drop for Renewing {
    fn drop(&mut self) {
        self.beater
            .jobs
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .remove(&self.id);
    }
}

/// A job being picked up again, until the server has said whether its lease is the
/// worker's.
struct Asking {
    beater: Arc<Beater>,
    id: String,
}

impl Drop for Asking {
    fn drop(&mut self) {
        let mut jobs = self
            .beater
            .jobs
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        if jobs.get(&self.id).is_some_and(|b| b.job.is_none()) {
            jobs.remove(&self.id);
        }
    }
}

// --- Serving the cluster's jobs ------------------------------------------------------------

/// What every job's thread shares.
struct Cluster {
    api: Api,
    config: Config,
    settings: Settings,
    have: Mutex<plugins::Have>,
    poller: Arc<Poller>,
    watcher: Arc<Watcher>,
    beater: Arc<Beater>,
    interrupted: Arc<AtomicBool>,
    unauthorized: AtomicBool,
    held: AtomicUsize,
    /// This worker's binary, where compute nodes run it from.
    step_binary: PathBuf,
}

/// Seconds a lease request waits for work.
const LEASE_WAIT: u32 = 20;

/// Leases the cluster's jobs and submits them, holding up to `IKI_SLURM_MAX_JOBS` at once,
/// until SIGTERM or SIGINT. Its jobs run on: it picks them up again when it starts.
pub fn serve(
    api: &Api,
    config: &Config,
    settings: &Settings,
    have: plugins::Have,
    interrupted: &Arc<AtomicBool>,
    mut idle: impl FnMut(&mut plugins::Have) -> Option<Result<(), String>>,
) -> Result<(), String> {
    for dir in [&settings.work_dir, &settings.work_dir.join("jobs")] {
        private_dir(dir).map_err(|e| format!("Couldn't make {}: {e}", dir.display()))?;
    }
    let step_binary = install_step_binary(&settings.work_dir)?;
    let cluster = Arc::new(Cluster {
        api: api.clone(),
        config: config.clone(),
        settings: settings.clone(),
        have: Mutex::new(have),
        poller: Poller::start(
            settings.slurm.clone(),
            settings.poll_every,
            Arc::clone(interrupted),
        ),
        watcher: Watcher::start(api.clone(), Arc::clone(interrupted)),
        beater: Beater::start(api.clone(), Arc::clone(interrupted)),
        interrupted: Arc::clone(interrupted),
        unauthorized: AtomicBool::new(false),
        held: AtomicUsize::new(0),
        step_binary,
    });
    let mut threads = adopt(&cluster);
    let lease = format!("{}?wait={LEASE_WAIT}", paths::LEASE);
    let mut failures = 0;
    let mut outcome = Ok(());
    say::info(
        "Waiting for the cluster's jobs.",
        &[("server", &config.url), ("max_jobs", &settings.max_jobs)],
    );
    while !interrupted.load(Ordering::SeqCst) && !cluster.unauthorized.load(Ordering::SeqCst) {
        threads.retain(|t| !t.is_finished());
        if cluster.held.load(Ordering::SeqCst) >= settings.max_jobs {
            pause(Duration::from_secs(2), interrupted);
            continue;
        }
        match api.post::<_, serde_json::Value>(&lease, &serde_json::json!({})) {
            Ok(Some(raw)) => {
                failures = 0;
                cluster.held.fetch_add(1, Ordering::SeqCst);
                let cluster = Arc::clone(&cluster);
                threads.push(thread::spawn(move || {
                    let ended = submit(&cluster, &raw);
                    cluster.ended(ended);
                }));
            }
            Ok(None) => {
                failures = 0;
                if cluster.held.load(Ordering::SeqCst) == 0 {
                    let mut have = cluster.have.lock().unwrap_or_else(PoisonError::into_inner);
                    if let Some(stop) = idle(&mut have) {
                        outcome = stop;
                        break;
                    }
                }
            }
            Err(Error::Unauthorized(_)) => {
                cluster.unauthorized.store(true, Ordering::SeqCst);
            }
            Err(Error::Refused { code, detail, .. }) if code == "worker_outdated" => {
                outcome = Err(detail);
                break;
            }
            Err(error) => {
                failures += 1;
                let wait = api::backoff(failures);
                say::warn(
                    "Couldn't lease; trying again.",
                    &[("detail", &error), ("in_seconds", &wait.as_secs())],
                );
                pause(wait, interrupted);
            }
        }
    }
    if cluster.unauthorized.load(Ordering::SeqCst) {
        // Its jobs' threads see their leases go, and stop.
        interrupted.store(true, Ordering::SeqCst);
        outcome = Err(
            "The server no longer accepts this worker's token: a Compute admin \
                       revoked it. Its Slurm jobs were cancelled."
                .to_owned(),
        );
    } else if interrupted.load(Ordering::SeqCst) {
        say::info(
            "Stopping; the cluster's jobs run on, and are picked up again when the worker \
             starts.",
            &[("jobs", &cluster.held.load(Ordering::SeqCst))],
        );
    }
    for thread in threads {
        let _ = thread.join();
    }
    outcome
}

impl Cluster {
    fn ended(&self, ended: Ended) {
        if ended == Ended::Unauthorized {
            self.unauthorized.store(true, Ordering::SeqCst);
        }
        self.held.fetch_sub(1, Ordering::SeqCst);
    }

    fn dirs(&self, job: &str) -> Dirs {
        let private = self.settings.work_dir.join("jobs").join(job);
        Dirs::with_control(private.join("command"), private)
    }

    /// Removes the job's directory, unless it's kept to debug.
    fn clean(&self, dirs: &Dirs) {
        if self.config.keep_job_dirs {
            return;
        }
        if let Err(error) = std::fs::remove_dir_all(control_dir(dirs))
            && error.kind() != std::io::ErrorKind::NotFound
        {
            say::warn(
                "Couldn't remove a job's directory.",
                &[("path", &dirs.root.display()), ("detail", &error)],
            );
        }
    }
}

fn pause(wait: Duration, interrupted: &AtomicBool) {
    let end = Instant::now() + wait;
    while Instant::now() < end && !interrupted.load(Ordering::SeqCst) {
        thread::sleep(Duration::from_millis(100));
    }
}

/// Copies this binary into the shared work directory, where compute nodes run it from:
/// the login node's own copy may be on a disk of its own.
fn install_step_binary(work_dir: &Path) -> Result<PathBuf, String> {
    let bin = work_dir.join("bin");
    private_dir(&bin).map_err(|e| format!("Couldn't make {}: {e}", bin.display()))?;
    let target = bin.join(format!("iki-worker-{}", env!("CARGO_PKG_VERSION")));
    let exe =
        std::env::current_exe().map_err(|e| format!("Couldn't tell where iki-worker is: {e}"))?;
    let bytes = std::fs::read(&exe).map_err(|e| format!("Couldn't read {}: {e}", exe.display()))?;
    if std::fs::read(&target).ok().as_deref() != Some(bytes.as_slice()) {
        write_private(&target, &bytes, 0o700)
            .map_err(|e| format!("Couldn't copy iki-worker to {}: {e}", target.display()))?;
    }
    Ok(target)
}

// --- One job -------------------------------------------------------------------------------

/// Submits a job the worker just leased, and sees it through.
fn submit(cluster: &Arc<Cluster>, raw: &serde_json::Value) -> Ended {
    let input: RunInput = match serde_json::from_value(raw.clone()) {
        Ok(input) => input,
        Err(error) => return job::unreadable(&cluster.api, raw, &error.to_string()),
    };
    let held = Held::start(
        &cluster.api,
        &input.job.id,
        &input.job.lease_token,
        HeartbeatInState::Staging,
        input.job.heartbeat_every,
        Renewal::Shared,
    );
    let _renewing = cluster.beater.beat(&held.job, input.job.heartbeat_every);
    let _watching = cluster.watcher.watch(&held.job);
    let dirs = cluster.dirs(&input.job.id);
    keep_log_marks(&held.job, &dirs);
    say::info(
        "Leased a job for the cluster.",
        &[
            ("job", &input.job.id),
            ("run", &input.run.hrid),
            ("action", &input.run.action),
            ("attempt", &input.run.attempt),
        ],
    );
    let Some(placed) = input.job.slurm.clone() else {
        return held.end(Some(Report::Fail(
            FailInReason::Failed,
            "This worker submits jobs to a Slurm cluster, and the server sent one with \
             nowhere to go on it."
                .into(),
        )));
    };
    let plugin_dir = dirs.root.join("plugin");
    let plan = Plan {
        input: &input,
        plugin_dir: &plugin_dir,
        built: None,
        timeout: Duration::from_secs(u64::try_from(input.job.timeout.max(1)).unwrap_or(3600)),
    };
    let host = Arc::clone(&held.job);
    // Keep the login worker's recovery input outside the job's mount. A restart
    // must not trust a command's writable input.json.
    let mut recovery = input.clone();
    recovery.job.secrets = None;
    let saved = private_dir(control_dir(&dirs)).and_then(|()| {
        let bytes = serde_json::to_vec(&recovery)?;
        write_private(&control_dir(&dirs).join("input.json"), &bytes, 0o600)
    });
    if let Err(error) = saved {
        let ended = held.end(Some(Report::Fail(
            FailInReason::Failed,
            format!("Couldn't save the worker's recovery input: {error}"),
        )));
        cluster.clean(&dirs);
        return ended;
    }
    if let Err(report) = job::prepare(&host, &plan, &dirs, raw) {
        let ended = held.end(report);
        cluster.clean(&dirs);
        return ended;
    }
    let name = format!("iki-{}-{}", input.run.hrid, input.run.attempt);
    let kept = Kept {
        job: input.job.id.clone(),
        lease_token: input.job.lease_token.clone(),
        name,
        slurm_id: None,
        heartbeat_every: input.job.heartbeat_every,
    };
    let report = job::conclude(&host, &plan, &dirs, |host, said, mask| {
        let id = start(cluster, host, &plan, &placed, &dirs, &kept)?;
        let kept = Kept {
            slurm_id: Some(id),
            ..kept.clone()
        };
        let from = Following { read: 0, was: None };
        Ok(watch(
            cluster, host, &plan, &placed, &dirs, &kept, from, said, mask,
        ))
    });
    see_through(cluster, held, &dirs, report)
}

/// Reports how the job ended, or lets it run on while the worker restarts.
fn see_through(cluster: &Cluster, held: Held, dirs: &Dirs, report: Option<Report>) -> Ended {
    if cluster.interrupted.load(Ordering::SeqCst)
        && !cluster.unauthorized.load(Ordering::SeqCst)
        && report.is_none()
        && !held.job.is_lost()
    {
        say::info(
            "Left a job running on the cluster.",
            &[("job", &held.job.id)],
        );
        return held.detach();
    }
    let ended = held.end(report);
    cluster.clean(dirs);
    ended
}

/// Pulls the image, writes the step and submits it. Returns its Slurm job's ID.
fn start(
    cluster: &Cluster,
    host: &Arc<Job>,
    plan: &Plan,
    placed: &RunInputJobSlurm,
    dirs: &Dirs,
    kept: &Kept,
) -> Result<String, Report> {
    let failed = |message: String| Report::Fail(FailInReason::Failed, message);
    let input = plan.input;
    copy_code(cluster, plan)?;
    let pulled = image::ensure(
        &cluster.settings.tools,
        &cluster.settings.image_cache,
        &placed.image,
        placed.image_policy.as_ref(),
    )
    .map_err(failed)?;
    let (program, args) = job::command_line(plan).map_err(failed)?;
    let (env, secrets) = step_environment(dirs, input);
    let mask = job::command_secrets(&input.job);
    let step = step::Step {
        apptainer: cluster.settings.tools.apptainer.clone(),
        image: pulled.sif,
        dir: dirs.root.clone(),
        workdir: plan.plugin_dir.to_path_buf(),
        gpus: placed.gpus.unwrap_or_default() > 0,
        program: program.to_string_lossy().into_owned(),
        args,
        env,
    };
    let write = |name: &str, bytes: serde_json::Result<Vec<u8>>| {
        bytes
            .map_err(std::io::Error::other)
            .and_then(|bytes| write_private(&control_dir(dirs).join(name), &bytes, 0o600))
            .map_err(|e| failed(format!("Couldn't write the job's {name}: {e}")))
    };
    write(step::STEP, serde_json::to_vec(&step))?;
    write(
        step::SECRETS,
        serde_json::to_vec(&step::Secrets { env: secrets, mask }),
    )?;
    let script = control_dir(dirs).join("job.sh");
    let quote = |p: &Path| format!("'{}'", p.to_string_lossy().replace('\'', r"'\''"));
    let body = format!(
        "#!/bin/sh\n# Iki job {job}: runs its command on this node (ADR 0133).\n\
         {bin} slurm-step {dir}\nstatus=$?\necho \"$status\" > {exit}\nexit \"$status\"\n",
        job = kept.job,
        bin = quote(&cluster.step_binary),
        dir = quote(control_dir(dirs)),
        exit = quote(&control_dir(dirs).join(EXIT)),
    );
    write_private(&script, body.as_bytes(), 0o700)
        .map_err(|e| failed(format!("Couldn't write the job's batch script: {e}")))?;
    keep(dirs, kept).map_err(failed)?;
    if host.is_lost() {
        return Err(failed(
            "Its lease went elsewhere before it was submitted.".into(),
        ));
    }
    let comment = format!("iki:{}", kept.job);
    let args = commands::sbatch_args(placed, &kept.name, &comment, control_dir(dirs));
    let id = cluster.settings.slurm.submit(&args, &script).map_err(|e| {
        failed(format!(
            "The cluster refused the job: {e} A Compute admin can check the `{}` \
             template's partition and account.",
            placed.template
        ))
    })?;
    remember_submission(&cluster.settings.slurm, dirs, kept, &id).map_err(failed)?;
    say::info(
        "Submitted a job to the cluster.",
        &[
            ("job", &kept.job),
            ("slurm_job", &id),
            ("partition", &placed.partition),
        ],
    );
    host.line(&format!(
        "iki-worker: Submitted Slurm job {id} to the {} partition, charged to {}.\n",
        placed.partition, placed.account
    ));
    host.state(HeartbeatInState::Pending);
    report(
        host,
        &SlurmIn {
            slurm_id: Some(id.clone()),
            state: Some(SlurmInState::PENDING),
            submitted_at: Some(now()),
            image_signer: Some(pulled.signer),
            ..report_for(&host.lease_token)
        },
    );
    Ok(id)
}

/// Copies its plugin's code, as the worker has it now, into the job's own directory: the
/// compute node runs it from there, and the worker fetching newer code doesn't change it.
fn copy_code(cluster: &Cluster, plan: &Plan) -> Result<(), Report> {
    let failed = |message: String| Report::Fail(FailInReason::Failed, message);
    let input = plan.input;
    let code = {
        let have = cluster.have.lock().unwrap_or_else(PoisonError::into_inner);
        let name = &input.run.plugin.name;
        match have.code.iter().find(|p| &p.name == name) {
            None => {
                return Err(failed(format!(
                    "This worker has no code for the plugin {name}."
                )));
            }
            Some(p) if p.sha.as_deref() != input.run.plugin.sha.as_deref() => {
                return Err(failed(format!(
                    "This worker has other code for {name} than the run was launched with."
                )));
            }
            Some(_) => have.dir(name).map_or_else(
                || {
                    cluster
                        .config
                        .plugins_dir
                        .as_deref()
                        .unwrap_or(&cluster.config.cache_dir)
                        .join(plugins::label(name))
                },
                Path::to_path_buf,
            ),
        }
    };
    copy_tree(&code, plan.plugin_dir)
        .map_err(|e| failed(format!("Couldn't copy the plugin's code for the job: {e}")))
}

/// Environment variables, by name.
type Variables = Vec<(String, String)>;

/// The command's environment, but for its secrets and proxy credentials, which go apart.
fn step_environment(dirs: &Dirs, input: &RunInput) -> (Variables, Variables) {
    let secret_names: BTreeSet<String> = input
        .job
        .secrets
        .iter()
        .flat_map(|s| s.keys().cloned())
        .collect();
    // The image has its own programs and certificates; the job its own secrets.
    let host_only = ["PATH", "MAMBA_ROOT_PREFIX", "SSL_CERT_FILE", "SSL_CERT_DIR"];
    let proxied = ["HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"];
    let env = job::environment(dirs, input, None)
        .into_iter()
        .filter(|(name, _)| {
            !host_only.contains(&name.as_str())
                && !proxied.contains(&name.as_str())
                && !secret_names.contains(name)
        })
        .collect();
    let mut secrets: Vec<(String, String)> = input
        .job
        .secrets
        .iter()
        .flat_map(|s| s.iter().map(|(n, v)| (n.clone(), v.clone())))
        .collect();
    if let Some(proxy) = &input.job.proxy {
        secrets.extend(job::proxy_environment(proxy));
    }
    (env, secrets)
}

/// Copies a plugin's code: its directories and regular files, nothing else.
fn copy_tree(from: &Path, to: &Path) -> std::io::Result<()> {
    if to.exists() {
        std::fs::remove_dir_all(to)?;
    }
    private_dir(to)?;
    for entry in std::fs::read_dir(from)? {
        let entry = entry?;
        let kind = entry.file_type()?;
        let target = to.join(entry.file_name());
        if kind.is_dir() {
            copy_tree(&entry.path(), &target)?;
        } else if kind.is_file() {
            std::fs::copy(entry.path(), &target)?;
        }
    }
    Ok(())
}

fn now() -> String {
    let seconds = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| i64::try_from(d.as_secs()).unwrap_or(0));
    commands::rfc3339(seconds)
}

fn report_for(lease_token: &str) -> SlurmIn {
    SlurmIn {
        lease_token: lease_token.to_owned(),
        ended_at: None,
        exit_code: None,
        image_signer: None,
        nodes: None,
        reason: None,
        slurm_id: None,
        started_at: None,
        state: None,
        submitted_at: None,
        usage: None,
    }
}

/// Slurm can send states the worker's protocol doesn't know yet.
fn report_state(state: &str) -> Option<SlurmInState> {
    serde_json::from_value(state.into())
        .ok()
        .filter(|state| *state != SlurmInState::Unknown)
}

/// Says what Slurm reports of the job (`POST /jobs/{id}/slurm`). One the server doesn't
/// take is noted, not fatal: the job goes on.
fn report(host: &Job, body: &SlurmIn) {
    let path = fill(paths::JOBS_SLURM, &[&host.id]);
    let deadline = Instant::now() + Duration::from_secs(60);
    let send = || host.api().post::<_, serde_json::Value>(&path, body);
    // Preserve final accounting across a pause. Polls can supply fresh intermediate states.
    let result = if body.usage.is_some() {
        api::reporting(deadline, || host.is_lost(), send)
    } else {
        api::retrying(deadline, send)
    };
    match result {
        Ok(_) => {}
        Err(error @ (Error::Stale(_) | Error::Unauthorized(_))) => host.lost(&error),
        Err(error) => say::warn(
            "Couldn't say what Slurm reports of a job.",
            &[("job", &host.id), ("detail", &error)],
        ),
    }
}

/// Reads a file another process is writing, from `from`, as it grows, until `done`.
struct Tail {
    path: PathBuf,
    from: u64,
    file: Option<std::fs::File>,
    done: Arc<AtomicBool>,
}

impl Read for Tail {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        use std::io::Seek;
        loop {
            if self.file.is_none() {
                self.file = std::fs::File::open(&self.path).ok();
                if let Some(file) = &mut self.file {
                    file.seek(std::io::SeekFrom::Start(self.from))?;
                }
            }
            let finished = self.done.load(Ordering::SeqCst);
            if let Some(file) = &mut self.file {
                let read = file.read(buf)?;
                if read > 0 || finished {
                    return Ok(read);
                }
            } else if finished {
                return Ok(0);
            }
            thread::sleep(Duration::from_millis(250));
        }
    }
}

/// Where following a job starts: how much of its log file the server has, and what it
/// was doing when the worker last saw it.
#[derive(Clone, Copy)]
struct Following {
    read: u64,
    was: Option<Phase>,
}

/// Follows the Slurm job until it ends: renews nothing itself (the cluster's heartbeat does),
/// but says what Slurm reports, streams its log, and cancels it when the run is
/// cancelled or its lease goes elsewhere. The worker stopping leaves it running.
#[allow(clippy::too_many_arguments)]
fn watch(
    cluster: &Cluster,
    host: &Arc<Job>,
    plan: &Plan,
    placed: &RunInputJobSlurm,
    dirs: &Dirs,
    kept: &Kept,
    from: Following,
    said: &Arc<Mutex<Option<String>>>,
    mask: &logs::Mask,
) -> Ran {
    let id = kept.slurm_id.clone().unwrap_or_default();
    let done = Arc::new(AtomicBool::new(false));
    let reading = {
        let tail = Tail {
            path: control_dir(dirs).join("log"),
            from: from.read,
            file: None,
            done: Arc::clone(&done),
        };
        let (host, said, mask) = (Arc::clone(host), Arc::clone(said), mask.clone());
        thread::spawn(move || job::read_lines(host.as_ref(), tail, from.read, &said, &mask))
    };
    cluster.poller.track(&id);
    let mut last: Option<Queued> = None;
    let mut was = from.was;
    let mut cancelled = false;
    let watched = loop {
        if cluster.interrupted.load(Ordering::SeqCst)
            && !cluster.unauthorized.load(Ordering::SeqCst)
        {
            break Watched::Detached;
        }
        if host.is_lost() || cluster.unauthorized.load(Ordering::SeqCst) {
            let _ = cluster.settings.slurm.cancel(&id);
            break Watched::Lost;
        }
        if !cancelled && host.stop_for() == Some(Stop::Cancelled) {
            say::info(
                "Cancelling a job on the cluster.",
                &[("job", &kept.job), ("slurm_job", &id)],
            );
            match cluster.settings.slurm.cancel(&id) {
                Ok(()) => cancelled = true,
                Err(error) => say::warn("Couldn't cancel a Slurm job.", &[("detail", &error)]),
            }
        }
        match cluster.poller.seen(&id) {
            Some(Seen::Queued(queued)) => {
                if last.as_ref() != Some(&queued) {
                    seen(host, &queued, was);
                    was = Some(commands::phase(&queued.state));
                    last = Some(queued);
                }
            }
            Some(Seen::Gone) => break Watched::Left,
            None => {}
        }
        thread::sleep(Duration::from_millis(500));
    };
    cluster.poller.forget(&id);
    let ran = match watched {
        Watched::Detached => Ran {
            status: None,
            stopped: Some(Stop::Detached),
            report: None,
        },
        Watched::Lost => Ran {
            status: None,
            stopped: Some(Stop::Lost),
            report: None,
        },
        Watched::Left => ended_as(cluster, host, plan, placed, dirs, &id, cancelled),
    };
    done.store(true, Ordering::SeqCst);
    let _ = reading.join();
    ran
}

/// Why the worker stopped following a Slurm job.
enum Watched {
    /// It left the queue: it ended.
    Left,
    /// Its lease went elsewhere, and it was cancelled.
    Lost,
    /// The worker is stopping, and leaves it running.
    Detached,
}

/// Says what changed of the job as `squeue` lists it, since it was last seen doing `was`.
fn seen(host: &Job, queued: &Queued, was: Option<Phase>) {
    let phase = commands::phase(&queued.state);
    if phase == Phase::Running && was != Some(Phase::Running) {
        host.state(HeartbeatInState::Running);
        host.line(&format!(
            "iki-worker: Slurm job {} started on {}.\n",
            queued.id,
            if queued.nodes.is_empty() {
                "its node"
            } else {
                &queued.nodes
            }
        ));
    }
    report(
        host,
        &SlurmIn {
            state: report_state(&queued.state),
            reason: Some(queued.reason.clone()),
            nodes: (!queued.nodes.is_empty()).then(|| queued.nodes.clone()),
            started_at: queued
                .started
                .filter(|_| phase == Phase::Running)
                .map(commands::rfc3339),
            ..report_for(&host.lease_token)
        },
    );
}

/// How the job ended, from `sacct` (or, on a cluster without accounting, the exit status
/// its batch script noted), said to the server with what it used.
fn ended_as(
    cluster: &Cluster,
    host: &Job,
    plan: &Plan,
    placed: &RunInputJobSlurm,
    dirs: &Dirs,
    id: &str,
    cancelled: bool,
) -> Ran {
    // sacct may take a moment to account for a job that just left the queue.
    let mut accounted = None;
    for wait in [0, 2, 5, 10, 20] {
        thread::sleep(Duration::from_secs(wait));
        match cluster.settings.slurm.accounted(id) {
            Ok(Some(found)) if commands::phase(&found.state) == Phase::Ended => {
                accounted = Some(found);
                break;
            }
            Ok(_) => {}
            Err(error) => say::warn("Couldn't ask sacct about a job.", &[("detail", &error)]),
        }
    }
    let noted = std::fs::read_to_string(control_dir(dirs).join(EXIT))
        .ok()
        .and_then(|t| t.trim().parse::<i32>().ok());
    let Some(found) = accounted else {
        return match noted {
            Some(code) => Ran {
                status: Some(status(code)),
                stopped: None,
                report: None,
            },
            None => interrupted(format!(
                "Slurm job {id} left the queue without a word of how it ended: the cluster \
                 may have lost it."
            )),
        };
    };
    report(host, &accounting(&host.lease_token, &found));
    let code = found.exit().or(noted).unwrap_or(1);
    let timeout = plan.timeout.as_secs();
    match found.state.as_str() {
        "COMPLETED" | "FAILED" => Ran {
            status: Some(status(code)),
            stopped: None,
            report: None,
        },
        "OUT_OF_MEMORY" => Ran {
            status: Some(status(code)),
            stopped: None,
            report: Some(Report::Fail(
                FailInReason::Failed,
                format!(
                    "Slurm stopped it: it used more than the {} of memory it asked for. Its \
                     environment can ask for more.",
                    gibibytes(placed.memory.unwrap_or_default())
                ),
            )),
        },
        "TIMEOUT" | "DEADLINE" => Ran {
            status: None,
            stopped: Some(Stop::TimedOut),
            report: Some(Report::Fail(
                FailInReason::TimedOut,
                format!(
                    "Slurm stopped it at its time limit of {timeout} second{}.",
                    if timeout == 1 { "" } else { "s" }
                ),
            )),
        },
        "CANCELLED" if cancelled => Ran {
            status: None,
            stopped: Some(Stop::Cancelled),
            report: None,
        },
        "CANCELLED" => interrupted(format!(
            "Its Slurm job {id} was cancelled on the cluster{}.",
            found
                .cancelled_by
                .as_deref()
                .map(|by| format!(" by user {by}"))
                .unwrap_or_default()
        )),
        "PREEMPTED" => interrupted(format!(
            "The cluster preempted its Slurm job {id} for other work."
        )),
        "NODE_FAIL" | "BOOT_FAIL" => interrupted(format!(
            "Its node{} failed while running Slurm job {id}.",
            if found.nodes.is_empty() {
                String::new()
            } else {
                format!(" ({})", found.nodes)
            }
        )),
        other => interrupted(format!("Slurm ended its job {id} as {other}.")),
    }
}

fn interrupted(message: String) -> Ran {
    Ran {
        status: None,
        stopped: Some(Stop::Interrupted),
        report: Some(Report::Fail(FailInReason::Interrupted, message)),
    }
}

/// What `sacct` says, as the server takes it.
fn accounting(lease_token: &str, found: &Accounted) -> SlurmIn {
    SlurmIn {
        state: report_state(&found.state),
        nodes: (!found.nodes.is_empty() && found.nodes != "None assigned")
            .then(|| found.nodes.clone()),
        submitted_at: found.submitted.map(commands::rfc3339),
        started_at: found.started.map(commands::rfc3339),
        ended_at: found.ended.map(commands::rfc3339),
        exit_code: found
            .exit_code
            .contains(':')
            .then(|| found.exit_code.clone()),
        usage: Some(SlurmUsageIn {
            elapsed: found.elapsed,
            cpu_seconds: found.cpu_seconds,
            max_rss: found.max_rss,
            alloc: Some(SlurmAllocIn {
                cpu: found.alloc_cpu,
                memory: found.alloc_memory,
                gpu_count: found.alloc_gpus,
            }),
        }),
        ..report_for(lease_token)
    }
}

fn status(code: i32) -> ExitStatus {
    #[cfg(unix)]
    {
        std::os::unix::process::ExitStatusExt::from_raw((code & 0xff) << 8)
    }
    #[cfg(not(unix))]
    {
        let _ = code;
        unreachable!("Slurm jobs run only on Unix")
    }
}

fn gibibytes(bytes: i64) -> String {
    #[allow(clippy::cast_precision_loss)]
    let gib = bytes as f64 / f64::from(1u32 << 30);
    if gib >= 1.0 {
        format!("{gib:.0} GiB")
    } else {
        format!("{} MiB", bytes >> 20)
    }
}

// --- Picking jobs up again after a restart -------------------------------------------------

/// Picks up the jobs the worker held when it stopped, from their directories: each whose
/// lease is still its own is followed again; the rest are cancelled and removed.
fn adopt(cluster: &Arc<Cluster>) -> Vec<thread::JoinHandle<()>> {
    let Ok(entries) = std::fs::read_dir(cluster.settings.work_dir.join("jobs")) else {
        return Vec::new();
    };
    let mut threads = Vec::new();
    for entry in entries.flatten() {
        let dir = entry.path();
        let read = |name: &str| std::fs::read(dir.join(name)).ok();
        // A job the worker stopped while staging has no note yet: its input says whose
        // lease it is, so its run hears it was interrupted rather than wait for the lease
        // to lapse.
        let found = read(KEPT)
            .and_then(|t| serde_json::from_slice::<Kept>(&t).ok())
            .or_else(|| {
                let input: RunInput = serde_json::from_slice(&read("input.json")?).ok()?;
                Some(Kept {
                    name: format!("iki-{}-{}", input.run.hrid, input.run.attempt),
                    job: input.job.id,
                    lease_token: input.job.lease_token,
                    slurm_id: None,
                    heartbeat_every: input.job.heartbeat_every,
                })
            });
        let Some(kept) = found else {
            // Nothing to follow, and no lease to give back: it lapses.
            if !cluster.config.keep_job_dirs {
                let _ = std::fs::remove_dir_all(&dir);
            }
            continue;
        };
        cluster.held.fetch_add(1, Ordering::SeqCst);
        let cluster = Arc::clone(cluster);
        threads.push(thread::spawn(move || {
            let ended = resume(&cluster, &kept);
            cluster.ended(ended);
        }));
    }
    threads
}

/// While the controller cannot answer, preserve the note and keep asking
/// Iki about the lease. Even a lost lease needs the ID for cancellation.
fn find_submission(
    slurm: &Slurm,
    beater: &Arc<Beater>,
    kept: &Kept,
    interrupted: &AtomicBool,
) -> (Reclaimed, Option<String>) {
    let mut lease = beater.reclaim(kept, interrupted);
    if kept.slurm_id.is_some() {
        return (lease, kept.slurm_id.clone());
    }
    let mut attempt = 0;
    loop {
        if matches!(lease, Reclaimed::Stopping) {
            return (lease, None);
        }
        match slurm.named(&kept.name) {
            Ok(found) => return (lease, found),
            Err(error) => {
                say::warn(
                    "Couldn't check the job's name with squeue. Trying again.",
                    &[("job", &kept.job), ("detail", &error)],
                );
                attempt += 1;
                pause(api::backoff(attempt), interrupted);
                if interrupted.load(Ordering::SeqCst) {
                    return (Reclaimed::Stopping, None);
                }
                if !matches!(lease, Reclaimed::Gone(_)) {
                    lease = beater.reclaim(kept, interrupted);
                }
            }
        }
    }
}

fn resume(cluster: &Arc<Cluster>, kept: &Kept) -> Ended {
    let dirs = cluster.dirs(&kept.job);
    let slurm = &cluster.settings.slurm;
    let (lease, found) = find_submission(slurm, &cluster.beater, kept, &cluster.interrupted);
    let beat = match lease {
        Reclaimed::Held(beat) => Some(beat),
        Reclaimed::Unsure => None,
        // It runs on, to be picked up when the worker next starts.
        Reclaimed::Stopping => return Ended::Done,
        Reclaimed::Gone(error) => {
            // Its lease lapsed while the worker was away, and the run went on without it.
            say::info(
                "A job's lease lapsed while the worker was stopped; cancelling it on the \
                 cluster.",
                &[("job", &kept.job), ("detail", &error)],
            );
            if let Some(id) = &found {
                let _ = slurm.cancel(id);
            }
            cluster.clean(&dirs);
            return if matches!(error, Error::Unauthorized(_)) {
                Ended::Unauthorized
            } else {
                Ended::Done
            };
        }
    };
    // Its heartbeats say what it's doing from the first: waiting, or (running or ended)
    // on its nodes.
    let waiting = found
        .as_ref()
        .and_then(|id| slurm.queued(std::slice::from_ref(id)).ok()?.remove(id))
        .is_some_and(|queued| commands::phase(&queued.state) == Phase::Pending);
    let held = Held::start(
        &cluster.api,
        &kept.job,
        &kept.lease_token,
        if waiting {
            HeartbeatInState::Pending
        } else {
            HeartbeatInState::Running
        },
        kept.heartbeat_every,
        Renewal::Shared,
    );
    let _renewing = cluster.beater.beat(&held.job, kept.heartbeat_every);
    let _watching = cluster.watcher.watch(&held.job);
    // The log carries on where the server's copy ends, from that point in the file. A
    // server that doesn't say (one older than `log_offset`) has at least what the worker
    // last knew it had.
    let mark = log_marks(&dirs).resume_at(
        beat.as_ref()
            .and_then(|b| b.log_offset)
            .map(|offset| u64::try_from(offset).unwrap_or(0)),
    );
    keep_log_marks(&held.job, &dirs);
    held.job.resume_log(mark.clone());
    let input = std::fs::read(control_dir(&dirs).join("input.json"))
        .ok()
        .and_then(|bytes| serde_json::from_slice::<RunInput>(&bytes).ok());
    let (Some(input), Some(id)) = (input, found) else {
        let ended = held.end(Some(Report::Fail(
            FailInReason::Interrupted,
            "iki-worker restarted before it could submit the job to the cluster.".into(),
        )));
        cluster.clean(&dirs);
        return ended;
    };
    let Some(placed) = input.job.slurm.clone() else {
        return held.end(None);
    };
    say::info(
        "Picked up a job on the cluster again.",
        &[("job", &kept.job), ("slurm_job", &id)],
    );
    let kept = Kept {
        slurm_id: Some(id),
        ..kept.clone()
    };
    let _ = keep(&dirs, &kept);
    let plugin_dir = dirs.root.join("plugin");
    let plan = Plan {
        input: &input,
        plugin_dir: &plugin_dir,
        built: None,
        timeout: Duration::from_secs(u64::try_from(input.job.timeout.max(1)).unwrap_or(3600)),
    };
    let host = Arc::clone(&held.job);
    // It's hidden in what the job prints on its node (`step`); the worker hides what it
    // can again here: the attempt's credentials, from its input.
    let report = job::conclude(&host, &plan, &dirs, |host, said, mask| {
        // Why the command said it failed, if it did so before the restart: it isn't read
        // again.
        said.lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone_from(&mark.error);
        let from = Following {
            read: mark.read,
            was: (!waiting).then_some(Phase::Running),
        };
        Ok(watch(
            cluster, host, &plan, &placed, &dirs, &kept, from, said, mask,
        ))
    });
    see_through(cluster, held, &dirs, report)
}

/// What the server says of a job's lease when the worker picks the job up again.
#[derive(Debug)]
enum Reclaimed {
    /// It's still the worker's.
    Held(HeartbeatOut),
    /// The server refused to say: the job is followed, and its heartbeats ask again.
    Unsure,
    /// It went elsewhere, or the server no longer takes the worker's token.
    Gone(Error),
    /// The worker is stopping before the server could say.
    Stopping,
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::api::{answering, serving};

    /// A script standing in for a tool. A child process writes it, so no thread here holds
    /// it open for writing when another test's thread forks: running it then would fail
    /// with "text file busy", and the fake would never run.
    pub(super) fn fake(dir: &Path, name: &str, script: &str) -> String {
        use std::io::Write;
        use std::process::{Command, Stdio};
        let path = dir.join(name);
        let mut writer = Command::new("/bin/sh")
            .args(["-c", "cat > \"$1\" && chmod 755 \"$1\"", "sh"])
            .arg(&path)
            .stdin(Stdio::piped())
            .spawn()
            .unwrap();
        let mut stdin = writer.stdin.take().unwrap();
        write!(stdin, "#!/bin/sh\n{script}\n").unwrap();
        drop(stdin);
        assert!(writer.wait().unwrap().success());
        path.to_string_lossy().into_owned()
    }

    fn settings(given: &[(&str, &str)]) -> Result<Option<Settings>, String> {
        let given: BTreeMap<String, String> = given
            .iter()
            .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
            .collect();
        Settings::from_env(&|name| given.get(name).cloned())
    }

    #[test]
    fn a_worker_submits_to_slurm_once_it_has_a_shared_work_directory() {
        assert_eq!(settings(&[]), Ok(None));
        let bin = std::env::temp_dir().join(format!("iki-slurm-bin-{}", std::process::id()));
        std::fs::create_dir_all(&bin).unwrap();
        std::fs::write(bin.join("apptainer"), "").unwrap();
        let path = bin.to_string_lossy().into_owned();
        let found = settings(&[("IKI_SLURM_WORK_DIR", "/scratch/iki"), ("PATH", &path)])
            .unwrap()
            .unwrap();
        assert_eq!(found.work_dir, PathBuf::from("/scratch/iki"));
        assert_eq!(found.image_cache, PathBuf::from("/scratch/iki/images"));
        assert_eq!(
            found.tools.apptainer,
            bin.join("apptainer").to_string_lossy()
        );
        assert_eq!(
            (found.max_jobs, found.poll_every),
            (100, Duration::from_secs(15))
        );
        let relative = settings(&[("IKI_SLURM_WORK_DIR", "scratch"), ("PATH", &path)]);
        assert!(relative.unwrap_err().contains("absolute"));
        let none = settings(&[("IKI_SLURM_WORK_DIR", "/scratch/iki"), ("PATH", "/nowhere")]);
        assert!(none.unwrap_err().contains("Couldn't find apptainer"));
        let zero = settings(&[
            ("IKI_SLURM_WORK_DIR", "/scratch/iki"),
            ("PATH", &path),
            ("IKI_SLURM_MAX_JOBS", "0"),
        ]);
        assert!(zero.unwrap_err().contains("IKI_SLURM_MAX_JOBS"));
    }

    fn kept() -> Kept {
        Kept {
            job: "0190a1b2-0000-7000-8000-000000000001".into(),
            lease_token: "0190a1b2-0000-7000-8000-000000000002".into(),
            name: "iki-RUN-000001-1".into(),
            slurm_id: Some("42".into()),
            heartbeat_every: 20,
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_submission_that_cannot_be_recorded_is_cancelled_by_id() {
        let bin = std::env::temp_dir().join(format!("iki-cancel-{}", std::process::id()));
        let dirs = Dirs::at(bin.clone());
        private_dir(&bin).unwrap();
        let slurm = Slurm {
            bin: Some(bin.clone()),
        };
        let mut job = kept();
        job.slurm_id = None;
        keep(&dirs, &job).unwrap();
        // The name note is safe, but the atomic replacement cannot be written.
        std::fs::create_dir(bin.join(KEPT).with_extension("partial")).unwrap();
        fake(&bin, "scancel", r#"echo "$1" >> "$0.log""#);
        assert!(remember_submission(&slurm, &dirs, &job, "42").is_err());
        assert_eq!(
            std::fs::read_to_string(bin.join("scancel.log")).unwrap(),
            "42\n"
        );
        assert_eq!(
            serde_json::from_slice::<Kept>(&std::fs::read(bin.join(KEPT)).unwrap()).unwrap(),
            job
        );
        // If the controller refuses cancellation, keep watching the known ID.
        std::fs::remove_file(bin.join("scancel")).unwrap();
        assert!(remember_submission(&slurm, &dirs, &job, "42").is_ok());
        std::fs::remove_dir_all(bin).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_submission_with_only_a_name_waits_for_squeue_to_answer() {
        let bin = std::env::temp_dir().join(format!("iki-find-{}", std::process::id()));
        private_dir(&bin).unwrap();
        let slurm = Slurm {
            bin: Some(bin.clone()),
        };
        fake(
            &bin,
            "squeue",
            r#"if [ ! -e "$0.log" ]; then
    touch "$0.log"
    exit 1
fi
echo 42"#,
        );
        let mut job = kept();
        job.slurm_id = None;
        let (api, calls) = answering(vec![(200, held_answer(&job.job, false))]);
        let (beater, stopping) = renewer(&api);
        let (lease, found) = find_submission(&slurm, &beater, &job, &AtomicBool::new(false));
        assert!(matches!(lease, Reclaimed::Held(_)));
        assert_eq!(found.as_deref(), Some("42"));
        assert_eq!(calls.load(Ordering::SeqCst), 2);
        stopping.store(true, Ordering::SeqCst);

        // A lost lease stays lost. We still need the ID to cancel the job.
        std::fs::remove_file(bin.join("squeue.log")).unwrap();
        let (api, calls) = answering(vec![(200, stale_answer(&job.job))]);
        let (beater, stopping) = renewer(&api);
        let (lease, found) = find_submission(&slurm, &beater, &job, &AtomicBool::new(false));
        assert!(matches!(lease, Reclaimed::Gone(Error::Stale(_))));
        assert_eq!(found.as_deref(), Some("42"));
        assert_eq!(calls.load(Ordering::SeqCst), 1);
        stopping.store(true, Ordering::SeqCst);
        std::fs::remove_dir_all(bin).unwrap();
    }

    /// A beater renewing leases through `api`, and what stops it.
    fn renewer(api: &Api) -> (Arc<Beater>, Arc<AtomicBool>) {
        let stopping = Arc::new(AtomicBool::new(false));
        (Beater::start(api.clone(), Arc::clone(&stopping)), stopping)
    }

    /// What `kept()`'s job's lease is, picked up again through a server answering
    /// `answers`, by a worker that's `interrupted` or not.
    fn picked_up(answers: Vec<(u16, serde_json::Value)>, interrupted: bool) -> Reclaimed {
        let (api, _) = answering(answers);
        let (beater, stopping) = renewer(&api);
        let reclaimed = beater.reclaim(&kept(), &AtomicBool::new(interrupted));
        stopping.store(true, Ordering::SeqCst);
        reclaimed
    }

    /// A heartbeat's answer renewing `job`'s lease, saying whether its run was cancelled.
    fn held_answer(job: &str, cancel_requested: bool) -> serde_json::Value {
        serde_json::json!({
            "jobs": {job: {
                "lease_expires_at": "2026-11-19T10:10:00Z",
                "cancel_requested": cancel_requested, "log_offset": 812,
            }},
            "stale": [], "refused": {},
        })
    }

    /// A heartbeat's answer saying the worker doesn't hold `job` any more.
    fn stale_answer(job: &str) -> serde_json::Value {
        serde_json::json!({"jobs": {}, "stale": [job], "refused": {}})
    }

    #[test]
    fn a_restarted_worker_keeps_its_job_through_a_server_that_cant_answer_yet() {
        let busy = serde_json::json!({"detail": "Service unavailable"});
        let (api, calls) = answering(vec![
            (503, busy.clone()),
            (429, busy),
            (200, held_answer(&kept().job, false)),
        ]);
        let (beater, stopping) = renewer(&api);
        let reclaimed = beater.reclaim(&kept(), &AtomicBool::new(false));
        assert!(
            matches!(&reclaimed, Reclaimed::Held(beat) if beat.log_offset == Some(812)),
            "{reclaimed:?}"
        );
        assert_eq!(calls.load(Ordering::SeqCst), 3);
        stopping.store(true, Ordering::SeqCst);
    }

    #[test]
    fn a_restarted_worker_carries_its_log_on_from_what_it_knew_when_the_server_wont_say() {
        let refused = serde_json::json!({"detail": "No."});
        let reclaimed = picked_up(vec![(422, refused)], false);
        assert!(matches!(reclaimed, Reclaimed::Unsure), "{reclaimed:?}");
        // It carries on from what it last knew the server had.
        let marks = logs::Marks {
            acked: logs::Mark {
                sent: 10,
                read: 6,
                error: None,
            },
            sending: None,
        };
        assert_eq!(marks.resume_at(None).sent, 10);
    }

    /// A stand-in server whose heartbeats answer `beat`, and whose watch answers `watch`.
    /// It notes what each watch asked after.
    fn cluster_server(
        beat: (u16, serde_json::Value),
        watch: (u16, serde_json::Value),
    ) -> (Api, Arc<Mutex<Vec<serde_json::Value>>>) {
        let asked = Arc::new(Mutex::new(Vec::new()));
        let noted = Arc::clone(&asked);
        let (api, _) = serving(move |path, body| {
            if path.starts_with(paths::WATCH) {
                noted.lock().unwrap().push(body.clone());
                watch.clone()
            } else {
                beat.clone()
            }
        });
        (api, asked)
    }

    fn until(what: impl Fn() -> bool) -> bool {
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            if what() {
                return true;
            }
            thread::sleep(Duration::from_millis(50));
        }
        false
    }

    #[test]
    fn a_write_window_keeps_the_slurm_attempt_and_its_accounting() {
        let kept = kept();
        let reports = Arc::new(Mutex::new(Vec::new()));
        let sent = Arc::clone(&reports);
        let (api, _) = serving(move |path, body| {
            if path.ends_with("/slurm") || path.ends_with("/fail") {
                let mut rows = sent.lock().unwrap();
                rows.push((path.to_owned(), body.clone()));
                if rows.len().is_multiple_of(2) {
                    return (200, serde_json::json!({"run_status":"failed"}));
                }
            }
            (409, serde_json::json!({"code":"deployment_recovery_mode"}))
        });
        let held = Held::start(
            &api,
            &kept.job,
            &kept.lease_token,
            HeartbeatInState::Running,
            20,
            Renewal::Shared,
        );
        let mut end = report_for(&kept.lease_token);
        end.usage = Some(SlurmUsageIn {
            elapsed: Some(42),
            alloc: None,
            cpu_seconds: None,
            max_rss: None,
        });
        report(&held.job, &end);
        held.end(Some(Report::Fail(
            FailInReason::Failed,
            "Slurm job failed".into(),
        )));
        let rows = reports.lock().unwrap();
        assert_eq!(rows.len(), 4);
        assert_eq!(rows[0], rows[1]);
        assert_eq!(rows[2], rows[3]);
        assert_eq!(rows[0].1["lease_token"], kept.lease_token);
        assert_eq!(rows[2].1["lease_token"], kept.lease_token);
    }

    #[test]
    fn a_cancel_reaches_a_cluster_job_whose_heartbeats_fail() {
        let kept = kept();
        let cancelled = serde_json::json!({"cancel_requested": [kept.job], "stale": []});
        let (api, asked) = cluster_server((503, serde_json::json!({})), (200, cancelled));
        let stopping = Arc::new(AtomicBool::new(false));
        let watcher = Watcher::start(api.clone(), Arc::clone(&stopping));
        let held = Held::start(
            &api,
            &kept.job,
            &kept.lease_token,
            HeartbeatInState::Running,
            20,
            Renewal::Shared,
        );
        let watching = watcher.watch(&held.job);
        assert!(until(|| held.job.stop_for() == Some(Stop::Cancelled)));
        // One watch for every job it holds, each by its lease.
        let first = asked.lock().unwrap()[0].clone();
        assert_eq!(
            first,
            serde_json::json!({"jobs": {kept.job.clone(): kept.lease_token.clone()}})
        );
        // Told, it isn't asked after again; let go, it's forgotten.
        assert!(watcher.leases().is_empty());
        drop(watching);
        assert!(watcher.jobs.lock().unwrap().is_empty());
        stopping.store(true, Ordering::SeqCst);
        held.job.cancel();
        let _ = held.detach();
    }

    #[test]
    fn a_job_the_watch_says_is_gone_is_let_go() {
        let kept = kept();
        let gone = serde_json::json!({"cancel_requested": [], "stale": [kept.job]});
        let (api, _) = cluster_server((503, serde_json::json!({})), (200, gone));
        let stopping = Arc::new(AtomicBool::new(false));
        let watcher = Watcher::start(api.clone(), Arc::clone(&stopping));
        let held = Held::start(
            &api,
            &kept.job,
            &kept.lease_token,
            HeartbeatInState::Running,
            20,
            Renewal::Shared,
        );
        let _watching = watcher.watch(&held.job);
        assert!(until(|| held.job.is_lost()));
        stopping.store(true, Ordering::SeqCst);
        let _ = held.detach();
    }

    #[test]
    fn a_server_that_cant_watch_leaves_cancels_to_heartbeats() {
        let kept = kept();
        let missing = serde_json::json!({"detail": "Not found."});
        let (api, asked) = cluster_server((200, held_answer(&kept.job, true)), (404, missing));
        let stopping = Arc::new(AtomicBool::new(false));
        let watcher = Watcher::start(api.clone(), Arc::clone(&stopping));
        let beater = Beater::start(api.clone(), Arc::clone(&stopping));
        let held = Held::start(
            &api,
            &kept.job,
            &kept.lease_token,
            HeartbeatInState::Running,
            20,
            Renewal::Shared,
        );
        let _renewing = beater.beat(&held.job, 20);
        let _watching = watcher.watch(&held.job);
        assert!(until(|| held.job.stop_for() == Some(Stop::Cancelled)));
        // Asked once, then left alone a while, not asked again and again.
        assert!(until(|| !asked.lock().unwrap().is_empty()));
        thread::sleep(Duration::from_millis(1500));
        assert_eq!(asked.lock().unwrap().len(), 1);
        stopping.store(true, Ordering::SeqCst);
        let _ = held.detach();
    }

    #[test]
    fn a_worker_holds_as_many_jobs_as_one_watch_covers() {
        let bin = std::env::temp_dir().join(format!("iki-slurm-max-{}", std::process::id()));
        std::fs::create_dir_all(&bin).unwrap();
        std::fs::write(bin.join("apptainer"), "").unwrap();
        let path = bin.to_string_lossy().into_owned();
        let at = |n: &str| {
            settings(&[
                ("IKI_SLURM_WORK_DIR", "/scratch/iki"),
                ("PATH", &path),
                ("IKI_SLURM_MAX_JOBS", n),
            ])
        };
        assert_eq!(at("1000").unwrap().unwrap().max_jobs, 1000);
        assert!(at("1001").unwrap_err().contains("at most 1000"));
    }

    #[test]
    fn a_restarted_worker_lets_go_of_a_job_only_when_the_server_says_its_lease_is_gone() {
        let failing = (500, serde_json::json!({}));
        let reclaimed = picked_up(vec![failing, (200, stale_answer(&kept().job))], false);
        assert!(
            matches!(reclaimed, Reclaimed::Gone(Error::Stale(_))),
            "{reclaimed:?}"
        );
        let reclaimed = picked_up(vec![(401, serde_json::json!({}))], false);
        assert!(
            matches!(reclaimed, Reclaimed::Gone(Error::Unauthorized(_))),
            "{reclaimed:?}"
        );
        // Refused for another reason: the lease may still be its own, so it's followed.
        let refused = serde_json::json!({
            "jobs": {}, "stale": [], "refused": {kept().job: "It can't go back."},
        });
        let reclaimed = picked_up(vec![(200, refused)], false);
        assert!(matches!(reclaimed, Reclaimed::Unsure), "{reclaimed:?}");
        // A worker stopping before the server answers leaves its job running.
        let reclaimed = picked_up(vec![(503, serde_json::json!({}))], true);
        assert!(matches!(reclaimed, Reclaimed::Stopping), "{reclaimed:?}");
    }

    /// `count` jobs held as a cluster's worker holds them, their leases renewed by `beater`
    /// every second.
    fn held_by(api: &Api, beater: &Arc<Beater>, count: usize) -> Vec<(Held, Renewing)> {
        (0..count)
            .map(|n| {
                let held = Held::start(
                    api,
                    &format!("job-{n:04}"),
                    &format!("lease-{n:04}"),
                    HeartbeatInState::Pending,
                    1,
                    Renewal::Shared,
                );
                let renewing = beater.beat(&held.job, 1);
                (held, renewing)
            })
            .collect()
    }

    #[test]
    fn a_worker_holding_its_most_jobs_renews_them_all_in_one_heartbeat_each_time() {
        // A cancelled run, a lease gone elsewhere, and a state the server won't take,
        // among the rest: each job hears only what the server said of it.
        let asked = Arc::new(Mutex::new(Vec::<serde_json::Value>::new()));
        let noted = Arc::clone(&asked);
        let others = Arc::new(AtomicUsize::new(0));
        let counted = Arc::clone(&others);
        let (api, _) = serving(move |path, body| {
            if path != paths::HEARTBEAT {
                counted.fetch_add(1, Ordering::SeqCst);
                return (404, serde_json::json!({"detail": "Not found."}));
            }
            noted.lock().unwrap().push(body.clone());
            let mut jobs = serde_json::Map::new();
            for id in body["jobs"].as_object().unwrap().keys() {
                if !matches!(id.as_str(), "job-0001" | "job-0002") {
                    let beat = serde_json::json!({
                        "lease_expires_at": "2026-11-19T10:10:00Z",
                        "cancel_requested": id == "job-0000", "log_offset": 0,
                    });
                    jobs.insert(id.clone(), beat);
                }
            }
            let stale: Vec<&str> = ["job-0001"]
                .into_iter()
                .filter(|id| body["jobs"].get(id).is_some())
                .collect();
            let answer = serde_json::json!({
                "jobs": jobs, "stale": stale,
                "refused": {"job-0002": "A job can't go from running back to pending."},
            });
            (200, answer)
        });
        let (beater, stopping) = renewer(&api);
        let held = held_by(&api, &beater, MAX_JOBS);
        // Rounds can go while the jobs are still being taken on, on a busy machine all of
        // them: count only those after every job is held. The first of those may have
        // left before the last job arrived; the next can't have.
        let before = asked.lock().unwrap().len();
        let began = Instant::now();
        assert!(until(|| asked.lock().unwrap().len() >= before + 3));
        let rounds = asked.lock().unwrap()[before..].to_vec();
        let took = began.elapsed();
        // One heartbeat a second for every job, each with its lease and where it's got to,
        // and none of a job's own.
        assert!(
            rounds.len() <= 2 + usize::try_from(took.as_secs()).unwrap(),
            "{} in {took:?}",
            rounds.len()
        );
        assert_eq!(others.load(Ordering::SeqCst), 0);
        // Once every job is held, a heartbeat asks after each of them but the one whose
        // lease is gone, which the first answer to name it lets go.
        let all = rounds[1]["jobs"].as_object().unwrap();
        assert!(
            (0..MAX_JOBS)
                .filter(|&i| i != 1)
                .all(|i| all.contains_key(&format!("job-{i:04}"))),
            "{} of {MAX_JOBS}",
            all.len()
        );
        assert_eq!(
            all["job-0999"],
            serde_json::json!({"lease_token": "lease-0999", "state": "pending"})
        );
        let (cancelled, gone, refused) = (&held[0].0.job, &held[1].0.job, &held[2].0.job);
        assert_eq!(cancelled.stop_for(), Some(Stop::Cancelled));
        assert!(gone.is_lost());
        assert_eq!(refused.stop_for(), None);
        assert!(held[3..].iter().all(|(h, _)| h.job.stop_for().is_none()));
        // A job whose lease is gone isn't asked after again; the rest are.
        let last = rounds.last().unwrap()["jobs"].as_object().unwrap();
        assert_eq!(last.len(), MAX_JOBS - 1);
        assert!(!last.contains_key("job-0001"));
        stopping.store(true, Ordering::SeqCst);
        let letting_go: Vec<_> = held
            .into_iter()
            .map(|(held, renewing)| {
                thread::spawn(move || {
                    drop(renewing);
                    held.detach()
                })
            })
            .collect();
        for going in letting_go {
            let _ = going.join();
        }
        assert!(beater.jobs.lock().unwrap().is_empty());
    }

    #[test]
    fn jobs_picked_up_again_together_are_asked_after_together() {
        let (api, asked) = renewing_server();
        let (beater, stopping) = renewer(&api);
        let picking: Vec<_> = (0..MAX_JOBS)
            .map(|n| {
                let beater = Arc::clone(&beater);
                thread::spawn(move || {
                    let kept = Kept {
                        job: format!("job-{n:04}"),
                        ..kept()
                    };
                    beater.reclaim(&kept, &AtomicBool::new(false))
                })
            })
            .collect();
        for picked in picking {
            assert!(matches!(picked.join().unwrap(), Reclaimed::Held(_)));
        }
        // However they fall between heartbeats, a second apart: a few, not 1,000.
        let rounds = asked.lock().unwrap().len();
        assert!(rounds <= 3, "{rounds}");
        assert!(beater.jobs.lock().unwrap().is_empty());
        stopping.store(true, Ordering::SeqCst);
    }

    /// A stand-in server renewing every lease it's asked to, noting which jobs each
    /// heartbeat asked after.
    fn renewing_server() -> (Api, Arc<Mutex<Vec<Vec<String>>>>) {
        let asked = Arc::new(Mutex::new(Vec::new()));
        let noted = Arc::clone(&asked);
        let (api, _) = serving(move |_, body| {
            let ids: Vec<String> = body["jobs"].as_object().unwrap().keys().cloned().collect();
            let beat = serde_json::json!({
                "lease_expires_at": "2026-11-19T10:10:00Z",
                "cancel_requested": false, "log_offset": 0,
            });
            let jobs: serde_json::Map<String, serde_json::Value> =
                ids.iter().map(|id| (id.clone(), beat.clone())).collect();
            noted.lock().unwrap().push(ids);
            (
                200,
                serde_json::json!({"jobs": jobs, "stale": [], "refused": {}}),
            )
        });
        (api, asked)
    }

    #[test]
    fn a_job_picked_up_again_and_again_doesnt_put_off_the_rest() {
        let (api, asked) = renewing_server();
        let (beater, stopping) = renewer(&api);
        let held = Held::start(
            &api,
            "job-held",
            "lease-held",
            HeartbeatInState::Pending,
            2,
            Renewal::Shared,
        );
        let renewing = beater.beat(&held.job, 2);
        // Picked up again about once a second, as while `squeue` can't say.
        let began = Instant::now();
        while began.elapsed() < Duration::from_millis(4500) {
            let back = Kept {
                job: "job-back".into(),
                heartbeat_every: 2,
                ..kept()
            };
            let reclaimed = beater.reclaim(&back, &AtomicBool::new(false));
            assert!(matches!(reclaimed, Reclaimed::Held(_)), "{reclaimed:?}");
        }
        // The job held is renewed every two seconds all the same: at 0, 2 and 4.
        let rounds = asked.lock().unwrap().clone();
        let renewed = rounds
            .iter()
            .filter(|ids| ids.contains(&"job-held".to_owned()));
        assert!(renewed.count() >= 3, "{rounds:?}");
        stopping.store(true, Ordering::SeqCst);
        drop(renewing);
        let _ = held.detach();
    }

    #[test]
    fn what_sacct_says_goes_to_the_server_as_it_takes_it() {
        let found = Accounted {
            state: "OUT_OF_MEMORY".into(),
            cancelled_by: None,
            exit_code: "0:0".into(),
            elapsed: Some(42),
            cpu_seconds: Some(40.5),
            max_rss: Some(1 << 20),
            alloc_cpu: Some(2.0),
            alloc_memory: Some(1 << 30),
            alloc_gpus: None,
            nodes: "c1".into(),
            submitted: Some(1_700_000_000),
            started: Some(1_700_000_010),
            ended: Some(1_700_000_052),
        };
        let fields = serde_json::to_value(accounting("lease", &found)).unwrap();
        assert_eq!(fields["lease_token"], "lease");
        assert_eq!(fields["state"], "OUT_OF_MEMORY");
        assert_eq!(fields["exit_code"], "0:0");
        assert_eq!(fields["usage"]["elapsed"], 42);
        assert_eq!(fields["usage"]["alloc"]["cpu"], 2.0);
        assert_eq!(fields["nodes"], "c1");
        assert_eq!(fields["started_at"], "2023-11-14T22:13:30Z");
        let unknown = serde_json::to_value(accounting(
            "lease",
            &Accounted {
                state: "NEW_SLURM_STATE".into(),
                exit_code: String::new(),
                ..found
            },
        ))
        .unwrap();
        assert!(unknown.get("state").is_none());
        assert!(unknown.get("exit_code").is_none());
        assert_eq!(unknown["usage"], fields["usage"]);
    }
}
