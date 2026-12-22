//! iki-personal's commands. The guest's own installer (deploy/installer/install.py) does
//! the work inside the guest: these make the guest, hand it the verified package and the
//! person's private inputs on standard input, and bring back what's for the person.

use std::io::{IsTerminal, Write};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::guest::{BACKUP_MOUNT, Guest};
use crate::plan::{Kind, PORT, Resources};
use crate::release::Package;
use crate::runner::Mode;

/// Where iki-personal keeps the package in the guest.
pub const GUEST_HOME: &str = "/var/lib/iki-personal";
/// The guest's private inputs and outputs: root's alone, emptied after each command.
pub const GUEST_PRIVATE: &str = "/root/iki-setup";
const DATA_DIR: &str = "/var/lib/iki";
/// Readies a fresh guest for the installer: its first boot finished, and the few tools the
/// installer uses, from Ubuntu's signed archive if the image lacks them.
pub const PREPARE: &str = concat!(
    r#"#!/bin/sh
# Written by iki-personal (ADR 0376).
set -eu
if command -v cloud-init >/dev/null 2>&1; then cloud-init status --wait >/dev/null 2>&1 || true; fi
missing=""
for pair in nft:nftables ip:iproute2 python3:python3 getent:libc-bin tar:tar sha256sum:coreutils; do
  command -v "${pair%%:*}" >/dev/null 2>&1 || missing="$missing ${pair#*:}"
done
[ -x /usr/lib/systemd/systemd-socket-proxyd ] || missing="$missing systemd"
if [ -n "$missing" ]; then
  echo "Adding$missing from Ubuntu's archive ..."
  unset APT_CONFIG
  export DEBIAN_FRONTEND=noninteractive
  # Before Python is available, use the verifier shipped with the installer.
  daily_lock() (
"#,
    include_str!("../../../../deploy/installer/apt-lock.sh"),
    r#"
  )
  if ! lock=$(daily_lock); then
    echo "Automatic updates are not coordinated. Check Ubuntu's apt daily script and try again." >&2
    exit 1
  fi
  echo "Waiting up to 15 minutes for Ubuntu's automatic updates ..."
  exec 3>>"$lock"
  if ! flock -w 900 3; then
    owner=""
    for proc in /proc/[0-9]*; do
      if [ "$lock" -ef "$proc/fd/3" ] && grep -q 'FLOCK.*WRITE' "$proc/fdinfo/3" 2>/dev/null; then
        unit=$(sed -n 's|.*/\([^/]*\.service\)$|, \1|p' "$proc/cgroup" 2>/dev/null || true)
        owner=" (PID ${proc##*/}$unit)"
        break
      fi
    done
    echo "Ubuntu's daily lock $lock is still held$owner. Wait for the update to finish, then run the same command again." >&2
    exit 1
  fi
  if [ "$(daily_lock)" != "$lock" ] || ! [ "$lock" -ef /proc/self/fd/3 ]; then
    echo "Ubuntu's update lock changed. Run the same command again." >&2
    exit 1
  fi
  # The shell holds the lock for both calls. No package script inherits it.
  apt-get -o DPkg::Lock::Timeout=900 update -q 3>&-
  # shellcheck disable=SC2086
  apt-get -o DPkg::Lock::Timeout=900 install -y -q --no-install-recommends $missing 3>&-
fi
"#
);

/// What iki-personal records on the laptop: which guest and release, never anything
/// private. The guest's installer keeps the installation's own record.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct State {
    pub schema_version: u32,
    pub guest: Option<Kind>,
    /// The release the guest runs, or is being installed.
    pub version: String,
    /// The guest installer's installation ID, once the install completed.
    pub installation_id: Option<String>,
    pub resources: Option<Resources>,
    /// The laptop folder the guest's backups go to, if one was given.
    pub backup_folder: Option<String>,
}

impl State {
    pub fn load(path: &Path) -> Result<Option<State>, String> {
        match std::fs::read(path) {
            Ok(bytes) => serde_json::from_slice(&bytes)
                .map(Some)
                .map_err(|e| format!("{} is unreadable: {e}", path.display())),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(e) => Err(format!("couldn't read {}: {e}", path.display())),
        }
    }

    pub fn save(&self, path: &Path) -> Result<(), String> {
        let mut state = self.clone();
        state.schema_version = 1;
        let text = serde_json::to_vec_pretty(&state).map_err(|e| e.to_string())?;
        let partial = path.with_extension("partial");
        std::fs::write(&partial, text)
            .map_err(|e| format!("couldn't write {}: {e}", partial.display()))?;
        std::fs::rename(&partial, path).map_err(|e| e.to_string())
    }
}

/// The owner, as the guest's bootstrap file names them.
pub struct Owner {
    pub name: String,
    pub email: String,
    pub organization: String,
}

/// install's choices.
pub struct InstallOptions {
    pub owner: Owner,
    pub samples: Option<bool>,
    pub resources: Resources,
    pub invitation_out: Option<PathBuf>,
    pub registry_mirrors: Vec<String>,
    pub registry_ca: Option<PathBuf>,
}

/// backup configure's choices: a laptop folder, or a target the guest reaches itself.
pub struct BackupOptions {
    pub folder: Option<String>,
    pub target: Option<String>,
    pub credentials: Option<PathBuf>,
    pub recovery_kit_out: PathBuf,
    /// The rest, as the guest's installer takes them: `--backup-every 1h` and the like.
    pub passthrough: Vec<String>,
}

