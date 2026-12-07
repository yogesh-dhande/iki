//! Ties the laptop together: where iki-personal keeps its files, the guest it runs, and
//! each command.

use std::io::{BufRead, Write};
use std::path::{Path, PathBuf};

use crate::cli::{Args, USAGE};
use crate::facts::{self, Facts};
use crate::guest::{Guest, LIMA_NAME, Lima, WSL_NAME, Wsl};
use crate::personal::{BackupOptions, InstallOptions, Owner, Personal, State};
use crate::plan::{self, Asked, Kind};
use crate::release::{self, Package};
use crate::runner::Runner;

/// Where iki-personal keeps the guest, its downloads and its record on this laptop.
pub fn home() -> Result<PathBuf, String> {
    if let Some(path) = std::env::var_os("IKI_PERSONAL_HOME") {
        return Ok(PathBuf::from(path));
    }
    if cfg!(windows) {
        std::env::var_os("LOCALAPPDATA")
            .map(|d| PathBuf::from(d).join("Iki"))
            .ok_or_else(|| "LOCALAPPDATA isn't set".to_owned())
    } else {
        std::env::var_os("HOME")
            .map(|h| PathBuf::from(h).join("Library/Application Support/Iki"))
            .ok_or_else(|| "HOME isn't set".to_owned())
    }
}

pub fn kind() -> Kind {
    if cfg!(windows) { Kind::Wsl } else { Kind::Lima }
}

fn lima_arch(arch: &str) -> &'static str {
    if arch == "arm64" { "aarch64" } else { "x86_64" }
}

/// Lima, from its pinned release, unpacked into iki-personal's own folder.
pub fn limactl(
    package: &Package,
    arch: &str,
    home: &Path,
    say: &mut dyn Write,
) -> Result<PathBuf, String> {
    let lima = &package.laptops.lima;
    let folder = home.join("lima").join(&lima.version);
    let limactl = folder.join("bin/limactl");
    if limactl.is_file() {
        return Ok(limactl);
    }
    let pin = lima
        .archives
        .get(arch)
        .ok_or_else(|| format!("this release pins no Lima for {arch} Macs"))?;
    let archive = release::fetch_pinned(pin, &home.join("downloads"), say)?;
    unpack(&archive, &folder)?;
    if !limactl.is_file() {
        return Err(format!("Lima {} has no bin/limactl", lima.version));
    }
    Ok(limactl)
}

/// Unpacks a verified archive. tar's `unpack_in` refuses any entry that would land outside.
fn unpack(archive: &Path, folder: &Path) -> Result<(), String> {
    let partial = folder.with_extension("partial");
    if partial.exists() {
        std::fs::remove_dir_all(&partial).map_err(|e| e.to_string())?;
    }
    std::fs::create_dir_all(&partial).map_err(|e| e.to_string())?;
    let file = std::fs::File::open(archive).map_err(|e| e.to_string())?;
    let mut tar = tar::Archive::new(flate2::read::GzDecoder::new(file));
    tar.set_preserve_permissions(true);
    for entry in tar
        .entries()
        .map_err(|e| format!("couldn't unpack Lima: {e}"))?
    {
        let mut entry = entry.map_err(|e| format!("couldn't unpack Lima: {e}"))?;
        if !entry
            .unpack_in(&partial)
            .map_err(|e| format!("couldn't unpack Lima: {e}"))?
        {
            return Err("Lima's archive has an entry outside its folder".to_owned());
        }
    }
    std::fs::rename(&partial, folder).map_err(|e| e.to_string())
}

/// The person's .wslconfig, which iki-personal reads and never writes.
fn wslconfig() -> Option<String> {
    let profile = std::env::var_os("USERPROFILE")?;
    std::fs::read_to_string(PathBuf::from(profile).join(".wslconfig")).ok()
}

pub fn facts(runner: &dyn Runner, home: &Path) -> Facts {
    if cfg!(windows) {
        facts::windows(runner, home, wslconfig().as_deref())
    } else if cfg!(target_os = "macos") {
        facts::mac(runner, home)
    } else {
        // Built for Linux only to test it: the preflight says to use the installer there.
        Facts {
            os: facts::Os::Other {
                name: std::env::consts::OS.to_owned(),
            },
            arch: std::env::consts::ARCH.to_owned(),
            translated: false,
            cpus: 0,
            memory: 0,
            virtualization: false,
            free_disk: 0,
            listeners: Vec::new(),
            wsl: None,
        }
    }
}

