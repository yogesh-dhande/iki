//! The read-only preflight: whether this laptop can run Iki's guest, and the plan for it.

use serde::{Deserialize, Serialize};

use crate::facts::{Facts, GIB, Os};
use crate::release::Laptops;

/// Iki's own port on the laptop, and its files' at the next one.
pub const PORT: u16 = 8460;
/// The guest's floor: what the guest's own preflight needs (deploy/installer/preflight.py),
/// 10.5 GiB of memory with 10 GiB available after Ubuntu's own use, 4 CPUs and 40 GiB for
/// data after the system. The guest's kernel keeps about a third of a GiB of what it's
/// given, so the guest gets 11 GiB: with the 4 GiB its own system keeps, a 16 GB laptop,
/// which reports 15.5 GiB or more, runs it (ADR 0401).
pub const MIN_CPUS: u32 = 4;
pub const MIN_MEMORY_GIB: u64 = 11;
pub const MIN_DISK_GIB: u64 = 56;
/// What macOS or Windows keeps for itself beside the guest.
const HOST_MEMORY_GIB: u64 = 4;
const MIN_MACOS: u32 = 15;
/// Windows 11 24H2, and Windows Server 2025, which share it.
const MIN_WINDOWS_BUILD: u32 = 26_100;

/// The guest's size. WSL sizes its one VM for every distribution in .wslconfig instead.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Resources {
    pub cpus: u32,
    pub memory_gib: u64,
    pub disk_gib: u64,
}

impl Default for Resources {
    fn default() -> Self {
        Self {
            cpus: MIN_CPUS,
            memory_gib: MIN_MEMORY_GIB,
            disk_gib: 64,
        }
    }
}

/// Which guest a laptop runs.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Lima,
    Wsl,
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Kind::Lima => "lima",
            Kind::Wsl => "wsl",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Check {
    pub id: &'static str,
    pub passed: bool,
    pub detail: String,
}

fn check(id: &'static str, passed: bool, detail: impl Into<String>) -> Check {
    Check {
        id,
        passed,
        detail: detail.into(),
    }
}

fn gib(bytes: u64) -> String {
    #[allow(clippy::cast_precision_loss)]
    let value = bytes as f64 / GIB as f64;
    format!("{value:.1} GiB")
}

/// What the person asked for, beside the facts.
pub struct Asked<'a> {
    pub kind: Kind,
    pub resources: Resources,
    pub laptops: &'a Laptops,
    /// Whether this laptop already holds the installation iki-personal made.
    pub installed: bool,
    /// Whether a guest of Iki's name exists, made by iki-personal or not.
    pub guest_exists: bool,
}

/// Every check, passed or not, in the order a person fixes them.
pub fn checks(facts: &Facts, asked: &Asked<'_>) -> Vec<Check> {
    let mut found = Vec::new();
    match (&facts.os, asked.kind) {
        (Os::Mac { version }, Kind::Lima) => {
            mac_checks(facts, version, asked.resources, &mut found);
        }
        (Os::Windows { caption, build, .. }, Kind::Wsl) => {
            windows_checks(facts, caption, *build, asked, &mut found);
        }
        (os, kind) => found.push(check(
            "os",
            false,
            format!(
                "iki-personal runs Iki's {} guest only on {}; this is {}. On Linux, use the \
                 installer directly (docs/installer.md).",
                kind.name(),
                if kind == Kind::Lima {
                    "macOS"
                } else {
                    "Windows"
                },
                match os {
                    Os::Mac { .. } => "macOS".to_owned(),
                    Os::Windows { caption, .. } => caption.clone(),
                    Os::Other { name } => name.clone(),
                }
            ),
        )),
    }
    let disk = asked.resources.disk_gib * GIB;
    found.push(check(
        "disk",
        facts.free_disk >= disk,
        format!(
            "{} free where the guest's disk goes. Its disk grows to {} GiB.",
            gib(facts.free_disk),
            asked.resources.disk_gib
        ),
    ));
    let busy: Vec<String> = facts
        .listeners
        .iter()
        .filter(|l| l.port == PORT || l.port == PORT + 1)
        .map(|l| format!("{}:{}", l.address, l.port))
        .collect();
    found.push(check(
        "ports",
        busy.is_empty() || asked.installed,
        if busy.is_empty() {
            format!("Ports {PORT} and {} are free on this computer.", PORT + 1)
        } else if asked.installed {
            format!("Iki listens on {}.", busy.join(", "))
        } else {
            format!(
                "Something else listens on {}: stop it first.",
                busy.join(", ")
            )
        },
    ));
    found.push(check(
        "guest",
        asked.installed || !asked.guest_exists,
        if asked.installed {
            "This computer already has Iki's guest: install resumes or changes nothing."
        } else if asked.guest_exists {
            "A guest named iki exists that iki-personal didn't make. Rename or remove it first."
        } else {
            "No guest yet: install creates it."
        },
    ));
    found
}

