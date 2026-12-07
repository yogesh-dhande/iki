//! What the laptop is, read without changing it: the preflight's facts. Each OS's tools
//! answer, and the parsers here turn their output into [`Facts`].

use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::runner::{Cmd, Runner};

pub const GIB: u64 = 1 << 30;

/// The host operating system as the preflight judges it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Os {
    Mac {
        version: String,
    },
    Windows {
        caption: String,
        build: u32,
        server: bool,
    },
    Other {
        name: String,
    },
}

/// What WSL says about itself and the global settings it runs every distribution with.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
pub struct WslFacts {
    /// None when WSL isn't installed, or is the old in-box version without `--version`.
    pub version: Option<String>,
    pub distributions: Vec<String>,
    pub running: Vec<String>,
    /// From `%UserProfile%\.wslconfig`: bytes, when set.
    pub memory: Option<u64>,
    pub processors: Option<u32>,
    pub networking_mode: Option<String>,
}

/// One TCP listener on the laptop.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Listener {
    pub address: String,
    pub port: u16,
}

/// The facts the preflight checks.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Facts {
    pub os: Os,
    /// amd64 or arm64.
    pub arch: String,
    /// Running translated by Rosetta: an x86-64 iki-personal on Apple silicon.
    pub translated: bool,
    pub cpus: u32,
    pub memory: u64,
    /// Whether the CPU's virtualization is there for guests to use.
    pub virtualization: bool,
    /// Free space where the guest's disk goes.
    pub free_disk: u64,
    pub listeners: Vec<Listener>,
    pub wsl: Option<WslFacts>,
}

fn first_line(text: &str) -> &str {
    text.lines().next().unwrap_or_default().trim()
}

fn number<T: std::str::FromStr>(text: &str) -> Option<T> {
    first_line(text).parse().ok()
}

/// The free space `df -k` reports for the file system holding a folder.
pub fn parse_df(text: &str) -> Option<u64> {
    let row = text.lines().nth(1)?;
    let available: u64 = row.split_whitespace().nth(3)?.parse().ok()?;
    Some(available * 1024)
}

/// TCP listeners as `lsof -nP -iTCP -sTCP:LISTEN -Fn` names them: lines `n127.0.0.1:8460`,
/// `n*:22` or `n[::1]:8460`.
pub fn parse_lsof(text: &str) -> Vec<Listener> {
    let mut found: Vec<Listener> = text
        .lines()
        .filter_map(|line| line.strip_prefix('n'))
        .filter_map(|name| {
            let (address, port) = name.rsplit_once(':')?;
            let address = address.trim_start_matches('[').trim_end_matches(']');
            Some(Listener {
                address: if address == "*" {
                    "0.0.0.0".into()
                } else {
                    address.into()
                },
                port: port.parse().ok()?,
            })
        })
        .collect();
    found.sort_by(|a, b| (a.port, &a.address).cmp(&(b.port, &b.address)));
    found.dedup();
    found
}

/// The first version-like word of `wsl.exe --version`'s first line, whatever its language.
pub fn parse_wsl_version(text: &str) -> Option<String> {
    first_line(text)
        .split_whitespace()
        .find(|w| w.split('.').count() >= 3 && w.split('.').all(|p| p.parse::<u32>().is_ok()))
        .map(str::to_owned)
}

/// Compares dotted versions by their numbers.
pub fn version_at_least(found: &str, minimum: &str) -> bool {
    let parts = |v: &str| -> Vec<u32> { v.split('.').map(|p| p.parse().unwrap_or(0)).collect() };
    parts(found) >= parts(minimum)
}

/// A size as .wslconfig writes it: `12GB`, `8192MB` or bytes.
pub fn parse_size(text: &str) -> Option<u64> {
    let text = text.trim().to_ascii_uppercase();
    let (digits, unit) = text
        .find(|c: char| !c.is_ascii_digit())
        .map_or((text.as_str(), ""), |at| text.split_at(at));
    let value: u64 = digits.parse().ok()?;
    let scale = match unit.trim() {
        "" | "B" => 1,
        "KB" | "K" => 1 << 10,
        "MB" | "M" => 1 << 20,
        "GB" | "G" => 1 << 30,
        "TB" | "T" => 1 << 40,
        _ => return None,
    };
    value.checked_mul(scale)
}