/// One person's Iki on this laptop.
pub struct Personal<'a> {
    pub guest: &'a dyn Guest,
    pub state_file: PathBuf,
    pub out: &'a mut dyn Write,
    /// Whether the person reads the output at a terminal, where a link may be shown.
    pub terminal: bool,
    /// The laptop user named in the guest's records.
    pub operator: String,
}

fn guest_ok(ran: &crate::runner::Ran, what: &str) -> Result<(), String> {
    if ran.ok() {
        Ok(())
    } else {
        Err(format!("{what} failed in the guest: {}", ran.why()))
    }
}

/// A new file only its owner reads, for a link or a recovery kit.
pub fn write_new_private(path: &Path, payload: &[u8]) -> Result<(), String> {
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let mut file = options
        .open(path)
        .map_err(|e| format!("couldn't create {} as a new file: {e}", path.display()))?;
    file.write_all(payload)
        .and_then(|()| file.sync_all())
        .map_err(|e| format!("couldn't write {}: {e}", path.display()))
}

/// A private input file: on macOS, readable by its owner alone.
fn read_private(path: &Path, what: &str) -> Result<Vec<u8>, String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let meta = std::fs::metadata(path).map_err(|e| format!("couldn't read the {what}: {e}"))?;
        if meta.mode() & 0o077 != 0 {
            return Err(format!(
                "Others can read the {what} {}: chmod 600 it first.",
                path.display()
            ));
        }
    }
    std::fs::read(path).map_err(|e| format!("couldn't read the {what}: {e}"))
}

