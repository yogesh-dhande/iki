//! A worker's life: register (or open its saved key), lease jobs one at a time and run
//! them, and deregister when it stops for good (ADR 0043).

use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::Duration;

use iki_protocol::{
    PROTOCOL_VERSION, PluginCode, RegisterIn, UpdateOut, WorkerIn, WorkerOut, paths,
};

use crate::api::{self, Api, Error};
use crate::config::{Config, Shutdown};
use crate::job::{self, Ended};
use crate::renewal::Renewals;
use crate::say;
use crate::{between, bundles, plugins, slurm, update};

/// Seconds a lease request waits for work. Short enough that a stopping worker isn't
/// held for long (give pods a termination grace period of at least a minute).
const LEASE_WAIT: u32 = 20;

#[cfg(test)]
use iki_worker_client::token::save;
pub use iki_worker_client::token::{Saved, load_any};

fn load(path: &Path, url: &str) -> Option<Saved> {
    load_any(path).filter(|saved| saved.url == url)
}

/// Use this machine's saved key, or enroll an image using its bootstrap credential.
fn sign_in(
    config: &Config,
    plugins: Option<&[PluginCode]>,
    interrupted: &AtomicBool,
) -> Result<(Api, bool), String> {
    let mut saved = config
        .state_file
        .as_deref()
        .and_then(|path| load(path, &config.url));
    let mut ephemeral = false;
    if saved.as_ref().is_none_or(|saved| saved.id.is_empty()) {
        let body = RegisterIn {
            collection_only: None,
            capacity: config.capacity.clone(),
            name: config.name.clone(),
            hostname: iki_worker_client::hostname(),
            operating_system: std::env::consts::OS.to_owned(),
            plugins: plugins.unwrap_or_default().to_vec(),
            version: env!("CARGO_PKG_VERSION").to_owned(),
        };
        let (worker, registered) =
            api::retrying(std::time::Instant::now() + Duration::from_secs(120), || {
                if let Some(federation) = config.federation.as_deref() {
                    iki_worker_client::federate(
                        &config.url,
                        federation,
                        &body,
                        config.state_file.as_deref(),
                    )
                } else if let Some(token) = config.registration_token.as_deref() {
                    iki_worker_client::enroll(
                        &config.url,
                        token,
                        &body,
                        config.state_file.as_deref(),
                    )
                } else {
                    Err(Error::Unauthorized(
                        "Register with a token file from a Compute Admin (Compute → Workers)."
                            .to_owned(),
                    ))
                }
            })
            .map_err(|error| couldnt("Couldn't register with", &config.url, &error))?;
        say::info(
            "Registered.",
            &[
                ("worker", &worker.id),
                ("fingerprint", &worker.fingerprint),
                ("admission", &registered.admission),
            ],
        );
        saved = Some(worker);
        ephemeral = config.state_file.is_none();
    }
    let saved = saved.ok_or("Worker registration could not be saved.")?;
    let fingerprint = saved.fingerprint.clone();
    let api =
        Api::registered(saved, config.state_file.clone()).map_err(|error| error.to_string())?;
    let mut reported = false;
    loop {
        let contact =
            api::retrying(
                std::time::Instant::now() + Duration::from_secs(120),
                || match plugins {
                    Some(plugins) => tell(&api, config, plugins),
                    None => api.get::<WorkerOut>(paths::ME).map(|_| ()),
                },
            );
        match contact {
            Ok(()) => return Ok((api, ephemeral)),
            Err(Error::Refused { code, detail, .. })
                if code == "worker_admission_required" && !detail.contains("rejected") =>
            {
                if !reported {
                    say::info(
                        "Waiting for worker approval.",
                        &[("fingerprint", &fingerprint)],
                    );
                    reported = true;
                }
                pause(Duration::from_secs(10), interrupted);
                if interrupted.load(Ordering::SeqCst) {
                    return Err("Stopped while waiting for approval.".to_owned());
                }
            }
            Err(error) => return Err(couldnt("Couldn't sign in to", &config.url, &error)),
        }
    }
}