fn mac_checks(facts: &Facts, version: &str, resources: Resources, found: &mut Vec<Check>) {
    let major: u32 = version
        .split('.')
        .next()
        .and_then(|m| m.parse().ok())
        .unwrap_or(0);
    found.push(check(
        "os",
        major >= MIN_MACOS,
        format!("macOS {version}. Iki needs macOS {MIN_MACOS} or later."),
    ));
    let (passed, detail) = match (facts.arch.as_str(), facts.translated) {
        (_, true) => (
            false,
            "This iki-personal is the Intel build, running under Rosetta. Use the \
             Apple-silicon build (aarch64-apple-darwin)."
                .to_owned(),
        ),
        ("arm64", false) => (true, "Apple silicon.".to_owned()),
        ("amd64", false) => (
            true,
            "An Intel Mac. Iki is made for Apple silicon and isn't tested on Intel Macs, \
             whose last macOS is 26."
                .to_owned(),
        ),
        (other, false) => (
            false,
            format!("{other} isn't a Mac architecture Iki runs on."),
        ),
    };
    found.push(check("architecture", passed, detail));
    found.push(check(
        "virtualization",
        facts.virtualization,
        if facts.virtualization {
            "The Virtualization framework can run a guest."
        } else {
            "This Mac can't run a virtual machine (kern.hv_support is 0). A Mac that \
             is itself a virtual machine usually can't."
        },
    ));
    mac_resources(facts, resources, found);
}

fn windows_checks(
    facts: &Facts,
    caption: &str,
    build: u32,
    asked: &Asked<'_>,
    found: &mut Vec<Check>,
) {
    found.push(check(
        "os",
        build >= MIN_WINDOWS_BUILD,
        format!(
            "{caption} (build {build}). Iki needs Windows 11 24H2 or later \
             (build {MIN_WINDOWS_BUILD})."
        ),
    ));
    found.push(check(
        "architecture",
        facts.arch == "amd64",
        if facts.arch == "amd64" {
            "x86-64.".to_owned()
        } else {
            format!("{}: Iki runs on x86-64 Windows for now.", facts.arch)
        },
    ));
    found.push(check(
        "virtualization",
        facts.virtualization,
        if facts.virtualization {
            "Windows' hypervisor is running."
        } else {
            "Windows' hypervisor isn't running. As administrator, run \
             wsl --install --no-distribution, then restart Windows. If it still isn't, \
             turn on virtualization in the computer's firmware settings."
        },
    ));
    windows_wsl(facts, asked, found);
}

fn mac_resources(facts: &Facts, resources: Resources, found: &mut Vec<Check>) {
    found.push(check(
        "cpu",
        facts.cpus >= resources.cpus,
        format!("{} CPUs; the guest gets {}.", facts.cpus, resources.cpus),
    ));
    let needed = (resources.memory_gib + HOST_MEMORY_GIB) * GIB;
    found.push(check(
        "memory",
        facts.memory >= needed,
        format!(
            "{} of memory; the guest gets {} GiB, and macOS keeps at least {HOST_MEMORY_GIB} GiB.",
            gib(facts.memory),
            resources.memory_gib
        ),
    ));
}