/// The settings in `%UserProfile%\.wslconfig` that the guest's preflight cares about.
pub fn parse_wslconfig(text: &str, facts: &mut WslFacts) {
    let mut section = String::new();
    for line in text.lines() {
        let line = line.split(['#', ';']).next().unwrap_or_default().trim();
        if let Some(name) = line.strip_prefix('[').and_then(|l| l.strip_suffix(']')) {
            section = name.trim().to_ascii_lowercase();
            continue;
        }
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        if section != "wsl2" {
            continue;
        }
        let value = value.trim().trim_matches('"');
        match key.trim().to_ascii_lowercase().as_str() {
            "memory" => facts.memory = parse_size(value),
            "processors" => facts.processors = value.parse().ok(),
            "networkingmode" => facts.networking_mode = Some(value.to_ascii_lowercase()),
            _ => {}
        }
    }
}

/// `wsl.exe --list --quiet` names, one a line.
pub fn parse_names(text: &str) -> Vec<String> {
    text.lines()
        .map(|l| l.trim().trim_matches('\u{feff}').to_owned())
        .filter(|l| !l.is_empty())
        .collect()
}

/// What the `PowerShell` probe reports (see [`WINDOWS_PROBE`]).
#[derive(Debug, Deserialize)]
pub struct WindowsProbe {
    pub caption: String,
    pub build: u32,
    pub product_type: u32,
    pub memory: u64,
    pub cpus: u32,
    pub hypervisor: bool,
    pub free: u64,
    pub arch: String,
    pub listeners: Vec<String>,
}

/// Read-only: the operating system, memory, processors, hypervisor, free space where Iki's
/// folder goes, and TCP listeners. Needs no administrator.
pub const WINDOWS_PROBE: &str = r#"$ErrorActionPreference = 'Stop'
$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
$drive = Get-PSDrive -Name ([IO.Path]::GetPathRoot($env:IKI_PERSONAL_PROBE_PATH).Substring(0, 1))
$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
  ForEach-Object { "$($_.LocalAddress)|$($_.LocalPort)" })
[pscustomobject]@{
  caption = [string]$os.Caption
  build = [int]$os.BuildNumber
  product_type = [int]$os.ProductType
  memory = [int64]$cs.TotalPhysicalMemory
  cpus = [int]$cs.NumberOfLogicalProcessors
  hypervisor = [bool]$cs.HypervisorPresent
  free = [int64]$drive.Free
  arch = [string]$env:PROCESSOR_ARCHITECTURE
  listeners = $listeners
} | ConvertTo-Json -Compress
"#;

pub fn parse_windows(probe: &WindowsProbe) -> (Os, String, Vec<Listener>) {
    let upper = probe.arch.to_ascii_uppercase();
    let arch = match upper.as_str() {
        "AMD64" => "amd64",
        "ARM64" => "arm64",
        other => other,
    };
    let listeners = probe
        .listeners
        .iter()
        .filter_map(|l| {
            let (address, port) = l.rsplit_once('|')?;
            Some(Listener {
                address: address.to_owned(),
                port: port.parse().ok()?,
            })
        })
        .collect();
    (
        Os::Windows {
            caption: probe.caption.trim().to_owned(),
            build: probe.build,
            server: probe.product_type != 1,
        },
        arch.to_owned(),
        listeners,
    )
}

fn arch_name(machine: &str) -> String {
    match machine {
        "x86_64" => "amd64".into(),
        "arm64" | "aarch64" => "arm64".into(),
        other => other.into(),
    }
}

fn text(runner: &dyn Runner, cmd: &Cmd) -> String {
    runner
        .run(cmd)
        .ok()
        .filter(crate::runner::Ran::ok)
        .map(|r| r.text())
        .unwrap_or_default()
}

/// The nearest folder that exists: where the guest's disk will be.
pub fn nearest(path: &Path) -> &Path {
    let mut at = path;
    while !at.exists() {
        match at.parent() {
            Some(parent) => at = parent,
            None => break,
        }
    }
    at
}

