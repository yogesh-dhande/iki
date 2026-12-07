//! The Linux guest Iki runs in: a Lima VM on macOS, a WSL 2 distribution on Windows. Both
//! answer the same [`Guest`] questions, so iki-personal's commands are the same on both.

use std::path::{Path, PathBuf};

use crate::facts::wsl_cmd;
use crate::plan::{Kind, PORT, Resources};
use crate::release::Package;
use crate::runner::{Cmd, Mode, Ran, Runner};

/// The guest's name, in Lima and in WSL.
pub const LIMA_NAME: &str = "iki";
pub const WSL_NAME: &str = "Iki";
/// Where a host folder for backups appears in the guest, and nothing else of the host.
pub const BACKUP_MOUNT: &str = "/mnt/backups";

/// Arguments that pass through a guest's shell unchanged. Anything else (a name, an
/// email, a key) travels on standard input instead.
pub fn safe(argument: &str) -> bool {
    !argument.is_empty()
        && argument.len() <= 512
        && argument
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_./:=@,+-%".contains(&b))
}

/// The guest, whichever it is.
pub trait Guest {
    fn kind(&self) -> Kind;
    /// Whether the guest exists at all.
    fn exists(&self) -> Result<bool, String>;
    fn running(&self) -> Result<bool, String>;
    /// Creates and starts the guest from its pinned image.
    fn create(
        &self,
        image: &Path,
        resources: Resources,
        backup: Option<&str>,
    ) -> Result<(), String>;
    fn start(&self) -> Result<(), String>;
    /// Makes sure the guest runs, and keeps running after this command ends.
    fn up(&self) -> Result<(), String> {
        if self.running()? {
            Ok(())
        } else {
            self.start()
        }
    }
    /// Makes sure the guest is down, after it powered itself off.
    fn halt(&self) -> Result<(), String>;
    fn delete(&self) -> Result<(), String>;
    /// Gives the guest one folder of the laptop's, for backups, at [`BACKUP_MOUNT`].
    fn mount_backups(&self, folder: &str) -> Result<(), String>;
    /// Runs `argv` in the guest as root.
    fn exec(&self, argv: &[&str], stdin: Option<Vec<u8>>, mode: Mode) -> Result<Ran, String>;
    /// The pinned image this guest boots.
    fn image<'a>(
        &self,
        package: &'a Package,
        arch: &str,
    ) -> Result<&'a crate::release::Pinned, String>;
}

fn checked(ran: Result<Ran, String>, what: &str) -> Result<Ran, String> {
    let ran = ran?;
    if ran.ok() {
        Ok(ran)
    } else {
        Err(format!("{what} failed: {}", ran.why()))
    }
}

// --- Lima ---------------------------------------------------------------------------------

/// A Lima VM under iki-personal's own `LIMA_HOME`: the person's other Lima VMs are untouched.
pub struct Lima<'a> {
    pub runner: &'a dyn Runner,
    pub limactl: PathBuf,
    pub home: PathBuf,
    /// The guest's architecture, as Lima names it.
    pub arch: &'static str,
    pub sleep: fn(std::time::Duration),
}

/// The guest's Lima template, as JSON (which is YAML too). Nothing of the Mac is mounted
/// but a folder given for backups; only Iki's two ports are forwarded, to the Mac's
/// loopback; no containerd, agent forwarding or host SSH keys.
pub fn lima_template(
    image: &Path,
    digest: &str,
    arch: &str,
    resources: Resources,
    backup: Option<&str>,
) -> serde_json::Value {
    let forward = |port: u16| {
        serde_json::json!({
            "guestIP": "127.0.0.1",
            "guestPort": port,
            "hostIP": "127.0.0.1",
            "hostPort": port,
            "proto": "tcp",
        })
    };
    serde_json::json!({
        "vmType": "vz",
        "os": "Linux",
        "arch": arch,
        "images": [{
            "location": image.display().to_string(),
            "arch": arch,
            "digest": format!("sha256:{digest}"),
        }],
        "cpus": resources.cpus,
        "memory": format!("{}GiB", resources.memory_gib),
        "disk": format!("{}GiB", resources.disk_gib),
        "mounts": lima_mounts(backup),
        "mountType": "virtiofs",
        "containerd": {"system": false, "user": false},
        "ssh": {
            "loadDotSSHPubKeys": false,
            "forwardAgent": false,
            "forwardX11": false,
            "forwardX11Trusted": false,
        },
        "networks": [],
        "upgradePackages": false,
        "portForwards": [
            forward(PORT),
            forward(PORT + 1),
            // Lima would forward every other port the guest listens on: none of them.
            {"guestIP": "0.0.0.0", "guestIPMustBeZero": false, "guestPortRange": [1, 65535],
             "proto": "any", "ignore": true},
        ],
    })
}