impl Personal<'_> {
    fn say(&mut self, message: &str) {
        let _ = writeln!(self.out, "{message}");
        let _ = self.out.flush();
    }

    pub fn state(&self) -> Result<Option<State>, String> {
        State::load(&self.state_file)
    }

    fn installed(&self) -> Result<State, String> {
        match self.state()? {
            Some(state) if state.installation_id.is_some() => Ok(state),
            _ => Err(
                "This computer has no Iki installed by iki-personal. Run iki-personal install."
                    .to_owned(),
            ),
        }
    }

    fn installer(version: &str) -> String {
        format!("{GUEST_HOME}/iki-installer-{version}/install.py")
    }

    /// Runs the guest's installer as root, with the laptop's user named for its records.
    fn install_py(
        &self,
        version: &str,
        args: &[&str],
        mode: Mode,
    ) -> Result<crate::runner::Ran, String> {
        let operator = format!("IKI_INSTALLER_OPERATOR={}", self.operator);
        let installer = Self::installer(version);
        let mut command = vec![
            "env",
            operator.as_str(),
            "python3",
            "-IB",
            installer.as_str(),
        ];
        command.extend_from_slice(args);
        self.guest.exec(&command, None, mode)
    }

    /// Writes a file in the guest that only root reads: the installer refuses private
    /// inputs others could read.
    fn put(&self, path: &str, payload: Vec<u8>) -> Result<(), String> {
        let ran = self.guest.exec(
            &["install", "-m", "600", "/dev/stdin", path],
            Some(payload),
            Mode::Capture,
        )?;
        guest_ok(&ran, &format!("Writing {path}"))
    }

    /// Takes a file the guest wrote for the person, and removes it there.
    fn take(&self, path: &str) -> Result<Vec<u8>, String> {
        let ran = self.guest.exec(&["cat", path], None, Mode::Capture)?;
        guest_ok(&ran, &format!("Reading {path}"))?;
        let removed = self.guest.exec(&["rm", "-f", path], None, Mode::Capture)?;
        guest_ok(&removed, &format!("Removing {path}"))?;
        Ok(ran.stdout)
    }

    fn private_dir(&self) -> Result<(), String> {
        for dir in [GUEST_HOME, GUEST_PRIVATE] {
            let ran = self.guest.exec(
                &["install", "-d", "-m", "700", "-o", "root", dir],
                None,
                Mode::Capture,
            )?;
            guest_ok(&ran, &format!("Creating {dir}"))?;
        }
        Ok(())
    }

    fn prepare(&self) -> Result<(), String> {
        self.private_dir()?;
        let script = format!("{GUEST_HOME}/prepare.sh");
        self.put(&script, PREPARE.as_bytes().to_vec())?;
        let ran = self.guest.exec(&["sh", &script], None, Mode::Show)?;
        guest_ok(&ran, "Readying the guest")
    }

    /// The verified package, unpacked in the guest and checked against the laptop's hash.
    fn hand_over(&self, package: &Package) -> Result<(), String> {
        self.private_dir()?;
        let name = format!("{}.tar.gz", package.folder());
        let target = format!("{GUEST_HOME}/{name}");
        let bytes = std::fs::read(&package.archive)
            .map_err(|e| format!("couldn't read the archive: {e}"))?;
        self.put(&target, bytes)?;
        let sum = self
            .guest
            .exec(&["sha256sum", &target], None, Mode::Capture)?;
        guest_ok(&sum, "Checking the package")?;
        if sum.text().split_whitespace().next() != Some(package.sha256.as_str()) {
            return Err("The package changed on its way into the guest. Try again.".to_owned());
        }
        let unpacked = self.guest.exec(
            &["tar", "--no-same-owner", "-xzf", &target, "-C", GUEST_HOME],
            None,
            Mode::Capture,
        )?;
        guest_ok(&unpacked, "Unpacking the package")
    }

    fn show_link(&mut self, link: &[u8], target: Option<&Path>) -> Result<(), String> {
        let link = String::from_utf8_lossy(link).trim().to_owned();
        if !link.starts_with(&format!(
            "http://localhost:{PORT}/accounts/passkey/setup/#code="
        )) {
            return Err("The guest's enrolment link isn't for this computer's Iki.".to_owned());
        }
        if let Some(path) = target {
            write_new_private(path, format!("{link}\n").as_bytes())?;
            self.say(&format!(
                "Your one-time link to create your passkey is in {}. Open it in a browser on this \
                 computer within 30 minutes, then delete the file.",
                path.display()
            ));
        } else {
            self.say(&format!(
                "Open this one-time link in a browser on this computer to create your passkey. It \
                 works once, within 30 minutes. Don't share it:\n\n    {link}\n"
            ));
        }
        Ok(())
    }

    fn link_target<'p>(&self, target: Option<&'p Path>) -> Result<Option<&'p Path>, String> {
        match target {
            Some(path) if path.exists() => Err(format!(
                "{} exists: name a new file for the link.",
                path.display()
            )),
            Some(path) => Ok(Some(path)),
            None if self.terminal => Ok(None),
            None => Err(
                "The enrolment link is shown only at a terminal. When the output goes elsewhere, \
                 name a new private file for it with --invitation-out."
                    .to_owned(),
            ),
        }
    }

    /// Installs Iki in a new guest, or resumes an install that stopped.
    pub fn install(
        &mut self,
        package: &Package,
        image: &Path,
        options: &InstallOptions,
    ) -> Result<(), String> {
        let link_target = self.link_target(options.invitation_out.as_deref())?;
        let mut state = self.state()?.unwrap_or_default();
        if state.installation_id.is_some() && state.version != package.version {
            return Err(format!(
                "This computer runs Iki {}. To move to {}, run iki-personal upgrade.",
                state.version, package.version
            ));
        }
        if self.guest.exists()? {
            self.guest.up()?;
        } else {
            self.say("Creating Iki's Linux guest ...");
            self.guest.create(image, options.resources)?;
        }
        state.guest = Some(self.guest.kind());
        state.version.clone_from(&package.version);
        state.resources = Some(options.resources);
        state.save(&self.state_file)?;
        self.prepare()?;
        self.hand_over(package)?;
        let bootstrap = serde_json::json!({
            "profile": "personal",
            "organization_name": options.owner.organization,
            "admin_name": options.owner.name,
            "admin_email": options.owner.email,
        });
        self.put(
            &format!("{GUEST_PRIVATE}/bootstrap.json"),
            serde_json::to_vec(&bootstrap).map_err(|e| e.to_string())?,
        )?;
        let bootstrap_path = format!("{GUEST_PRIVATE}/bootstrap.json");
        let link_path = format!("{GUEST_PRIVATE}/enrolment.link");
        let mut args: Vec<String> = [
            "install",
            "--loopback",
            "--managed-guest",
            self.guest.kind().name(),
            "--data-dir",
            DATA_DIR,
            "--access",
            "personal",
            "--database",
            "bundled",
            "--object-store",
            "bundled",
            "--bootstrap-config",
            &bootstrap_path,
            "--invitation-out",
            &link_path,
        ]
        .iter()
        .map(|a| (*a).to_owned())
        .collect();
        args.push(
            if options.samples.unwrap_or(false) {
                "--samples"
            } else {
                "--no-samples"
            }
            .to_owned(),
        );
        for mirror in &options.registry_mirrors {
            args.extend(["--registry-mirror".to_owned(), mirror.clone()]);
        }
        if let Some(ca) = &options.registry_ca {
            let pem =
                std::fs::read(ca).map_err(|e| format!("couldn't read the registry CA: {e}"))?;
            let path = format!("{GUEST_PRIVATE}/registry-ca.pem");
            self.put(&path, pem)?;
            args.extend(["--registry-ca".to_owned(), path]);
        }
        let words: Vec<&str> = args.iter().map(String::as_str).collect();
        self.say("Installing Iki in the guest. This takes 10 to 30 minutes ...");
        let ran = self.install_py(&package.version, &words, Mode::Show)?;
        if !ran.ok() {
            return Err(
                "The install stopped in the guest (see above). Correct the cause and run the same \
                 command again: it resumes."
                    .to_owned(),
            );
        }
        let link = self.take(&link_path).ok();
        self.take(&bootstrap_path)?;
        state.installation_id = Some(self.installation_id(&package.version)?);
        state.save(&self.state_file)?;
        match link {
            Some(link) => self.show_link(&link, link_target)?,
            None => self.say(
                "Initial setup was already complete. For a new link, run iki-personal owner-reset.",
            ),
        }
        self.say(&format!(
            "Iki runs on this computer only, at http://localhost:{PORT}. Back it up before you \
             rely on it: iki-personal backup configure."
        ));
        Ok(())
    }

    fn installation_id(&self, version: &str) -> Result<String, String> {
        let ran = self.install_py(version, &["status", "--json"], Mode::Capture)?;
        guest_ok(&ran, "Reading the installation")?;
        let status: serde_json::Value = serde_json::from_slice(&ran.stdout)
            .map_err(|e| format!("the guest's status doesn't read: {e}"))?;
        status["installation_id"]
            .as_str()
            .map(str::to_owned)
            .ok_or_else(|| "the guest's status names no installation".to_owned())
    }

    /// Runs one of the guest installer's own commands, showing its output.
    pub fn pass(&mut self, args: &[&str]) -> Result<i32, String> {
        let state = self.installed()?;
        self.ensure_running()?;
        Ok(self.install_py(&state.version, args, Mode::Show)?.code)
    }

    fn ensure_running(&mut self) -> Result<(), String> {
        self.guest.up()
    }

    pub fn status(&mut self, json: bool) -> Result<i32, String> {
        let state = self.state()?;
        let running = self.guest.exists()? && self.guest.running()?;
        if json {
            let guest = if running {
                state
                    .as_ref()
                    .filter(|s| s.installation_id.is_some())
                    .and_then(|s| {
                        self.install_py(&s.version, &["status", "--json"], Mode::Capture)
                            .ok()
                    })
                    .and_then(|r| serde_json::from_slice::<serde_json::Value>(&r.stdout).ok())
            } else {
                None
            };
            let report = serde_json::json!({
                "schema_version": 1,
                "laptop": state,
                "guest_running": running,
                "origin": format!("http://localhost:{PORT}"),
                "installation": guest,
            });
            self.say(&serde_json::to_string_pretty(&report).map_err(|e| e.to_string())?);
            return Ok(0);
        }
        let Some(state) = state else {
            self.say("No Iki installed by iki-personal on this computer.");
            return Ok(1);
        };
        self.say(&format!(
            "Iki {} in a {} guest: {}",
            state.version,
            self.guest.kind().name(),
            if running {
                "running"
            } else {
                "stopped (iki-personal start)"
            }
        ));
        if let Some(folder) = &state.backup_folder {
            self.say(&format!(
                "Backups go to {folder}, the one folder the guest sees."
            ));
        }
        if running && state.installation_id.is_some() {
            return Ok(self
                .install_py(&state.version, &["status"], Mode::Show)?
                .code);
        }
        Ok(0)
    }

    pub fn start(&mut self) -> Result<(), String> {
        self.installed()?;
        self.guest.start()?;
        self.say(&format!(
            "Iki's guest is running. Iki answers at http://localhost:{PORT} once it's ready."
        ));
        Ok(())
    }

    /// Stops Iki: the guest powers itself off once a running backup or restore test
    /// finishes, then iki-personal makes sure it's down.
    pub fn stop(&mut self) -> Result<(), String> {
        let state = self.state()?;
        if !self.guest.exists()? || !self.guest.running()? {
            self.say("Iki's guest isn't running.");
            return Ok(());
        }
        if let Some(state) = state.filter(|s| s.installation_id.is_some()) {
            let ran = self.install_py(&state.version, &["stop"], Mode::Show)?;
            // The installer exits 1 or 2 when it refuses; a guest that powered off cuts the
            // session instead.
            if matches!(ran.code, 1 | 2) {
                return Err("The guest refused to stop (see above).".to_owned());
            }
        }
        self.guest.halt()?;
        self.say("Iki's guest is stopped.");
        Ok(())
    }

    /// A new one-time link for the owner, as the guest's owner-reset issues it.
    pub fn owner_reset(&mut self, target: Option<&Path>) -> Result<(), String> {
        let target = self.link_target(target)?;
        let state = self.installed()?;
        self.ensure_running()?;
        let path = format!("{GUEST_PRIVATE}/owner-reset.link");
        self.private_dir()?;
        let ran = self.install_py(
            &state.version,
            &["owner-reset", "--invitation-out", &path],
            Mode::Capture,
        )?;
        let said = String::from_utf8_lossy(&ran.stdout).into_owned();
        // Its own message, without the guest's file path, which is iki-personal's to handle.
        if let Some(first) = said
            .lines()
            .find(|l| !l.contains(GUEST_PRIVATE) && !l.trim().is_empty())
        {
            self.say(first.trim());
        }
        guest_ok(&ran, "owner-reset")?;
        let link = self.take(&path)?;
        self.show_link(&link, target)
    }

    pub fn backup_configure(&mut self, options: &BackupOptions) -> Result<i32, String> {
        let mut state = self.installed()?;
        if options.recovery_kit_out.exists() {
            return Err(format!(
                "{} exists: name a new file for the recovery kit.",
                options.recovery_kit_out.display()
            ));
        }
        let target = match (&options.folder, &options.target) {
            (Some(folder), None) => {
                self.give_folder(folder, &mut state)?;
                BACKUP_MOUNT.to_owned()
            }
            (None, Some(target)) if target.starts_with('/') => {
                return Err(format!(
                    "{target} would be inside the guest, on the same disk as Iki. Give a folder \
                     of this computer with --backup-folder, or a share or bucket."
                ));
            }
            (None, Some(target)) => target.clone(),
            _ => return Err("Give --backup-folder or --backup-target.".to_owned()),
        };
        self.ensure_running()?;
        self.private_dir()?;
        let kit = format!("{GUEST_PRIVATE}/recovery-kit.txt");
        let mut args = vec![
            "backup".to_owned(),
            "configure".to_owned(),
            "--backup-target".to_owned(),
            target,
            "--recovery-kit-out".to_owned(),
            kit.clone(),
        ];
        let credentials = format!("{GUEST_PRIVATE}/backup-credentials.json");
        if let Some(file) = &options.credentials {
            self.put(&credentials, read_private(file, "credentials file")?)?;
            args.extend(["--backup-credentials-file".to_owned(), credentials.clone()]);
        }
        args.extend(options.passthrough.iter().cloned());
        let words: Vec<&str> = args.iter().map(String::as_str).collect();
        let ran = self.install_py(&state.version, &words, Mode::Show);
        if options.credentials.is_some() {
            let _ = self
                .guest
                .exec(&["rm", "-f", &credentials], None, Mode::Capture);
        }
        let ran = ran?;
        if let Ok(bytes) = self.take(&kit) {
            write_new_private(&options.recovery_kit_out, &bytes)?;
            self.say(&format!(
                "The recovery kit is in {}. Move it to your password manager or safe, then delete \
                 the file: without it nobody can read the backups.",
                options.recovery_kit_out.display()
            ));
        }
        Ok(ran.code)
    }

    /// Gives the guest one folder of this computer's, and only it, for backups.
    fn give_folder(&mut self, folder: &str, state: &mut State) -> Result<(), String> {
        let path = Path::new(folder);
        if !(path.is_absolute() || folder.contains(":\\")) || !path.is_dir() {
            return Err(format!(
                "{folder} isn't an existing folder: give its full path."
            ));
        }
        if state.backup_folder.as_deref() == Some(folder) {
            return Ok(());
        }
        if state.backup_folder.is_some() {
            return Err(format!(
                "Backups already go to {}. Removing the guest's folder isn't automatic yet: keep it.",
                state.backup_folder.as_deref().unwrap_or_default()
            ));
        }
        self.say(&format!(
            "Giving Iki's guest {folder}, for its encrypted backups only ..."
        ));
        match self.guest.kind() {
            Kind::Lima => {
                // Lima mounts a folder from the guest's next start.
                self.stop()?;
                self.guest.mount_backups(folder)?;
                self.guest.start()?;
            }
            Kind::Wsl => {
                self.ensure_running()?;
                self.guest.mount_backups(folder)?;
                let ran = self.install_py(&state.version, &["mount-backups"], Mode::Show)?;
                guest_ok(&ran, "Mounting the backup folder")?;
            }
        }
        state.backup_folder = Some(folder.to_owned());
        state.save(&self.state_file)
    }

    /// Moves the guest to the next release, from the guest's verified recovery point.
    pub fn upgrade(&mut self, package: &Package) -> Result<i32, String> {
        let mut state = self.installed()?;
        if state.version == package.version {
            self.say(&format!(
                "This computer already runs Iki {}.",
                package.version
            ));
            return Ok(0);
        }
        self.ensure_running()?;
        self.hand_over(package)?;
        let ran = self.install_py(&package.version, &["upgrade"], Mode::Show)?;
        if ran.ok() {
            state.version.clone_from(&package.version);
            state.save(&self.state_file)?;
        }
        Ok(ran.code)
    }

    /// Removes the guest and everything in it. Backups in a folder of this computer stay.
    pub fn uninstall(&mut self, confirmed: Option<&str>, home: &Path) -> Result<(), String> {
        let state = self.state()?.unwrap_or_default();
        let id = state
            .installation_id
            .clone()
            .unwrap_or_else(|| "iki".to_owned());
        if confirmed != Some(id.as_str()) {
            return Err(format!(
                "Uninstalling deletes Iki's guest and every record in it. Backups stay where they \
                 are{}. To go ahead, run: iki-personal uninstall --confirm-delete {id}",
                state
                    .backup_folder
                    .as_deref()
                    .map(|f| format!(" ({f})"))
                    .unwrap_or_default()
            ));
        }
        if self.guest.exists()? {
            if state.installation_id.is_some() && self.guest.running()? {
                let _ = self.install_py(&state.version, &["backup", "status"], Mode::Show);
            }
            self.guest.delete()?;
        }
        for name in ["state.json", "lima-home", "lima", "wsl", "downloads"] {
            let path = home.join(name);
            if path.is_dir() {
                std::fs::remove_dir_all(&path)
                    .map_err(|e| format!("couldn't remove {}: {e}", path.display()))?;
            } else if path.exists() {
                std::fs::remove_file(&path)
                    .map_err(|e| format!("couldn't remove {}: {e}", path.display()))?;
            }
        }
        self.say("Iki's guest and its records are gone from this computer.");
        Ok(())
    }
}