/// A Mac's facts, from `sw_vers`, `sysctl`, `df` and `lsof`.
pub fn mac(runner: &dyn Runner, home: &Path) -> Facts {
    let sysctl = |name: &str| text(runner, &Cmd::new("/usr/sbin/sysctl", &["-n", name]));
    let version = first_line(&text(
        runner,
        &Cmd::new("/usr/bin/sw_vers", &["-productVersion"]),
    ))
    .to_owned();
    let machine = first_line(&text(runner, &Cmd::new("/usr/bin/uname", &["-m"]))).to_owned();
    let disk = text(
        runner,
        &Cmd::new("/bin/df", &["-k"]).arg(nearest(home).display().to_string()),
    );
    let listeners = text(
        runner,
        &Cmd::new("/usr/sbin/lsof", &["-nP", "-iTCP", "-sTCP:LISTEN", "-Fn"]),
    );
    Facts {
        os: Os::Mac { version },
        arch: arch_name(&machine),
        translated: number::<u32>(&sysctl("sysctl.proc_translated")) == Some(1),
        cpus: number(&sysctl("hw.logicalcpu")).unwrap_or(0),
        memory: number(&sysctl("hw.memsize")).unwrap_or(0),
        virtualization: number::<u32>(&sysctl("kern.hv_support")) == Some(1),
        free_disk: parse_df(&disk).unwrap_or(0),
        listeners: parse_lsof(&listeners),
        wsl: None,
    }
}

pub fn wsl_cmd(args: &[&str]) -> Cmd {
    Cmd::new("wsl.exe", args).env("WSL_UTF8", "1")
}

/// WSL's version, its distributions and its global settings.
pub fn wsl(runner: &dyn Runner, wslconfig: Option<&str>) -> WslFacts {
    let mut facts = WslFacts {
        version: parse_wsl_version(&text(runner, &wsl_cmd(&["--version"]))),
        distributions: parse_names(&text(runner, &wsl_cmd(&["--list", "--quiet"]))),
        running: parse_names(&text(runner, &wsl_cmd(&["--list", "--running", "--quiet"]))),
        ..WslFacts::default()
    };
    if let Some(config) = wslconfig {
        parse_wslconfig(config, &mut facts);
    }
    facts
}