/// What to say when the worker can't register or sign in: that the server speaks another
/// version of the worker protocol (ADR 0441), if it does, so the worker stops before it
/// leases anything, rather than lose its jobs' leases to routes the server doesn't have.
pub(crate) fn couldnt(doing: &str, url: &str, error: &Error) -> String {
    match error {
        Error::Refused { code, detail, .. } if api::another_protocol(code) => {
            format!("{doing} {url}: {detail}")
        }
        // A server from before it said which version it speaks has none of this one's
        // routes.
        Error::Refused { status: 404, .. } => format!(
            "{doing} {url}: it has no version {PROTOCOL_VERSION} of the worker protocol, which \
             iki-worker {} speaks. It's an Iki server older than this worker, or not an Iki \
             server: upgrade the server, or run the iki-worker release it comes with.",
            env!("CARGO_PKG_VERSION")
        ),
        error => format!("{doing} {url}: {error}"),
    }
}

/// Says what the worker runs now (`PUT /me`).
fn tell(api: &Api, config: &Config, plugins: &[PluginCode]) -> Result<(), Error> {
    let body = WorkerIn {
        capacity: config.capacity.clone(),
        plugins: plugins.to_vec(),
        version: env!("CARGO_PKG_VERSION").to_owned(),
    };
    api.put::<_, WorkerOut>(paths::ME, &body).map(|_| ())
}

/// How often an idle worker that fetches its plugins asks whether they changed: an
/// upgrade reaches it without a restart.
const RESYNC_EVERY: Duration = Duration::from_secs(600);

/// What the server installs now, fetched and built, told to the server.
fn fetch_plugins(
    api: &Api,
    config: &Config,
    listed: &[iki_protocol::AvailableOut],
) -> Result<plugins::Have, Error> {
    let have = if config.slurm.is_some() {
        bundles::sync_code(api, &config.cache_dir, listed)
    } else {
        bundles::sync(api, &config.cache_dir, listed)
    };
    if have.code.is_empty() && !listed.is_empty() {
        say::warn("Fetched no plugin this worker can run.", &[]);
    }
    api::retrying(std::time::Instant::now() + Duration::from_secs(120), || {
        tell(api, config, &have.code)
    })?;
    Ok(have)
}

/// Fetches the server's plugins again if they changed since `listed`.
fn resync(
    api: &Api,
    config: &Config,
    listed: &mut Vec<iki_protocol::AvailableOut>,
    have: &mut plugins::Have,
) {
    match bundles::available(api) {
        Ok(now) if now != *listed => {
            say::info("The server's plugins changed; fetching them.", &[]);
            match fetch_plugins(api, config, &now) {
                Ok(fetched) => {
                    *have = fetched;
                    *listed = now;
                }
                Err(error) => say::warn(
                    "Couldn't say what this worker runs now.",
                    &[("detail", &error)],
                ),
            }
        }
        Ok(_) => {}
        Err(error) => say::warn(
            "Couldn't ask which plugins the server installs.",
            &[("detail", &error)],
        ),
    }
}

