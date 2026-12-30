//! Renewing the leases of the jobs a worker holds, and hearing of their cancels (ADR 0043,
//! 0167, 0440, 0441). Every worker does it the same way, however many jobs it holds: one
//! heartbeat of them all every `heartbeat_every` seconds (`paths::HEARTBEAT`), and one
//! long-poll that answers the moment any of their runs is cancelled (`paths::WATCH`). A
//! worker running one job at a time holds one; a Slurm cluster's worker up to 1,000.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, PoisonError, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use iki_protocol::{HeartbeatIn, HeartbeatOut, HeartbeatsIn, HeartbeatsOut, paths};
use serde::Deserialize;

use crate::api::{self, Api, Error};
use crate::job::{self, Host, Job};
use crate::say;

/// Renews the lease of every job a worker holds and watches them all for cancels.
pub(crate) struct Renewals {
    pub(crate) beater: Arc<Beater>,
    pub(crate) watcher: Arc<Watcher>,
}

impl Renewals {
    /// Starts the heartbeat and the watch, through `api`, until `stopping` is set. They
    /// send nothing while the worker holds no job.
    pub(crate) fn start(api: &Api, stopping: &Arc<AtomicBool>) -> Self {
        Self {
            beater: Beater::start(api.clone(), Arc::clone(stopping)),
            watcher: Watcher::start(api.clone(), Arc::clone(stopping)),
        }
    }

    /// Renews `job`'s lease every `every` seconds, and watches its run for a cancel, until
    /// what's returned is dropped.
    pub(crate) fn hold(&self, job: &Arc<Job>, every: i64) -> Renewed {
        Renewed {
            _renewing: self.beater.beat(job, every),
            _watching: self.watcher.watch(job),
        }
    }
}

/// A job whose lease is renewed and whose run is watched, until this is dropped.
pub(crate) struct Renewed {
    _renewing: Renewing,
    _watching: Watching,
}

/// A job the worker picks up again after it restarted, and what it knows of its lease.
pub(crate) struct PickedUp<'a> {
    pub(crate) job: &'a str,
    pub(crate) lease_token: &'a str,
    /// How often its lease is renewed, as the server said when it leased it.
    pub(crate) every: i64,
}