fn windows_wsl(facts: &Facts, asked: &Asked<'_>, found: &mut Vec<Check>) {
    let wsl = facts.wsl.clone().unwrap_or_default();
    let minimum = &asked.laptops.wsl.minimum_version;
    let (passed, detail) = match &wsl.version {
        Some(version) if crate::facts::version_at_least(version, minimum) => {
            (true, format!("WSL {version}."))
        }
        Some(version) => (
            false,
            format!("WSL {version} is too old: Iki needs {minimum} or later. Run wsl --update."),
        ),
        None => (
            false,
            "WSL isn't installed, or is the old built-in one. As administrator, run \
             wsl --install --no-distribution (or wsl --update), then restart Windows."
                .to_owned(),
        ),
    };
    found.push(check("wsl", passed, detail));
    let mode = wsl.networking_mode.as_deref().unwrap_or("nat");
    let server = matches!(facts.os, Os::Windows { server: true, .. });
    let (passed, detail) = match mode {
        "mirrored" if server => (
            false,
            "WSL networking is mirrored, which Windows Server doesn't offer: WSL falls back \
             to no network at all. Set networkingMode=nat in %UserProfile%\\.wslconfig."
                .to_owned(),
        ),
        "nat" | "mirrored" => (true, format!("WSL networking: {mode}.")),
        other => (
            false,
            format!(
                "WSL networking is {other} (networkingMode in %UserProfile%\\.wslconfig). Iki \
                 runs with nat, the default, or mirrored."
            ),
        ),
    };
    found.push(check("networking", passed, detail));
    let processors = wsl.processors.unwrap_or(facts.cpus);
    found.push(check(
        "cpu",
        processors >= MIN_CPUS,
        format!("WSL has {processors} CPUs. Iki needs {MIN_CPUS}."),
    ));
    let memory = wsl.memory.unwrap_or(facts.memory / 2);
    let needed = MIN_MEMORY_GIB * GIB;
    let host_needed = (MIN_MEMORY_GIB + HOST_MEMORY_GIB) * GIB;
    found.push(check(
        "memory",
        memory >= needed && facts.memory >= host_needed,
        if facts.memory < host_needed {
            format!(
                "This computer has {}. Iki needs {} in total to give WSL {MIN_MEMORY_GIB} GiB \
                 and leave {HOST_MEMORY_GIB} GiB for Windows.",
                gib(facts.memory),
                gib(host_needed),
            )
        } else if memory >= needed {
            format!(
                "WSL can use {} of this computer's {}.",
                gib(memory),
                gib(facts.memory)
            )
        } else {
            format!(
                "WSL can use {} of this computer's {}, and Iki needs {MIN_MEMORY_GIB} GiB. Add \
                 memory={MIN_MEMORY_GIB}GB under [wsl2] in %UserProfile%\\.wslconfig (it applies \
                 to all your WSL distributions), then run wsl --shutdown.",
                gib(memory),
                gib(facts.memory),
            )
        },
    ));
}

/// What install would make, for the person to read before it does.
#[derive(Debug, Serialize)]
pub struct Plan {
    pub guest: Kind,
    pub release: String,
    pub origin: String,
    pub files_origin: String,
    pub listeners: Vec<String>,
    pub mounts: Vec<String>,
    pub resources: Option<Resources>,
    pub components: Vec<String>,
}