fn lima_mounts(backup: Option<&str>) -> serde_json::Value {
    backup.map_or_else(
        || serde_json::json!([]),
        |folder| serde_json::json!([{ "location": folder, "mountPoint": BACKUP_MOUNT, "writable": true }]),
    )
}

impl Lima<'_> {
    fn cmd(&self, args: &[&str]) -> Cmd {
        Cmd::new(self.limactl.display().to_string(), args)
            .env("LIMA_HOME", self.home.display().to_string())
    }

    fn status(&self) -> Result<Option<String>, String> {
        let ran = self.runner.run(&self.cmd(&["list", "--json"]))?;
        if !ran.ok() {
            return Err(format!("limactl list failed: {}", ran.why()));
        }
        Ok(ran.text().lines().find_map(|line| {
            let row: serde_json::Value = serde_json::from_str(line).ok()?;
            (row["name"] == LIMA_NAME)
                .then(|| row["status"].as_str().unwrap_or_default().to_owned())
        }))
    }
}

impl Guest for Lima<'_> {
    fn kind(&self) -> Kind {
        Kind::Lima
    }

    fn exists(&self) -> Result<bool, String> {
        Ok(self.status()?.is_some())
    }

    fn running(&self) -> Result<bool, String> {
        Ok(self.status()?.as_deref() == Some("Running"))
    }

    fn create(
        &self,
        image: &Path,
        resources: Resources,
        backup: Option<&str>,
    ) -> Result<(), String> {
        let digest = crate::release::sha256_file(image)?;
        let template = lima_template(image, &digest, self.arch, resources, backup);
        std::fs::create_dir_all(&self.home).map_err(|e| e.to_string())?;
        let file = self.home.join("iki-template.yaml");
        let text = serde_json::to_string_pretty(&template).map_err(|e| e.to_string())?;
        std::fs::write(&file, text)
            .map_err(|e| format!("couldn't write {}: {e}", file.display()))?;
        checked(
            self.runner.run(
                &self
                    .cmd(&["create", "--tty=false", &format!("--name={LIMA_NAME}")])
                    .arg(file.display().to_string()),
            ),
            "Creating the guest",
        )?;
        self.start()
    }

    fn start(&self) -> Result<(), String> {
        checked(
            self.runner
                .run(&self.cmd(&["start", "--tty=false", LIMA_NAME]).show()),
            "Starting the guest",
        )
        .map(drop)
    }

    fn halt(&self) -> Result<(), String> {
        for _ in 0..60 {
            if !self.running()? {
                return Ok(());
            }
            (self.sleep)(std::time::Duration::from_secs(5));
        }
        checked(
            self.runner.run(&self.cmd(&["stop", LIMA_NAME])),
            "Stopping the guest",
        )
        .map(drop)
    }

    fn delete(&self) -> Result<(), String> {
        checked(
            self.runner
                .run(&self.cmd(&["delete", "--force", LIMA_NAME])),
            "Removing the guest",
        )
        .map(drop)
    }

    fn mount_backups(&self, folder: &str) -> Result<(), String> {
        let mounts = lima_mounts(Some(folder)).to_string();
        checked(
            self.runner.run(
                &self
                    .cmd(&["edit", "--tty=false", "--set"])
                    .arg(format!(".mounts = {mounts}"))
                    .arg(LIMA_NAME),
            ),
            "Giving the guest the backup folder",
        )
        .map(drop)
    }

    fn exec(&self, argv: &[&str], stdin: Option<Vec<u8>>, mode: Mode) -> Result<Ran, String> {
        if let Some(bad) = argv.iter().find(|a| !safe(a)) {
            return Err(format!("{bad:?} can't be passed to the guest's shell"));
        }
        let mut cmd = self
            .cmd(&["shell", "--workdir", "/", LIMA_NAME, "--", "sudo"])
            .args(argv.iter().copied());
        cmd.mode = mode;
        cmd.stdin = stdin;
        self.runner.run(&cmd)
    }

    fn image<'p>(
        &self,
        package: &'p Package,
        arch: &str,
    ) -> Result<&'p crate::release::Pinned, String> {
        package
            .laptops
            .ubuntu_cloud_image
            .images
            .get(arch)
            .ok_or_else(|| format!("this release pins no Ubuntu image for {arch} Macs"))
    }
}