fn pause(wait: Duration, stopping: &AtomicBool) {
    let end = Instant::now() + wait;
    while Instant::now() < end && !stopping.load(Ordering::SeqCst) {
        thread::sleep(Duration::from_millis(100));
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
/// their runs is cancelled (ADR 0167): a cancel reaches the job's command at once, and
/// still does when heartbeats fail.
pub(crate) struct Watcher {
    /// Each job it watches, and whether the server has already said what became of it.
    jobs: Mutex<BTreeMap<String, (Arc<Job>, bool)>>,
}

/// Seconds a watch waits for news.
const WATCH_WAIT: u32 = 25;

impl Watcher {
    pub(crate) fn start(api: Api, stopping: Arc<AtomicBool>) -> Arc<Self> {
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
                    // A server that won't say now, as while it drains: heartbeats still
                    // carry cancels meanwhile.
                    Err(error) => {
                        failures += 1;
                        let wait = api::backoff(failures);
                        say::warn(
                            "Couldn't watch the jobs for cancels; trying again.",
                            &[("detail", &error), ("in_seconds", &wait.as_secs())],
                        );
                        pause(wait, &stopping);
                    }
                }
            }
        });
        watcher
    }

    /// Each job to ask after, by its ID, with its lease token: those the server hasn't
    /// said anything of.
    pub(crate) fn leases(&self) -> BTreeMap<String, String> {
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
                    job.lost(&Error::Stale(STALE.into()));
                }
            }
        }
    }

    /// Watches `job` until what's returned is dropped.
    pub(crate) fn watch(self: &Arc<Self>, job: &Arc<Job>) -> Watching {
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
pub(crate) struct Watching {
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
    /// The worker doesn't hold it any more, or can't renew it: with why.
    Stale(String),
    /// The server no longer takes the worker's token.
    Unauthorized(String),
    /// The server refused to say, with why.
    Refused(String),
}

/// Why a job the server says the worker doesn't hold stops.
const STALE: &str = "The server says this worker doesn't hold the job any more.";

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
/// holding 1,000 jobs sends three heartbeats a minute, not 3,000, and one holding one job
/// sends the same three. Each job hears what the server said of it alone: its run was
/// cancelled, or its lease is gone.
pub(crate) struct Beater {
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
    pub(crate) fn start(api: Api, stopping: Arc<AtomicBool>) -> Arc<Self> {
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
                        "The heartbeat failed; trying again.",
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
                // A server of another protocol version renews nothing this worker holds.
                Err(Error::Refused { code, detail, .. }) if api::another_protocol(&code) => {
                    say::warn(
                        "The server speaks another version of the worker protocol.",
                        &[("jobs", &ids.len()), ("detail", &detail)],
                    );
                    self.told(&ids, &Beaten::Stale(detail), round.waiting);
                    next = after(round.every);
                }
                Err(Error::Refused { detail, .. } | Error::Stale(detail)) => {
                    say::warn(
                        "The server refused the heartbeat.",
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
                Beaten::Stale(STALE.to_owned())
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
    pub(crate) fn beat(self: &Arc<Self>, job: &Arc<Job>, every: i64) -> Renewing {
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
    pub(crate) fn reclaim(
        self: &Arc<Self>,
        picked: &PickedUp<'_>,
        interrupted: &AtomicBool,
    ) -> Reclaimed {
        let (sender, answers) = mpsc::channel();
        {
            let mut jobs = self.jobs.lock().unwrap_or_else(PoisonError::into_inner);
            jobs.entry(picked.job.to_owned())
                .or_insert_with(|| Beating {
                    lease_token: picked.lease_token.to_owned(),
                    job: None,
                    every: job::every_seconds(picked.every),
                    waiting: Vec::new(),
                })
                .waiting
                .push(sender);
        }
        self.asked.notify_all();
        let _asking = Asking {
            beater: Arc::clone(self),
            id: picked.job.to_owned(),
        };
        loop {
            match answers.recv_timeout(Duration::from_millis(100)) {
                Ok(Beaten::Held(beat)) => return Reclaimed::Held(beat),
                Ok(Beaten::Stale(why)) => return Reclaimed::Gone(Error::Stale(why)),
                Ok(Beaten::Unauthorized(detail)) => {
                    return Reclaimed::Gone(Error::Unauthorized(detail));
                }
                Ok(Beaten::Refused(detail)) => {
                    say::warn(
                        "The server refused a job's heartbeat; following it anyway.",
                        &[("job", &picked.job), ("detail", &detail)],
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
        Beaten::Stale(why) => job.lost(&Error::Stale(why.clone())),
        Beaten::Unauthorized(detail) => job.lost(&Error::Unauthorized(detail.clone())),
        Beaten::Held(_) | Beaten::Refused(_) => {}
    }
}

/// A job whose lease the beater renews, until this is dropped.
pub(crate) struct Renewing {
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

/// What the server says of a job's lease when the worker picks the job up again.
#[derive(Debug)]
pub(crate) enum Reclaimed {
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
impl Renewals {
    /// Renewals that send nothing: for tests of what a job reports.
    pub(crate) fn quiet(api: &Api) -> Self {
        Self::start(api, &Arc::new(AtomicBool::new(true)))
    }
}

#[cfg(test)]
impl Beater {
    /// Whether it renews no job's lease.
    pub(crate) fn renews_none(&self) -> bool {
        self.jobs
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .is_empty()
    }
}

#[cfg(test)]
impl Watcher {
    /// Whether it watches no job.
    pub(crate) fn watches_none(&self) -> bool {
        self.jobs
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .is_empty()
    }
}