/// Updates the worker to `update` (ADR 0060), once per version, and starts it in this
/// process's place. Returns why it couldn't start the new one, if it updated but that
/// failed; otherwise the worker goes on as it is.
fn self_update(
    config: &Config,
    update: Option<&UpdateOut>,
    tried: &mut Option<String>,
) -> Option<String> {
    let update = update?;
    if tried.as_deref() == Some(update.version.as_str()) {
        return None;
    }
    *tried = Some(update.version.clone());
    if !config.auto_update {
        say::warn(
            "The server wants a newer iki-worker; IKI_WORKER_AUTO_UPDATE=0 leaves that to you.",
            &[("version", &update.version)],
        );
        return None;
    }
    say::info("Updating iki-worker.", &[("version", &update.version)]);
    let exe = match std::env::current_exe() {
        Ok(exe) => exe,
        Err(error) => {
            say::warn(
                "Couldn't update: couldn't tell where iki-worker is.",
                &[("detail", &error)],
            );
            return None;
        }
    };
    match update::install(update, &exe, config.allow_http) {
        Ok(exe) => Some(update::restart(&exe, config.registration_token.as_deref())),
        Err(error) => {
            say::warn(
                "Couldn't update iki-worker; carrying on with this one.",
                &[("version", &update.version), ("detail", &error)],
            );
            None
        }
    }
}

/// What the server says of this worker now, including any update.
fn told(api: &Api) -> Option<UpdateOut> {
    match api.get::<WorkerOut>(paths::ME) {
        Ok(Some(me)) => me.update,
        Ok(None) => None,
        Err(error) => {
            say::warn(
                "Couldn't ask the server about this worker.",
                &[("detail", &error)],
            );
            None
        }
    }
}

/// Sleeps for `wait`, waking early if the worker is stopping.
fn pause(wait: Duration, interrupted: &AtomicBool) {
    let end = std::time::Instant::now() + wait;
    while std::time::Instant::now() < end && !interrupted.load(Ordering::SeqCst) {
        thread::sleep(Duration::from_millis(100));
    }
}

/// What the worker runs: its local plugins, the one plugin whose image it runs in, or
/// the server's plugins, fetched and built. Returns what the server listed, too.
fn plugins_for(
    api: &Api,
    config: &Config,
    local: Option<plugins::Have>,
) -> Result<(Vec<iki_protocol::AvailableOut>, plugins::Have), String> {
    if let Some(have) = local {
        return Ok((Vec::new(), have));
    }
    let listed = bundles::available(api).map_err(|e| unreachable_or_revoked(config, &e))?;
    let have = match &config.image {
        Some(image) => {
            let have = bundles::sync_image(api, &config.cache_dir, &listed, image)?;
            api::retrying(std::time::Instant::now() + Duration::from_secs(120), || {
                tell(api, config, &have.code)
            })
            .map_err(|e| unreachable_or_revoked(config, &e))?;
            have
        }
        None => {
            fetch_plugins(api, config, &listed).map_err(|e| unreachable_or_revoked(config, &e))?
        }
    };
    Ok((listed, have))
}

/// Makes the machine clean for the next job (ADR 0062): stops what the last one left
/// running, empties `IKI_WORKER_CLEAN_DIR`, and fetches the plugin's code again if it was
/// in there.
fn clean_up(
    api: &Api,
    config: &Config,
    listed: &[iki_protocol::AvailableOut],
    have: &mut plugins::Have,
) -> Result<Cleaned, String> {
    between::end_strays()?;
    if between::owns_processes() {
        between::empty(Path::new("/dev/shm"))?;
    }
    let Some(dir) = &config.clean_dir else {
        return Ok(Cleaned::Ready);
    };
    between::empty(dir)?;
    if let Some(image) = &config.image
        && config.cache_dir.starts_with(dir)
    {
        match bundles::sync_image(api, &config.cache_dir, listed, image) {
            Ok(fetched) => *have = fetched,
            // The code it started with may have changed since: an upgrade, or a local
            // directory edited. A machine built for it can't take the new code.
            Err(error) => {
                let now = bundles::available(api).map_err(|e| e.to_string())?;
                if bundles::code_changed(listed, &now, image.plugin()) {
                    return Ok(Cleaned::Outdated);
                }
                return Err(error);
            }
        }
    }
    Ok(Cleaned::Ready)
}