// --- WSL ----------------------------------------------------------------------------------

/// The distribution's own settings: systemd, and nothing of Windows' drives, programs or
/// GPU. WSL's global settings (.wslconfig) are the person's, and stay untouched.
pub const WSL_CONF: &str =
    "# Written by iki-personal (ADR 0376). Iki's guest sees nothing of Windows:
# no drives, no Windows programs, no GPU. Change nothing here by hand.
[boot]
systemd=true

[automount]
enabled=false
mountFsTab=false

[interop]
enabled=false
appendWindowsPath=false

[gpu]
enabled=false

[network]
hostname=iki

[user]
default=root
";

/// A WSL 2 distribution of its own, in iki-personal's folder.
pub struct Wsl<'a> {
    pub runner: &'a dyn Runner,
    /// Where its virtual disk lives.
    pub folder: PathBuf,
    pub sleep: fn(std::time::Duration),
}

/// A systemd mount unit for the one Windows folder the guest gets, for backups. Its name
/// is the mount point's, as systemd requires.
pub fn wsl_backup_unit(folder: &str) -> Result<String, String> {
    if folder.contains(['\n', '\r', '"']) || !folder.contains(":\\") {
        return Err(format!(
            "{folder} isn't a Windows folder path like D:\\Backups\\Iki"
        ));
    }
    // systemd takes What= as it is, but for its % specifiers; drvfs takes a Windows path.
    let what = folder.replace('%', "%%");
    Ok(format!(
        "# Written by iki-personal (ADR 0376): the one Windows folder Iki's guest sees.\n\
         [Unit]\nDescription=The Windows folder for Iki's backups\nBefore=iki-backup.service\n\n\
         [Mount]\nWhat={what}\nWhere={BACKUP_MOUNT}\nType=drvfs\nOptions=metadata,uid=0,gid=0,umask=077,noexec,nosuid,nodev\n\n\
         [Install]\nWantedBy=multi-user.target\n"
    ))
}

impl Wsl<'_> {
    fn distributions(&self, running: bool) -> Result<Vec<String>, String> {
        let args: &[&str] = if running {
            &["--list", "--running", "--quiet"]
        } else {
            &["--list", "--quiet"]
        };
        let ran = self.runner.run(&wsl_cmd(args))?;
        // With none running, wsl.exe says so and exits non-zero.
        Ok(if ran.ok() {
            crate::facts::parse_names(&ran.text())
        } else {
            Vec::new()
        })
    }

    fn keep_alive(&self) -> Result<(), String> {
        // WSL stops a distribution seconds after its last session ends, services or not:
        // this session, with no window, keeps the guest up until stop ends it.
        self.runner.spawn(&wsl_cmd(&[
            "-d",
            WSL_NAME,
            "-u",
            "root",
            "--cd",
            "/",
            "--exec",
            "/bin/bash",
            "-c",
            "exec -a iki-keep-alive /bin/sleep infinity",
        ]))
    }

    /// Whether iki-personal's session holds the guest up. Asking starts the guest if it
    /// was down, for the few seconds WSL waits before stopping it again.
    fn held(&self) -> Result<bool, String> {
        Ok(self
            .exec(&["pgrep", "-f", "iki-keep-alive"], None, Mode::Capture)?
            .ok())
    }

    fn wait_for_systemd(&self) -> Result<(), String> {
        let ran = self.exec(
            &["systemctl", "is-system-running", "--wait"],
            None,
            Mode::Capture,
        )?;
        let state = ran.text();
        if matches!(state.trim(), "running" | "degraded") {
            Ok(())
        } else {
            Err(format!("the guest's systemd says {}", state.trim()))
        }
    }
}