/// The release a command installs: an archive the person names, or this iki-personal's own.
fn package(args: &Args, home: &Path, out: &mut dyn Write) -> Result<Package, String> {
    match &args.archive {
        Some(archive) => release::local(archive, out),
        None => release::download_release(release::VERSION, &home.join("downloads"), out),
    }
}

fn operator() -> String {
    ["USER", "USERNAME"]
        .iter()
        .find_map(|k| std::env::var(k).ok())
        .filter(|u| crate::guest::safe(u))
        .unwrap_or_else(|| "laptop-user".to_owned())
}

fn ask(question: &str, out: &mut dyn Write) -> Result<String, String> {
    let _ = write!(out, "{question}: ");
    let _ = out.flush();
    let mut line = String::new();
    std::io::stdin()
        .lock()
        .read_line(&mut line)
        .map_err(|e| e.to_string())?;
    Ok(line.trim().to_owned())
}

fn report(checks: &[plan::Check], out: &mut dyn Write) -> bool {
    for check in checks {
        let _ = writeln!(
            out,
            "  {} {}: {}",
            if check.passed { "ok  " } else { "FAIL" },
            check.id,
            check.detail
        );
    }
    checks.iter().all(|c| c.passed)
}

struct Laptop<'a> {
    runner: &'a dyn Runner,
    home: PathBuf,
    facts: Facts,
}

impl Laptop<'_> {
    fn state(&self) -> Result<Option<State>, String> {
        State::load(&self.home.join("state.json"))
    }

    /// The guest, once its tools are here: Lima's comes from the release being installed,
    /// or the one installed before.
    fn guest(
        &self,
        package: Option<&Package>,
        out: &mut dyn Write,
    ) -> Result<Box<dyn Guest + '_>, String> {
        match kind() {
            Kind::Wsl => Ok(Box::new(Wsl {
                runner: self.runner,
                folder: self.home.join("wsl"),
                sleep: std::thread::sleep,
            })),
            Kind::Lima => {
                let limactl = match package {
                    Some(package) => limactl(package, &self.facts.arch, &self.home, out)?,
                    None => installed_limactl(&self.home)?,
                };
                Ok(Box::new(Lima {
                    runner: self.runner,
                    limactl,
                    home: self.home.join("lima-home"),
                    arch: lima_arch(&self.facts.arch),
                    sleep: std::thread::sleep,
                }))
            }
        }
    }

    fn checks(
        &self,
        args: &Args,
        laptops: &crate::release::Laptops,
        guest_exists: bool,
    ) -> Result<Vec<plan::Check>, String> {
        let installed = self.state()?.is_some();
        Ok(plan::checks(
            &self.facts,
            &Asked {
                kind: kind(),
                resources: args.resources,
                laptops,
                installed,
                guest_exists,
            },
        ))
    }
}

fn installed_limactl(home: &Path) -> Result<PathBuf, String> {
    let lima = home.join("lima");
    let mut found: Vec<PathBuf> = std::fs::read_dir(&lima)
        .map_err(|_| {
            "This computer has no Iki installed by iki-personal. Run iki-personal install."
                .to_owned()
        })?
        .filter_map(Result::ok)
        .map(|e| e.path().join("bin/limactl"))
        .filter(|p| p.is_file())
        .collect();
    found.sort();
    found
        .pop()
        .ok_or_else(|| "Iki's copy of Lima is missing. Run iki-personal install again.".to_owned())
}

/// Whether a guest of Iki's name exists, before Lima is installed or without asking it.
fn guest_exists(home: &Path, facts: &Facts) -> bool {
    match kind() {
        Kind::Wsl => facts
            .wsl
            .as_ref()
            .is_some_and(|w| w.distributions.iter().any(|d| d == WSL_NAME)),
        Kind::Lima => home.join("lima-home").join(LIMA_NAME).exists(),
    }
}