pub fn plan(
    kind: Kind,
    resources: Resources,
    laptops: &Laptops,
    release: &str,
    backup_folder: Option<&str>,
) -> Plan {
    let mut components = vec![format!(
        "Ubuntu 24.04 {}",
        if kind == Kind::Lima {
            &laptops.ubuntu_cloud_image.release
        } else {
            &laptops.ubuntu_wsl.release
        }
    )];
    components.push(match kind {
        Kind::Lima => format!("Lima {} (Virtualization framework)", laptops.lima.version),
        Kind::Wsl => format!(
            "WSL {} or later (qualified on {})",
            laptops.wsl.minimum_version, laptops.wsl.qualified_version
        ),
    });
    Plan {
        guest: kind,
        release: release.to_owned(),
        origin: format!("http://localhost:{PORT}"),
        files_origin: format!("http://localhost:{}", PORT + 1),
        // Lima forwards to the Mac's 127.0.0.1; WSL's localhost forwarding listens on
        // Windows' 127.0.0.1 and ::1.
        listeners: [PORT, PORT + 1]
            .iter()
            .flat_map(|port| match kind {
                Kind::Lima => vec![format!("127.0.0.1:{port}")],
                Kind::Wsl => vec![format!("127.0.0.1:{port}"), format!("[::1]:{port}")],
            })
            .collect(),
        mounts: backup_folder
            .map(|f| vec![format!("{f} (backups only)")])
            .unwrap_or_default(),
        resources: (kind == Kind::Lima).then_some(resources),
        components,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::facts::{Listener, WslFacts};

    fn laptops() -> Laptops {
        let lock: serde_json::Value = serde_json::from_slice(
            &std::fs::read(
                std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                    .join("../../../deploy/installer/dependencies.json"),
            )
            .expect("lock"),
        )
        .expect("json");
        serde_json::from_value(lock["laptops"].clone()).expect("laptops")
    }

    fn mac() -> Facts {
        Facts {
            os: Os::Mac {
                version: "15.7.1".into(),
            },
            arch: "arm64".into(),
            translated: false,
            cpus: 8,
            memory: 16 * GIB,
            virtualization: true,
            free_disk: 200 * GIB,
            listeners: vec![Listener {
                address: "127.0.0.1".into(),
                port: 5432,
            }],
            wsl: None,
        }
    }

    fn windows() -> Facts {
        Facts {
            os: Os::Windows {
                caption: "Microsoft Windows 11 Pro".into(),
                build: 26_100,
                server: false,
            },
            arch: "amd64".into(),
            cpus: 8,
            memory: 32 * GIB,
            wsl: Some(WslFacts {
                version: Some("3.0.5.0".into()),
                ..WslFacts::default()
            }),
            ..mac()
        }
    }

    fn run(facts: &Facts, kind: Kind) -> Vec<Check> {
        let laptops = laptops();
        checks(
            facts,
            &Asked {
                kind,
                resources: Resources::default(),
                laptops: &laptops,
                installed: false,
                guest_exists: false,
            },
        )
    }

    fn failed(checks: &[Check]) -> Vec<&'static str> {
        checks.iter().filter(|c| !c.passed).map(|c| c.id).collect()
    }

    #[test]
    fn a_16_gib_apple_silicon_mac_passes() {
        let found = run(&mac(), Kind::Lima);
        assert_eq!(failed(&found), Vec::<&str>::new());
        assert_eq!(
            found.iter().map(|c| c.id).collect::<Vec<_>>(),
            [
                "os",
                "architecture",
                "virtualization",
                "cpu",
                "memory",
                "disk",
                "ports",
                "guest"
            ]
        );
    }

    /// A 16 GB laptop reports 16 GiB, or a little less when its firmware or graphics keep
    /// some: from 15.5 GiB it runs Iki's guest, keeping 4 GiB for itself.
    #[test]
    fn a_16_gb_laptop_runs_the_guest_and_keeps_its_own_4_gib() {
        let half = GIB / 2;
        for memory in [16 * GIB, 15 * GIB + half] {
            let mut mac = mac();
            mac.memory = memory;
            assert_eq!(failed(&run(&mac, Kind::Lima)), Vec::<&str>::new());
            let mut windows = windows();
            windows.memory = memory;
            windows.wsl.as_mut().expect("wsl").memory = Some(MIN_MEMORY_GIB * GIB);
            assert_eq!(failed(&run(&windows, Kind::Wsl)), Vec::<&str>::new());
            // WSL's own default is half the computer's memory, which is too little.
            windows.wsl.as_mut().expect("wsl").memory = None;
            let found = run(&windows, Kind::Wsl);
            assert_eq!(failed(&found), ["memory"]);
            assert!(found.iter().any(|c| c.detail.contains("memory=11GB")));
        }
        // Below 15 GiB, macOS or Windows would keep less than its 4 GiB.
        let mut small = mac();
        small.memory = 15 * GIB - 1;
        assert_eq!(failed(&run(&small, Kind::Lima)), ["memory"]);
        let mut small = windows();
        small.memory = 15 * GIB - 1;
        small.wsl.as_mut().expect("wsl").memory = Some(MIN_MEMORY_GIB * GIB);
        assert_eq!(failed(&run(&small, Kind::Wsl)), ["memory"]);
    }

    #[test]
    fn a_mac_is_refused_for_what_it_lacks_and_told_why() {
        let mut facts = mac();
        facts.os = Os::Mac {
            version: "14.7".into(),
        };
        facts.memory = 8 * GIB;
        facts.virtualization = false;
        facts.translated = true;
        facts.free_disk = 20 * GIB;
        facts.listeners.push(Listener {
            address: "::1".into(),
            port: 8461,
        });
        let found = run(&facts, Kind::Lima);
        assert_eq!(
            failed(&found),
            [
                "os",
                "architecture",
                "virtualization",
                "memory",
                "disk",
                "ports"
            ]
        );
        let said = |id: &str| {
            found
                .iter()
                .find(|c| c.id == id)
                .map(|c| c.detail.clone())
                .unwrap_or_default()
        };
        assert!(said("architecture").contains("Rosetta"));
        assert!(said("virtualization").contains("kern.hv_support"));
        assert!(said("ports").contains("::1:8461"));
        // An Intel Mac runs it, and is told what Iki is made for.
        let mut intel = mac();
        intel.arch = "amd64".into();
        let found = run(&intel, Kind::Lima);
        assert!(failed(&found).is_empty());
        assert!(found[1].detail.contains("made for Apple silicon"));
    }

    #[test]
    fn windows_needs_a_recent_wsl_its_memory_and_a_supported_network() {
        assert!(failed(&run(&windows(), Kind::Wsl)).is_empty());
        let mut facts = windows();
        facts.memory = 16 * GIB;
        facts.arch = "arm64".into();
        facts.os = Os::Windows {
            caption: "Microsoft Windows 10 Pro".into(),
            build: 19_045,
            server: false,
        };
        facts.wsl = Some(WslFacts {
            version: Some("2.6.1.0".into()),
            networking_mode: Some("bridged".into()),
            ..WslFacts::default()
        });
        let found = run(&facts, Kind::Wsl);
        assert_eq!(
            failed(&found),
            ["os", "architecture", "wsl", "networking", "memory"]
        );
        let memory = found.iter().find(|c| c.id == "memory").expect("memory");
        assert!(
            memory.detail.contains("memory=11GB under [wsl2]"),
            "{}",
            memory.detail
        );
        // Windows Server has no mirrored networking: WSL would run with none.
        let mut server = windows();
        server.os = Os::Windows {
            caption: "Microsoft Windows Server 2025 Datacenter".into(),
            build: 26_100,
            server: true,
        };
        assert!(failed(&run(&server, Kind::Wsl)).is_empty());
        server.wsl.as_mut().expect("wsl").networking_mode = Some("mirrored".into());
        assert_eq!(failed(&run(&server, Kind::Wsl)), ["networking"]);
        // Its .wslconfig can give WSL enough, on a computer that can spare it.
        facts = windows();
        facts.memory = 16 * GIB;
        facts.wsl.as_mut().expect("wsl").memory = Some(11 * GIB);
        assert!(failed(&run(&facts, Kind::Wsl)).is_empty());
        facts.memory = 13 * GIB;
        let found = run(&facts, Kind::Wsl);
        assert_eq!(failed(&found), ["memory"]);
        let memory = found.iter().find(|c| c.id == "memory").expect("memory");
        assert!(memory.detail.contains("leave 4 GiB for Windows"));
        facts.memory = 16 * GIB;
        facts.wsl = Some(WslFacts::default());
        assert!(failed(&run(&facts, Kind::Wsl)).contains(&"wsl"));
    }

    #[test]
    fn a_guest_iki_personal_didnt_make_is_left_alone() {
        let laptops = laptops();
        let asked = Asked {
            kind: Kind::Wsl,
            resources: Resources::default(),
            laptops: &laptops,
            installed: false,
            guest_exists: true,
        };
        assert_eq!(failed(&checks(&windows(), &asked)), ["guest"]);
        let resumed = Asked {
            installed: true,
            ..asked
        };
        let mut facts = windows();
        facts.listeners.push(Listener {
            address: "127.0.0.1".into(),
            port: PORT,
        });
        assert!(failed(&checks(&facts, &resumed)).is_empty());
    }

    #[test]
    fn the_wrong_guest_for_the_os_is_refused() {
        assert_eq!(failed(&run(&mac(), Kind::Wsl))[0], "os");
        let linux = Facts {
            os: Os::Other {
                name: "linux".into(),
            },
            ..mac()
        };
        let found = run(&linux, Kind::Lima);
        assert!(found[0].detail.contains("installer directly"));
    }

    #[test]
    fn the_plan_listens_on_loopback_only_and_mounts_nothing_unasked() {
        let laptops = laptops();
        let lima = plan(Kind::Lima, Resources::default(), &laptops, "v0.4.0", None);
        assert!(lima.mounts.is_empty());
        assert_eq!(lima.listeners, ["127.0.0.1:8460", "127.0.0.1:8461"]);
        assert_eq!(lima.origin, "http://localhost:8460");
        assert!(lima.components.iter().any(|c| c.starts_with("Lima v2.")));
        let wsl = plan(
            Kind::Wsl,
            Resources::default(),
            &laptops,
            "v0.4.0",
            Some("D:\\Backups\\Iki"),
        );
        assert!(wsl.resources.is_none());
        assert_eq!(wsl.mounts, ["D:\\Backups\\Iki (backups only)"]);
        for listener in &wsl.listeners {
            assert!(
                listener.starts_with("127.0.0.1:") || listener.starts_with("[::1]:"),
                "{listener}"
            );
        }
    }

    #[test]
    fn this_builds_pins_match_the_installers_lock() {
        let embedded = crate::release::embedded().expect("embedded pins");
        assert_eq!(embedded.lima.version, laptops().lima.version);
    }
}