/// Whether an idle worker stops: no job came for `IKI_WORKER_IDLE_EXIT`, or its local
/// directory's code changed since it started.
fn done_idling(
    api: &Api,
    config: &Config,
    listed: &[iki_protocol::AvailableOut],
    idle_since: std::time::Instant,
) -> bool {
    if config
        .idle_exit
        .is_some_and(|wait| idle_since.elapsed() >= wait)
    {
        say::info("No job came for a while; stopping.", &[]);
        return true;
    }
    outdated_while_idle(api, config, listed)
}

/// Whether a machine with a local directory's code, idle, finds the directory changed
/// since it started. The server leases it none of that plugin's jobs now (ADR 0062), so
/// rather than wait idle to be stopped, it stops, for one with the new code to take over.
fn outdated_while_idle(api: &Api, config: &Config, listed: &[iki_protocol::AvailableOut]) -> bool {
    let Some(image) = &config.image else {
        return false;
    };
    let changed = bundles::is_local(listed, image.plugin())
        && bundles::available(api)
            .is_ok_and(|now| bundles::code_changed(listed, &now, image.plugin()));
    if changed {
        say::info(
            "The plugin's code changed since this machine started; stopping, so one with \
             the new code takes over.",
            &[],
        );
    }
    changed
}

/// Cleans the machine for the next job: what the worker stops with, if it can't take one.
fn ready_for_next(
    api: &Api,
    config: &Config,
    listed: &[iki_protocol::AvailableOut],
    have: &mut plugins::Have,
) -> Option<Result<(), String>> {
    match clean_up(api, config, listed, have) {
        Ok(Cleaned::Ready) => None,
        Ok(Cleaned::Outdated) => {
            say::info(
                "The plugin's code changed since this machine started; stopping, so one with \
                 the new code takes over.",
                &[],
            );
            Some(Ok(()))
        }
        // A machine that can't be made clean takes no more jobs.
        Err(error) => Some(Err(error)),
    }
}

/// Whether the machine is ready for the next job, once cleaned.
#[derive(Debug, PartialEq, Eq)]
enum Cleaned {
    Ready,
    /// Its plugin's code changed since it started: a machine with the new code takes over.
    Outdated,
}

/// Warns about settings that work, but shouldn't be left that way.
fn warn_about(config: &Config, local: Option<&plugins::Have>) {
    if config.allow_http && config.url.starts_with("http://") {
        say::warn(
            "IKI_ALLOW_HTTP is set: this worker's token and every result travel unencrypted. \
             Only for a development cluster.",
            &[("server", &config.url)],
        );
    }
    if let (Some(have), Some(dir)) = (local, &config.plugins_dir)
        && have.code.is_empty()
    {
        say::warn(
            "IKI_PLUGINS_DIR holds no plugins, so this worker can run nothing.",
            &[("path", &dir.display())],
        );
    }
}

/// A stopping worker takes no more leases. An interrupted worker also ends its command.
fn watch_signals(shutdown: Shutdown) -> Result<(Arc<AtomicBool>, Arc<AtomicBool>), String> {
    let interrupted = Arc::new(AtomicBool::new(false));
    let stopping = Arc::new(AtomicBool::new(false));
    for signal in [signal_hook::consts::SIGTERM, signal_hook::consts::SIGINT] {
        signal_hook::flag::register(signal, Arc::clone(&stopping))
            .map_err(|error| format!("Couldn't watch for signals: {error}"))?;
        if signal == signal_hook::consts::SIGINT || shutdown == Shutdown::Interrupt {
            signal_hook::flag::register(signal, Arc::clone(&interrupted))
                .map_err(|error| format!("Couldn't watch for signals: {error}"))?;
        }
    }
    Ok((stopping, interrupted))
}