/// A Windows laptop's facts, from one read-only `PowerShell` probe and `wsl.exe`.
pub fn windows(runner: &dyn Runner, home: &Path, wslconfig: Option<&str>) -> Facts {
    let probe = Cmd::new(
        "powershell.exe",
        &[
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            WINDOWS_PROBE,
        ],
    )
    .env(
        "IKI_PERSONAL_PROBE_PATH",
        nearest(home).display().to_string(),
    );
    let parsed: Option<WindowsProbe> = serde_json::from_str(text(runner, &probe).trim()).ok();
    let (os, arch, listeners) = parsed.as_ref().map_or_else(
        || {
            (
                Os::Other {
                    name: "Windows (unreadable)".into(),
                },
                String::new(),
                Vec::new(),
            )
        },
        parse_windows,
    );
    let wsl = wsl(runner, wslconfig);
    Facts {
        os,
        arch,
        translated: false,
        cpus: parsed.as_ref().map_or(0, |p| p.cpus),
        memory: parsed.as_ref().map_or(0, |p| p.memory),
        // WSL 2 needs the hypervisor running; firmware virtualization alone isn't enough.
        virtualization: parsed.as_ref().is_some_and(|p| p.hypervisor),
        free_disk: parsed.as_ref().map_or(0, |p| p.free),
        listeners,
        wsl: Some(wsl),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_listeners_as_lsof_names_them() {
        let found = parse_lsof("p123\nf4\nn127.0.0.1:8460\nn*:22\nn[::1]:8460\nn*:22\n");
        assert_eq!(
            found,
            vec![
                Listener {
                    address: "0.0.0.0".into(),
                    port: 22
                },
                Listener {
                    address: "127.0.0.1".into(),
                    port: 8460
                },
                Listener {
                    address: "::1".into(),
                    port: 8460
                },
            ]
        );
    }

    #[test]
    fn reads_free_space_and_versions() {
        let df = "Filesystem 1024-blocks Used Available Capacity iused ifree %iused Mounted on\n\
                  /dev/disk3s5 971350180 400000000 100000000 80% 1 2 0% /System/Volumes/Data\n";
        assert_eq!(parse_df(df), Some(100_000_000 * 1024));
        assert_eq!(
            parse_wsl_version("WSL version: 3.0.5.0\nKernel version: 6.18.58.1-1\n").as_deref(),
            Some("3.0.5.0")
        );
        assert_eq!(
            parse_wsl_version("WSL-Version: 2.7.14.0").as_deref(),
            Some("2.7.14.0")
        );
        assert_eq!(parse_wsl_version("Usage: wsl.exe [Argument]"), None);
        assert!(version_at_least("3.0.5.0", "3.0.1"));
        assert!(!version_at_least("2.7.14.0", "3.0.1"));
    }

    #[test]
    fn reads_the_global_wsl_settings_that_matter() {
        let mut facts = WslFacts::default();
        parse_wslconfig(
            "[wsl2]\nmemory=12GB # for Iki\nprocessors = 6\nnetworkingMode=Mirrored\n\
             [experimental]\nmemory=1GB\n",
            &mut facts,
        );
        assert_eq!(facts.memory, Some(12 * GIB));
        assert_eq!(facts.processors, Some(6));
        assert_eq!(facts.networking_mode.as_deref(), Some("mirrored"));
        assert_eq!(parse_size("8192MB"), Some(8 * GIB));
        assert_eq!(parse_size("lots"), None);
    }

    #[test]
    fn reads_windows_from_its_probe() {
        let probe: WindowsProbe = serde_json::from_str(
            r#"{"caption":"Microsoft Windows 11 Pro","build":26100,"product_type":1,
                "memory":34359738368,"cpus":8,"hypervisor":true,
                "free":214748364800,"arch":"AMD64",
                "listeners":["0.0.0.0|135","127.0.0.1|8460","::1|8460"]}"#,
        )
        .expect("probe");
        let (os, arch, listeners) = parse_windows(&probe);
        assert_eq!(
            os,
            Os::Windows {
                caption: "Microsoft Windows 11 Pro".into(),
                build: 26100,
                server: false
            }
        );
        assert_eq!(arch, "amd64");
        assert_eq!(listeners.len(), 3);
        assert_eq!(
            parse_names("\u{feff}Ubuntu\r\nIki\r\n\r\n"),
            vec!["Ubuntu", "Iki"]
        );
    }

    #[test]
    fn a_macs_facts_come_from_its_own_tools() {
        let fake = crate::runner::fake::Fake::new();
        fake.answer("sw_vers", 0, "15.7.1\n")
            .answer("uname -m", 0, "arm64\n")
            .answer("hw.logicalcpu", 0, "10\n")
            .answer("hw.memsize", 0, "17179869184\n")
            .answer("kern.hv_support", 0, "1\n")
            .answer("proc_translated", 0, "0\n")
            .answer(
                "df -k",
                0,
                "Filesystem 1024-blocks Used Available\n/dev/x 1 1 104857600 9% /\n",
            )
            .answer("lsof", 0, "n127.0.0.1:5432\n");
        let facts = mac(&fake, Path::new("/nonexistent/Iki"));
        assert_eq!(
            facts.os,
            Os::Mac {
                version: "15.7.1".into()
            }
        );
        assert_eq!(
            (facts.arch.as_str(), facts.cpus, facts.memory),
            ("arm64", 10, 16 * GIB)
        );
        assert!(facts.virtualization && !facts.translated);
        assert_eq!(facts.free_disk, 100 * GIB);
        // Reading the facts changes nothing: every command is a read.
        for command in fake.commands() {
            assert!(
                ["sw_vers", "uname", "sysctl -n", "df -k", "lsof -nP"]
                    .iter()
                    .any(|read| command.contains(read)),
                "{command}"
            );
        }
    }
}