/// Whether standard output is a terminal a person reads.
pub fn at_terminal() -> bool {
    std::io::stdout().is_terminal()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::guest::{Lima, Wsl};
    use crate::runner::fake::Fake;

    const LINK: &str = "http://localhost:8460/accounts/passkey/setup/#code=abcDEF123";

    fn owner() -> InstallOptions {
        InstallOptions {
            owner: Owner {
                name: "Priya Raman".into(),
                email: "priya.raman@example.org".into(),
                organization: "Raman lab notebook".into(),
            },
            samples: Some(true),
            resources: Resources::default(),
            invitation_out: None,
            registry_mirrors: Vec::new(),
            registry_ca: None,
        }
    }

    fn package(dir: &Path) -> Package {
        crate::release::local(
            &crate::release::tests::archive(dir, "0.4.0"),
            &mut Vec::new(),
        )
        .expect("package")
    }

    fn guest_answers(fake: &Fake, sum: &str) {
        fake.answer("--list --running", 0, "Iki\n")
            .answer("is-system-running", 0, "running\n")
            .answer("--list --quiet", 0, "Iki\n")
            .answer("sha256sum", 0, &format!("{sum}  /var/lib/iki-personal/x\n"))
            .answer(
                "cat /root/iki-setup/enrolment.link",
                0,
                &format!("{LINK}\n"),
            )
            .answer("status --json", 0, "{\"installation_id\": \"inst-1\"}");
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn the_bootstrap_holds_the_daily_lock_across_both_package_commands() {
        use std::os::unix::fs::{PermissionsExt, symlink};

        let dir = crate::release::tests::tempdir();
        // A minimal guest with no Python. Real sh and flock, fixture package commands.
        for name in ["sed", "flock"] {
            symlink(format!("/usr/bin/{name}"), dir.join(name)).expect("tool");
        }
        let tool = |name: &str, body: &str| {
            let path = dir.join(name);
            std::fs::write(&path, format!("#!/bin/sh\nset -eu\n{body}\n")).expect("script");
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o700)).expect("mode");
        };
        tool("apt-config", r#"echo "StateDir='$PWD/'""#);
        tool(
            "apt-get",
            r#"
            if flock -n daily_lock /bin/true; then exit 41; fi
            test ! -e /proc/self/fd/3
            echo "$*" >> calls
        "#,
        );
        let run = || {
            std::process::Command::new("/bin/sh")
                .env("PATH", &dir)
                .current_dir(&dir)
                .arg("-c")
                .arg(PREPARE.replace("/usr/lib/apt/apt.systemd.daily", "daily"))
                .output()
                .expect("bootstrap")
        };
        let daily = dir.join("daily");
        std::fs::write(&daily, "exit 0").expect("unknown protocol");
        assert!(!run().status.success());
        assert!(!dir.join("calls").exists());
        std::fs::write(
            &daily,
            include_str!("../../../../scripts/ci/tests/fixtures/apt-2.8-daily.txt"),
        )
        .expect("Ubuntu fixture");
        let result = run();
        assert!(result.status.success(), "{result:?}");
        let calls = std::fs::read_to_string(dir.join("calls")).expect("packages");
        let lines: Vec<_> = calls.lines().collect();
        assert_eq!(lines.len(), 2);
        assert_eq!(lines[0], "-o DPkg::Lock::Timeout=900 update -q");
        assert!(lines[1].starts_with("-o DPkg::Lock::Timeout=900 install -y -q"));
        assert!(lines[1].contains(" python3 "));
    }

    #[test]
    fn wsl_activates_the_mount_through_the_installed_guest_before_remembering_it() {
        let dir = crate::release::tests::tempdir();
        let folder = dir.join(if cfg!(windows) {
            "Backups"
        } else {
            r"D:\Backups"
        });
        std::fs::create_dir(&folder).expect("folder");
        let fake = Fake::new();
        guest_answers(&fake, "sum");
        fake.answer("install.py mount-backups", 1, "failed");
        let wsl = Wsl {
            runner: &fake,
            folder: dir.join("wsl"),
            sleep: |_| {},
        };
        let mut out = Vec::new();
        let mut personal = Personal {
            guest: &wsl,
            state_file: dir.join("state.json"),
            out: &mut out,
            terminal: true,
            operator: "priya".into(),
        };
        let mut state = State {
            version: "0.4.0".into(),
            ..State::default()
        };
        assert!(
            personal
                .give_folder(&folder.display().to_string(), &mut state)
                .is_err()
        );
        assert!(state.backup_folder.is_none());
        let commands = fake.commands();
        let write = commands
            .iter()
            .position(|c| c.contains("/etc/systemd/system/mnt-backups.mount"))
            .expect("unit");
        assert!(commands[write + 1].ends_with(
            "python3 -IB /var/lib/iki-personal/iki-installer-0.4.0/install.py mount-backups"
        ));
    }

    #[test]
    fn install_hands_the_guest_the_package_and_the_owner_on_stdin_only() {
        let dir = crate::release::tests::tempdir();
        let package = package(&dir);
        let fake = Fake::new();
        guest_answers(&fake, &package.sha256);
        let wsl = Wsl {
            runner: &fake,
            folder: dir.join("wsl"),
            sleep: |_| {},
        };
        let mut out = Vec::new();
        let mut personal = Personal {
            guest: &wsl,
            state_file: dir.join("state.json"),
            out: &mut out,
            terminal: true,
            operator: "priya".into(),
        };
        personal
            .install(&package, Path::new("unused"), &owner())
            .expect("installed");
        let said = String::from_utf8_lossy(&out).into_owned();
        assert!(said.contains(LINK), "{said}");
        let ran = fake.ran.borrow();
        // The owner's name and email only ever travel as input, never in a command line.
        for cmd in ran.iter() {
            assert!(!cmd.display().contains("Priya") && !cmd.display().contains("example.org"));
            assert!(!cmd.display().contains("code="));
        }
        let prepare = ran
            .iter()
            .find(|c| {
                c.display()
                    .ends_with("install -m 600 /dev/stdin /var/lib/iki-personal/prepare.sh")
            })
            .expect("preparation script");
        assert_eq!(prepare.stdin.as_deref(), Some(PREPARE.as_bytes()));
        assert!(
            ran.iter()
                .any(|c| c.display().ends_with("sh /var/lib/iki-personal/prepare.sh"))
        );
        let bootstrap = ran
            .iter()
            .find(|c| {
                c.display()
                    .ends_with("install -m 600 /dev/stdin /root/iki-setup/bootstrap.json")
            })
            .expect("bootstrap written");
        let given: serde_json::Value =
            serde_json::from_slice(bootstrap.stdin.as_deref().expect("input")).expect("json");
        assert_eq!(given["admin_email"], "priya.raman@example.org");
        assert_eq!(given["profile"], "personal");
        let install = ran
            .iter()
            .find(|c| c.display().contains("install.py install"))
            .expect("guest install")
            .display();
        assert!(
            install.contains(
                "--exec env IKI_INSTALLER_OPERATOR=priya python3 -IB \
             /var/lib/iki-personal/iki-installer-0.4.0/install.py install --loopback \
             --managed-guest wsl --data-dir /var/lib/iki --access personal --database bundled \
             --object-store bundled --bootstrap-config /root/iki-setup/bootstrap.json \
             --invitation-out /root/iki-setup/enrolment.link --samples"
            ),
            "{install}"
        );
        // The link and the bootstrap leave the guest once read.
        let commands: Vec<String> = ran.iter().map(crate::runner::Cmd::display).collect();
        assert!(
            commands
                .iter()
                .any(|c| c.ends_with("rm -f /root/iki-setup/enrolment.link"))
        );
        assert!(
            commands
                .iter()
                .any(|c| c.ends_with("rm -f /root/iki-setup/bootstrap.json"))
        );
        drop(ran);
        let state = State::load(&dir.join("state.json"))
            .expect("state")
            .expect("saved");
        assert_eq!(state.installation_id.as_deref(), Some("inst-1"));
        assert_eq!(state.guest, Some(Kind::Wsl));
        let text = std::fs::read_to_string(dir.join("state.json")).expect("state");
        assert!(!text.contains("Priya") && !text.contains("code="));
    }

    #[test]
    fn without_a_terminal_the_link_goes_only_to_a_new_private_file() {
        let dir = crate::release::tests::tempdir();
        let package = package(&dir);
        let fake = Fake::new();
        guest_answers(&fake, &package.sha256);
        let lima = Lima {
            runner: &fake,
            limactl: "limactl".into(),
            home: dir.join("lima-home"),
            arch: "aarch64",
            sleep: |_| {},
        };
        fake.answer(
            "list --json",
            0,
            "{\"name\":\"iki\",\"status\":\"Running\"}\n",
        );
        let mut out = Vec::new();
        let mut personal = Personal {
            guest: &lima,
            state_file: dir.join("state.json"),
            out: &mut out,
            terminal: false,
            operator: "priya".into(),
        };
        let refused = personal
            .install(&package, Path::new("unused"), &owner())
            .unwrap_err();
        assert!(refused.contains("--invitation-out"));
        assert!(
            fake.ran.borrow().is_empty(),
            "refused before touching the guest"
        );
        let file = dir.join("link.txt");
        let options = InstallOptions {
            invitation_out: Some(file.clone()),
            ..owner()
        };
        personal
            .install(&package, Path::new("unused"), &options)
            .expect("installed");
        assert_eq!(
            std::fs::read_to_string(&file).expect("link"),
            format!("{LINK}\n")
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                std::fs::metadata(&file).expect("meta").permissions().mode() & 0o777,
                0o600
            );
        }
        assert!(!String::from_utf8_lossy(&out).contains("code="));
    }

    #[test]
    fn a_package_that_changes_on_its_way_in_is_refused() {
        let dir = crate::release::tests::tempdir();
        let package = package(&dir);
        let fake = Fake::new();
        guest_answers(&fake, &"0".repeat(64));
        let wsl = Wsl {
            runner: &fake,
            folder: dir.join("wsl"),
            sleep: |_| {},
        };
        let mut out = Vec::new();
        let mut personal = Personal {
            guest: &wsl,
            state_file: dir.join("s.json"),
            out: &mut out,
            terminal: true,
            operator: "p".into(),
        };
        let refused = personal
            .install(&package, Path::new("unused"), &owner())
            .unwrap_err();
        assert!(refused.contains("changed on its way"));
        assert!(
            !fake
                .commands()
                .iter()
                .any(|c| c.contains("install.py install"))
        );
    }

    #[test]
    fn stop_lets_the_guest_power_itself_off_and_reports_a_refusal() {
        let dir = crate::release::tests::tempdir();
        State {
            guest: Some(Kind::Wsl),
            version: "0.4.0".into(),
            installation_id: Some("i".into()),
            ..State::default()
        }
        .save(&dir.join("state.json"))
        .expect("state");
        let fake = Fake::new();
        fake.answer("--list --quiet", 0, "Iki\n")
            .answer("--list --running", 0, "Iki\n")
            .answer("install.py stop", 255, "");
        let wsl = Wsl {
            runner: &fake,
            folder: dir.join("wsl"),
            sleep: |_| {},
        };
        let mut out = Vec::new();
        let mut personal = Personal {
            guest: &wsl,
            state_file: dir.join("state.json"),
            out: &mut out,
            terminal: true,
            operator: "p".into(),
        };
        personal.stop().expect("stopped");
        let commands = fake.commands();
        let stop = commands
            .iter()
            .position(|c| c.contains("install.py stop"))
            .expect("asked the guest");
        // Still listed as running, so after waiting iki-personal ends WSL's session.
        assert!(
            commands[stop..]
                .iter()
                .any(|c| c.ends_with("--terminate Iki"))
        );
        let refusing = Fake::new();
        refusing
            .answer("--list --quiet", 0, "Iki\n")
            .answer("--list --running", 0, "Iki\n")
            .answer("install.py stop", 1, "");
        let wsl = Wsl {
            runner: &refusing,
            folder: dir.join("wsl"),
            sleep: |_| {},
        };
        let mut personal = Personal {
            guest: &wsl,
            state_file: dir.join("state.json"),
            out: &mut out,
            terminal: true,
            operator: "p".into(),
        };
        assert!(personal.stop().unwrap_err().contains("refused"));
        assert!(
            !refusing
                .commands()
                .iter()
                .any(|c| c.contains("--terminate"))
        );
    }

    #[test]
    fn uninstall_needs_the_installation_named_and_keeps_backups() {
        let dir = crate::release::tests::tempdir();
        State {
            guest: Some(Kind::Wsl),
            version: "0.4.0".into(),
            installation_id: Some("inst-1".into()),
            backup_folder: Some("D:\\Backups\\Iki".into()),
            ..State::default()
        }
        .save(&dir.join("state.json"))
        .expect("state");
        let fake = Fake::new();
        fake.answer("--list --quiet", 0, "Iki\n");
        let wsl = Wsl {
            runner: &fake,
            folder: dir.join("wsl"),
            sleep: |_| {},
        };
        let mut out = Vec::new();
        let mut personal = Personal {
            guest: &wsl,
            state_file: dir.join("state.json"),
            out: &mut out,
            terminal: true,
            operator: "p".into(),
        };
        let asked = personal.uninstall(None, &dir).unwrap_err();
        assert!(asked.contains("--confirm-delete inst-1") && asked.contains("D:\\Backups\\Iki"));
        assert!(personal.uninstall(Some("inst-2"), &dir).is_err());
        assert!(fake.commands().iter().all(|c| !c.contains("--unregister")));
        personal.uninstall(Some("inst-1"), &dir).expect("removed");
        assert!(
            fake.commands()
                .iter()
                .any(|c| c.ends_with("--unregister Iki"))
        );
        assert!(!dir.join("state.json").exists());
    }

    #[test]
    fn backups_take_one_laptop_folder_or_a_target_off_the_guest() {
        let dir = crate::release::tests::tempdir();
        State {
            guest: Some(Kind::Lima),
            version: "0.4.0".into(),
            installation_id: Some("i".into()),
            ..State::default()
        }
        .save(&dir.join("state.json"))
        .expect("state");
        let fake = Fake::new();
        fake.answer(
            "list --json",
            0,
            "{\"name\":\"iki\",\"status\":\"Running\"}\n",
        )
        .answer("cat /root/iki-setup/recovery-kit.txt", 0, "kit\n");
        let lima = Lima {
            runner: &fake,
            limactl: "limactl".into(),
            home: dir.join("lima-home"),
            arch: "aarch64",
            sleep: |_| {},
        };
        let mut out = Vec::new();
        let mut personal = Personal {
            guest: &lima,
            state_file: dir.join("state.json"),
            out: &mut out,
            terminal: true,
            operator: "p".into(),
        };
        let inside = BackupOptions {
            folder: None,
            target: Some("/srv/backups".into()),
            credentials: None,
            recovery_kit_out: dir.join("kit.txt"),
            passthrough: Vec::new(),
        };
        assert!(
            personal
                .backup_configure(&inside)
                .unwrap_err()
                .contains("inside the guest")
        );
        let folder = dir.join("Backups");
        std::fs::create_dir(&folder).expect("folder");
        let given = BackupOptions {
            folder: Some(folder.display().to_string()),
            target: None,
            ..inside
        };
        assert_eq!(personal.backup_configure(&given).expect("configured"), 0);
        let commands = fake.commands();
        // Lima mounts the folder from the guest's next start: stop, give it, start.
        let stop = commands
            .iter()
            .position(|c| c.contains("install.py stop"))
            .expect("stopped");
        let edit = commands
            .iter()
            .position(|c| c.contains("edit --tty=false --set .mounts"))
            .expect("mounted");
        let start = commands
            .iter()
            .position(|c| c.contains("start --tty=false iki"))
            .expect("started");
        assert!(stop < edit && edit < start);
        assert!(commands.iter().any(|c| c.contains("backup configure --backup-target /mnt/backups --recovery-kit-out /root/iki-setup/recovery-kit.txt")));
        assert_eq!(
            std::fs::read_to_string(dir.join("kit.txt")).expect("kit"),
            "kit\n"
        );
        let state = State::load(&dir.join("state.json"))
            .expect("read")
            .expect("state");
        assert_eq!(
            state.backup_folder.as_deref(),
            Some(folder.display().to_string().as_str())
        );
    }
}