fn preflight(args: &Args, laptop: &Laptop<'_>, out: &mut dyn Write) -> Result<i32, String> {
    // The preflight downloads nothing: it checks against this build's own pins, or the
    // archive's when one is named.
    let (laptops, tag) = match &args.archive {
        Some(archive) => {
            let package = release::local(archive, out)?;
            (package.laptops, package.release.tag)
        }
        None => (release::embedded()?, format!("v{}", release::VERSION)),
    };
    let exists = guest_exists(&laptop.home, &laptop.facts);
    let checks = laptop.checks(args, &laptops, exists)?;
    let plan = plan::plan(kind(), args.resources, &laptops, &tag, None);
    if args.json {
        let report = serde_json::json!({
            "schema_version": 1,
            "ready": checks.iter().all(|c| c.passed),
            "checks": checks,
            "facts": laptop.facts,
            "plan": plan,
        });
        let _ = writeln!(
            out,
            "{}",
            serde_json::to_string_pretty(&report).map_err(|e| e.to_string())?
        );
        return Ok(i32::from(!checks.iter().all(|c| c.passed)));
    }
    let _ = writeln!(out, "Checking this computer for Iki {tag}:");
    let ready = report(&checks, out);
    let _ = writeln!(
        out,
        "\nInstall would make a {} guest listening only on this computer:",
        kind().name()
    );
    for listener in &plan.listeners {
        let _ = writeln!(out, "  {listener}");
    }
    let _ = writeln!(
        out,
        "with no folder of this computer shared, and {}.",
        plan.components.join(", ")
    );
    Ok(i32::from(!ready))
}

fn install(
    args: &Args,
    laptop: &Laptop<'_>,
    state_file: PathBuf,
    out: &mut dyn Write,
) -> Result<i32, String> {
    let package = package(args, &laptop.home, out)?;
    let exists = guest_exists(&laptop.home, &laptop.facts);
    let checks = laptop.checks(args, &package.laptops, exists)?;
    if !checks.iter().all(|c| c.passed) {
        let _ = writeln!(out, "This computer isn't ready for Iki:");
        report(&checks, out);
        return Ok(1);
    }
    let terminal = crate::personal::at_terminal();
    let name = match (&args.name, terminal) {
        (Some(name), _) => name.clone(),
        (None, true) => ask("Your name", out)?,
        (None, false) => return Err("Give your name with --name.".to_owned()),
    };
    let email = match (&args.email, terminal) {
        (Some(email), _) => email.clone(),
        (None, true) => ask("Your email address (it names you in Iki's records)", out)?,
        (None, false) => return Err("Give your email address with --email.".to_owned()),
    };
    let image_pin = {
        let guest = laptop.guest(Some(&package), out)?;
        guest.image(&package, &laptop.facts.arch)?.clone()
    };
    let image = if exists {
        PathBuf::new()
    } else {
        release::fetch_pinned(&image_pin, &laptop.home.join("downloads"), out)?
    };
    let guest = laptop.guest(Some(&package), out)?;
    let organization = args
        .organization
        .clone()
        .unwrap_or_else(|| format!("{name}'s Iki"));
    let mut personal = Personal {
        guest: guest.as_ref(),
        state_file,
        out,
        terminal,
        operator: operator(),
    };
    personal.install(
        &package,
        &image,
        &InstallOptions {
            owner: Owner {
                name,
                email,
                organization,
            },
            samples: args.samples,
            resources: args.resources,
            invitation_out: args.invitation_out.clone(),
            registry_mirrors: args.registry_mirrors.clone(),
            registry_ca: args.registry_ca.clone(),
        },
    )?;
    Ok(0)
}

fn uninstall(
    args: &Args,
    laptop: &Laptop<'_>,
    state_file: PathBuf,
    out: &mut dyn Write,
) -> Result<i32, String> {
    let guest = match laptop.guest(None, out) {
        Ok(guest) => guest,
        Err(_) if laptop.state()?.is_none() && !guest_exists(&laptop.home, &laptop.facts) => {
            let _ = writeln!(out, "No Iki installed by iki-personal on this computer.");
            return Ok(0);
        }
        Err(e) => return Err(e),
    };
    let mut personal = Personal {
        guest: guest.as_ref(),
        state_file,
        out,
        terminal: false,
        operator: operator(),
    };
    personal.uninstall(args.confirm_delete.as_deref(), &laptop.home)?;
    Ok(0)
}