/// Runs until SIGTERM or SIGINT, or after one job with `once`. Managed workers can drain
/// on SIGTERM. An interrupt stops the command and reports it so it can be retried.
pub fn start(config: &Config, once: bool) -> Result<(), String> {
    between::guard_memory();
    let (stopping, interrupted) = watch_signals(config.shutdown)?;
    let local = config
        .plugins_dir
        .as_deref()
        .map(plugins::discover)
        .transpose()?;
    warn_about(config, local.as_ref());
    let (api, ephemeral) = sign_in(config, local.as_ref().map(|h| h.code.as_slice()), &stopping)?;
    let (mut listed, mut have) = plugins_for(&api, config, local)?;
    let mut synced = std::time::Instant::now();
    let mut tried = None;
    if let Some(failed) = self_update(config, told(&api).as_ref(), &mut tried) {
        return Err(failed);
    }
    if let Some(settings) = for_cluster(&api, config, ephemeral)? {
        return serve_cluster(&api, config, settings, listed, have, tried, &stopping);
    }
    let lease = format!("{}?wait={LEASE_WAIT}", paths::LEASE);
    let mut failures = 0;
    let mut outcome = Ok(());
    let mut idle_since = std::time::Instant::now();
    // Its job's lease is renewed as a cluster's worker renews its many (ADR 0441).
    let done = Arc::new(AtomicBool::new(false));
    let renewals = Renewals::start(&api, &done);
    say::info("Waiting for jobs.", &[("server", &config.url)]);
    while !stopping.load(Ordering::SeqCst) {
        match api.post::<_, serde_json::Value>(&lease, &serde_json::json!({})) {
            Ok(Some(raw)) => {
                failures = 0;
                // A machine started for an environment's setup build leases that, and
                // nothing else (ADR 0075).
                let ended =
                    if raw.get("kind").and_then(serde_json::Value::as_str) == Some("SetupInput") {
                        job::setup::run(&api, config, &have, &interrupted, &raw)
                    } else {
                        job::run(&api, &renewals, config, &have, &interrupted, &raw)
                    };
                if ended == Ended::Unauthorized {
                    outcome = Err(revoked(config));
                    break;
                }
                if once || stopping.load(Ordering::SeqCst) {
                    break;
                }
                if let Some(stop) = ready_for_next(&api, config, &listed, &mut have) {
                    outcome = stop;
                    break;
                }
                idle_since = std::time::Instant::now();
            }
            Ok(None) => {
                failures = 0;
                if stopping.load(Ordering::SeqCst) || done_idling(&api, config, &listed, idle_since)
                {
                    break;
                }
                if synced.elapsed() >= RESYNC_EVERY {
                    synced = std::time::Instant::now();
                    if config.plugins_dir.is_none() && config.image.is_none() {
                        resync(&api, config, &mut listed, &mut have);
                    }
                    if let Some(failed) = self_update(config, told(&api).as_ref(), &mut tried) {
                        outcome = Err(failed);
                        break;
                    }
                }
            }
            // Too old for the server, or of another version of its protocol (ADR 0441).
            Err(Error::Refused {
                code, body, detail, ..
            }) if api::another_protocol(&code) => {
                let update = body
                    .get("update")
                    .and_then(|u| serde_json::from_value::<UpdateOut>(u.clone()).ok());
                tried = None;
                outcome = Err(self_update(config, update.as_ref(), &mut tried).unwrap_or(detail));
                break;
            }
            Err(Error::Unauthorized(_)) => {
                outcome = Err(revoked(config));
                break;
            }
            Err(error) => {
                failures += 1;
                let wait = api::backoff(failures);
                say::warn(
                    "Couldn't lease; trying again.",
                    &[("detail", &error), ("in_seconds", &wait.as_secs())],
                );
                pause(wait, &stopping);
            }
        }
    }
    done.store(true, Ordering::SeqCst);
    if ephemeral && outcome.is_ok() {
        match api.post::<_, serde_json::Value>(paths::DEREGISTER, &serde_json::json!({})) {
            Ok(_) => say::info("Deregistered.", &[]),
            Err(error) => say::warn("Couldn't deregister.", &[("detail", &error)]),
        }
    }
    say::info("Stopped.", &[]);
    outcome
}