impl Guest for Wsl<'_> {
    fn kind(&self) -> Kind {
        Kind::Wsl
    }

    fn exists(&self) -> Result<bool, String> {
        Ok(self.distributions(false)?.iter().any(|d| d == WSL_NAME))
    }

    fn running(&self) -> Result<bool, String> {
        Ok(self.distributions(true)?.iter().any(|d| d == WSL_NAME))
    }

    fn create(&self, image: &Path, _: Resources, backup: Option<&str>) -> Result<(), String> {
        std::fs::create_dir_all(&self.folder).map_err(|e| e.to_string())?;
        checked(
            self.runner.run(
                &wsl_cmd(&["--import", WSL_NAME])
                    .arg(self.folder.display().to_string())
                    .arg(image.display().to_string())
                    .args(["--version", "2"])
                    .show(),
            ),
            "Importing Ubuntu into WSL",
        )?;
        // The settings apply from the distribution's next start.
        checked(
            self.runner.run(
                &wsl_cmd(&[
                    "-d",
                    WSL_NAME,
                    "-u",
                    "root",
                    "--cd",
                    "/",
                    "--exec",
                    "/bin/sh",
                    "-c",
                    "umask 022; cat > /etc/wsl.conf",
                ])
                .stdin(WSL_CONF.as_bytes().to_vec()),
            ),
            "Writing the guest's WSL settings",
        )?;
        checked(
            self.runner.run(&wsl_cmd(&["--terminate", WSL_NAME])),
            "Restarting the guest",
        )?;
        if let Some(folder) = backup {
            self.mount_backups(folder)?;
        }
        self.start()
    }

    fn start(&self) -> Result<(), String> {
        // A session someone else opened may be what keeps it running now.
        if !self.held()? {
            self.keep_alive()?;
        }
        for _ in 0..30 {
            if self.running()? {
                return self.wait_for_systemd();
            }
            (self.sleep)(std::time::Duration::from_secs(2));
        }
        Err("the guest didn't start".to_owned())
    }

    fn up(&self) -> Result<(), String> {
        self.start()
    }

    fn halt(&self) -> Result<(), String> {
        for _ in 0..24 {
            if !self.running()? {
                return Ok(());
            }
            (self.sleep)(std::time::Duration::from_secs(5));
        }
        // Its own shutdown is done by now: what's left is WSL's session, and the keep-alive.
        checked(
            self.runner.run(&wsl_cmd(&["--terminate", WSL_NAME])),
            "Stopping the guest",
        )
        .map(drop)
    }

    fn delete(&self) -> Result<(), String> {
        checked(
            self.runner.run(&wsl_cmd(&["--unregister", WSL_NAME])),
            "Removing the guest",
        )
        .map(drop)
    }

    fn mount_backups(&self, folder: &str) -> Result<(), String> {
        let unit = wsl_backup_unit(folder)?;
        checked(
            self.runner.run(
                &wsl_cmd(&["-d", WSL_NAME, "-u", "root", "--cd", "/", "--exec", "/bin/sh", "-c",
                    "umask 022; mkdir -p /mnt/backups && cat > /etc/systemd/system/mnt-backups.mount \
                     && systemctl daemon-reload && systemctl enable mnt-backups.mount"])
                .stdin(unit.into_bytes()),
            ),
            "Giving the guest the backup folder",
        )
        .map(drop)
    }

    fn exec(&self, argv: &[&str], stdin: Option<Vec<u8>>, mode: Mode) -> Result<Ran, String> {
        if let Some(bad) = argv.iter().find(|a| !safe(a)) {
            return Err(format!("{bad:?} can't be passed to the guest"));
        }
        let mut cmd = wsl_cmd(&["-d", WSL_NAME, "-u", "root", "--cd", "/", "--exec"])
            .args(argv.iter().copied());
        cmd.mode = mode;
        cmd.stdin = stdin;
        self.runner.run(&cmd)
    }

    fn image<'p>(
        &self,
        package: &'p Package,
        arch: &str,
    ) -> Result<&'p crate::release::Pinned, String> {
        package
            .laptops
            .ubuntu_wsl
            .images
            .get(arch)
            .ok_or_else(|| format!("this release pins no Ubuntu WSL image for {arch}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runner::fake::Fake;

    #[test]
    fn the_lima_guest_mounts_nothing_and_forwards_only_iki_to_the_loopback() {
        let template = lima_template(
            Path::new("/x/ubuntu.img"),
            "ab",
            "aarch64",
            Resources::default(),
            None,
        );
        assert_eq!(template["vmType"], "vz");
        assert_eq!(template["mounts"], serde_json::json!([]));
        assert_eq!(
            template["containerd"],
            serde_json::json!({"system": false, "user": false})
        );
        assert_eq!(template["ssh"]["loadDotSSHPubKeys"], false);
        assert_eq!(template["ssh"]["forwardAgent"], false);
        assert_eq!(template["networks"], serde_json::json!([]));
        assert_eq!(template["images"][0]["digest"], "sha256:ab");
        let forwards = template["portForwards"].as_array().expect("forwards");
        assert_eq!(forwards.len(), 3);
        for forward in &forwards[..2] {
            assert_eq!(forward["hostIP"], "127.0.0.1");
            assert_eq!(forward["guestIP"], "127.0.0.1");
            assert_eq!(forward["guestPort"], forward["hostPort"]);
        }
        assert_eq!(forwards[0]["guestPort"], 8460);
        assert_eq!(forwards[1]["guestPort"], 8461);
        // Every other port, either protocol, on any guest address: not forwarded.
        assert_eq!(forwards[2]["ignore"], true);
        assert_eq!(forwards[2]["proto"], "any");
        assert_eq!(forwards[2]["guestPortRange"], serde_json::json!([1, 65535]));
        assert_eq!(forwards[2]["guestIPMustBeZero"], false);
        // A folder given for backups is the one mount.
        let given = lima_template(
            Path::new("/x"),
            "ab",
            "aarch64",
            Resources::default(),
            Some("/Volumes/Backup/Iki"),
        );
        assert_eq!(
            given["mounts"],
            serde_json::json!([{"location": "/Volumes/Backup/Iki", "mountPoint": "/mnt/backups", "writable": true}])
        );
    }

    #[test]
    fn every_port_lima_forwards_lands_on_the_macs_loopback_whatever_the_size_or_mount() {
        for cpus in [4, 8] {
            for backup in [None, Some("/Volumes/Lab drive/Iki")] {
                let resources = Resources {
                    cpus,
                    ..Resources::default()
                };
                let template = lima_template(Path::new("/x"), "ab", "x86_64", resources, backup);
                let forwards = template["portForwards"].as_array().expect("forwards");
                let open: Vec<&serde_json::Value> =
                    forwards.iter().filter(|f| f["ignore"] != true).collect();
                assert_eq!(open.len(), 2);
                for forward in open {
                    assert_eq!(forward["hostIP"], "127.0.0.1", "{forward}");
                    assert!(forward.get("hostSocket").is_none());
                }
                // The catch-all comes last: Lima takes the first rule that matches.
                assert_eq!(forwards.last().expect("rule")["ignore"], true);
                assert_eq!(template["networks"], serde_json::json!([]));
                assert!(template["mounts"].as_array().expect("mounts").len() <= 1);
            }
        }
    }

    #[test]
    fn lima_runs_under_its_own_home_and_passes_only_plain_arguments() {
        let fake = Fake::new();
        fake.answer("list --json", 0, "{\"name\":\"other\",\"status\":\"Running\"}\n{\"name\":\"iki\",\"status\":\"Stopped\"}\n");
        let lima = Lima {
            runner: &fake,
            limactl: "/I/lima/bin/limactl".into(),
            home: "/I/lima-home".into(),
            arch: "aarch64",
            sleep: |_| {},
        };
        assert!(lima.exists().expect("listed"));
        assert!(!lima.running().expect("listed"));
        lima.exec(
            &[
                "python3",
                "-IB",
                "/var/lib/iki-personal/current/install.py",
                "status",
            ],
            None,
            Mode::Capture,
        )
        .expect("ran");
        let ran = fake.ran.borrow();
        assert!(
            ran.iter()
                .all(|c| c.env.contains(&("LIMA_HOME".into(), "/I/lima-home".into())))
        );
        assert_eq!(
            ran.last().expect("shell").display(),
            "/I/lima/bin/limactl shell --workdir / iki -- sudo python3 -IB \
             /var/lib/iki-personal/current/install.py status"
        );
        drop(ran);
        assert!(
            lima.exec(&["sh", "-c", "rm -rf /"], None, Mode::Capture)
                .is_err()
        );
        assert!(lima.exec(&["echo", "$(id)"], None, Mode::Capture).is_err());
    }

    #[test]
    fn the_wsl_guest_sees_no_windows_drives_programs_or_gpu() {
        for line in [
            "systemd=true",
            "[automount]\nenabled=false",
            "mountFsTab=false",
            "[interop]\nenabled=false",
            "appendWindowsPath=false",
            "[gpu]\nenabled=false",
        ] {
            assert!(WSL_CONF.contains(line), "{line}");
        }
    }

    #[test]
    fn wsl_creates_a_distribution_of_its_own_and_keeps_it_running() {
        let fake = Fake::new();
        fake.answer("--list --running", 0, "Iki\n")
            .answer("is-system-running", 0, "running\n");
        let wsl = Wsl {
            runner: &fake,
            folder: "C:\\Users\\priya\\AppData\\Local\\Iki\\wsl".into(),
            sleep: |_| {},
        };
        wsl.create(Path::new("C:\\Iki\\ubuntu.wsl"), Resources::default(), None)
            .expect("created");
        let commands = fake.commands();
        assert_eq!(
            commands[0],
            "wsl.exe --import Iki C:\\Users\\priya\\AppData\\Local\\Iki\\wsl C:\\Iki\\ubuntu.wsl --version 2"
        );
        let settings = &fake.ran.borrow()[1];
        assert_eq!(settings.stdin.as_deref(), Some(WSL_CONF.as_bytes()));
        assert!(commands[2].ends_with("--terminate Iki"));
        // Held up by an earlier session of iki-personal's: no second one.
        assert!(fake.spawned.borrow().is_empty());
        assert!(
            fake.ran
                .borrow()
                .iter()
                .all(|c| c.env.contains(&("WSL_UTF8".into(), "1".into())))
        );
    }

    #[test]
    fn a_stopped_wsl_guest_starts_with_a_windowless_session_that_holds_it() {
        let fake = Fake::new();
        fake.answer("is-system-running", 0, "degraded\n")
            .answer("pgrep", 1, "");
        let wsl = Wsl {
            runner: &fake,
            folder: "C:\\I".into(),
            sleep: |_| {},
        };
        // With no answer for --list --running, the fake says success with no names: stopped.
        assert!(!wsl.running().expect("asked"));
        assert!(wsl.start().is_err(), "never seen running");
        let spawned = fake.spawned.borrow();
        assert_eq!(
            spawned[0].display(),
            "wsl.exe -d Iki -u root --cd / --exec /bin/bash -c exec -a iki-keep-alive /bin/sleep infinity"
        );
    }

    #[test]
    fn the_backup_folder_mount_is_the_one_windows_path_the_guest_gets() {
        let unit = wsl_backup_unit("D:\\Lab backups\\Iki").expect("unit");
        assert!(unit.contains("What=D:\\Lab backups\\Iki\n"));
        assert!(unit.contains("Where=/mnt/backups\nType=drvfs\n"));
        assert!(unit.contains("noexec,nosuid,nodev"));
        assert!(wsl_backup_unit("/etc").is_err());
        assert!(wsl_backup_unit("D:\\x\nWhat=C:\\").is_err());
    }

    #[test]
    fn plain_arguments_only() {
        for good in [
            "install",
            "--backup-target",
            "/mnt/backups",
            "s3://s3.example.org/b/p",
            "ghcr.io=https://127.0.0.1:5443",
        ] {
            assert!(safe(good), "{good}");
        }
        for bad in ["", "a b", "x;y", "$HOME", "`id`", "a\nb", "it's", "\"q\""] {
            assert!(!safe(bad), "{bad}");
        }
    }
}