pub fn run(args: &Args, runner: &dyn Runner, out: &mut dyn Write) -> Result<i32, String> {
    let command: Vec<&str> = args.command.iter().map(String::as_str).collect();
    match command.as_slice() {
        ["help"] => {
            let _ = writeln!(out, "{USAGE}");
            return Ok(0);
        }
        ["version"] => {
            let _ = writeln!(
                out,
                "iki-personal {} ({})",
                release::VERSION,
                if release::REPOSITORY.is_some() {
                    "release build"
                } else {
                    "built from source: can't check signatures"
                }
            );
            return Ok(0);
        }
        _ => {}
    }
    let home = home()?;
    std::fs::create_dir_all(&home)
        .map_err(|e| format!("couldn't create {}: {e}", home.display()))?;
    let laptop = Laptop {
        runner,
        facts: facts(runner, &home),
        home: home.clone(),
    };
    let state_file = home.join("state.json");
    match command.as_slice() {
        ["preflight"] => preflight(args, &laptop, out),
        ["install"] => install(args, &laptop, state_file, out),
        ["uninstall"] => uninstall(args, &laptop, state_file, out),
        other => {
            let package = match other {
                ["upgrade"] => Some(package(args, &home, out)?),
                _ => None,
            };
            let guest = laptop.guest(package.as_ref(), out)?;
            let terminal = crate::personal::at_terminal();
            let mut personal = Personal {
                guest: guest.as_ref(),
                state_file,
                out,
                terminal,
                operator: operator(),
            };
            match other {
                ["status"] => personal.status(args.json),
                ["start"] => personal.start().map(|()| 0),
                ["stop"] => personal.stop().map(|()| 0),
                ["restart"] => {
                    personal.stop()?;
                    personal.start().map(|()| 0)
                }
                ["upgrade"] => personal.upgrade(package.as_ref().ok_or("no package")?),
                ["owner-reset"] => personal
                    .owner_reset(args.invitation_out.as_deref())
                    .map(|()| 0),
                ["backup", "configure"] => personal.backup_configure(&BackupOptions {
                    folder: args.backup_folder.clone(),
                    target: args.backup_target.clone(),
                    credentials: args.backup_credentials.clone(),
                    recovery_kit_out: args
                        .recovery_kit_out
                        .clone()
                        .ok_or("Name a new file for the recovery kit with --recovery-kit-out.")?,
                    passthrough: args.backup_passthrough.clone(),
                }),
                ["backup", "run"] => personal.pass(&["backup", "run"]),
                ["backup", "status"] => personal.pass(if args.json {
                    &["backup", "status", "--json"]
                } else {
                    &["backup", "status"]
                }),
                ["restore-test"] => personal.pass(&["restore-test"]),
                ["samples", "load"] => personal.pass(&["samples", "load"]),
                _ => Err(format!(
                    "iki-personal has no command {:?}",
                    args.command.join(" ")
                )),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lima_unpacks_inside_its_own_folder_only() {
        let dir = crate::release::tests::tempdir();
        let archive = dir.join("lima.tar.gz");
        let file = std::fs::File::create(&archive).expect("archive");
        let mut tar = tar::Builder::new(flate2::write::GzEncoder::new(
            file,
            flate2::Compression::fast(),
        ));
        let mut header = tar::Header::new_gnu();
        header.set_size(3);
        header.set_mode(0o755);
        header.set_cksum();
        tar.append_data(&mut header, "bin/limactl", &b"#!\n"[..])
            .expect("entry");
        tar.into_inner().expect("gz").finish().expect("done");
        let folder = dir.join("lima/v2.3.0");
        std::fs::create_dir_all(folder.parent().expect("parent")).expect("dirs");
        unpack(&archive, &folder).expect("unpacked");
        assert!(folder.join("bin/limactl").is_file());
        assert_eq!(
            installed_limactl(&dir).expect("found"),
            folder.join("bin/limactl")
        );
        assert_eq!(lima_arch("arm64"), "aarch64");
        assert_eq!(lima_arch("amd64"), "x86_64");
    }
}