/// Serves a Slurm cluster's jobs (ADR 0133), fetching newer plugin code and updating
/// itself while it holds none.
fn serve_cluster(
    api: &Api,
    config: &Config,
    settings: &slurm::Settings,
    mut listed: Vec<iki_protocol::AvailableOut>,
    have: plugins::Have,
    mut tried: Option<String>,
    interrupted: &Arc<AtomicBool>,
) -> Result<(), String> {
    let mut synced = std::time::Instant::now();
    let fetches = config.plugins_dir.is_none();
    let idle = |have: &mut plugins::Have| {
        if synced.elapsed() < RESYNC_EVERY {
            return None;
        }
        synced = std::time::Instant::now();
        if fetches {
            resync(api, config, &mut listed, have);
        }
        self_update(config, told(api).as_ref(), &mut tried).map(Err)
    };
    let served = slurm::serve(api, config, settings, have, interrupted, idle);
    say::info("Stopped.", &[]);
    served
}

/// The Slurm settings, when this worker is a Slurm cluster's (ADR 0133): its registration
/// says so, and it must be set up for it.
fn for_cluster<'a>(
    api: &Api,
    config: &'a Config,
    ephemeral: bool,
) -> Result<Option<&'a slurm::Settings>, String> {
    let me = api
        .get::<WorkerOut>(paths::ME)
        .map_err(|e| unreachable_or_revoked(config, &e))?;
    let cluster = me.map(|me| me.slurm_cluster).unwrap_or_default();
    match (&config.slurm, cluster.is_empty()) {
        (None, true) => Ok(None),
        (Some(_), true) => Err(
            "IKI_SLURM_WORK_DIR is set, but this worker isn't registered for a Slurm cluster. \
             A Compute admin can make a registration token for the cluster (Compute → \
             Workers)."
                .to_owned(),
        ),
        (None, false) => Err(format!(
            "This worker is registered for the {cluster} Slurm cluster: set \
             IKI_SLURM_WORK_DIR to a directory the cluster's compute nodes share."
        )),
        // Its jobs outlive it restarting, so it must keep its token to pick them up again.
        (Some(_), false) if ephemeral => Err(
            "A Slurm cluster's worker keeps its key across restarts: set \
             IKI_WORKER_STATE, or register it with iki-worker register."
                .to_owned(),
        ),
        (Some(settings), false) => {
            say::info("Submitting to a Slurm cluster.", &[("cluster", &cluster)]);
            Ok(Some(settings))
        }
    }
}

fn unreachable_or_revoked(config: &Config, error: &Error) -> String {
    match error {
        Error::Unauthorized(_) => revoked(config),
        error => format!("Couldn't fetch plugins from {}: {error}", config.url),
    }
}

fn revoked(config: &Config) -> String {
    if config.registration_token.is_some() {
        "The server no longer accepts this worker's token: a Compute admin revoked it. \
         Register again with a registration token."
            .to_owned()
    } else {
        format!(
            "The server no longer accepts this worker's token: a Compute admin revoked \
             it. Ask one for a registration token and run iki-worker register --url {} \
             --token-file registration.txt to register again.",
            config.url
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn saved_tokens_are_private_and_for_one_server() {
        let dir = std::env::temp_dir().join(format!("iki-worker-state-{}", std::process::id()));
        let path = dir.join("state").join("worker.json");
        let saved = Saved {
            url: "https://a.example".into(),
            id: "w".into(),
            federation: None,
            key: iki_worker_client::token::KeyLocation::File {
                pkcs8: "test".into(),
            },
            fingerprint: "test".into(),
            created: 0,
            replacement: None,
        };
        save(&path, &saved).unwrap();
        assert_eq!(load(&path, "https://a.example"), Some(saved));
        assert_eq!(load(&path, "https://b.example"), None);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(&path).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o600);
        }
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
