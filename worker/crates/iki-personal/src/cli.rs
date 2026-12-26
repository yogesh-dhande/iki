//! iki-personal's command line, parsed by hand: a few flags, no dependency.

use std::path::PathBuf;

use crate::plan::{MIN_CPUS, MIN_DISK_GIB, MIN_MEMORY_GIB, Resources};

pub const USAGE: &str = "iki-personal: Iki for one person on this Mac or Windows laptop.

Iki runs in a Linux guest of its own and listens only on this computer, at
http://localhost:8460. Nothing on your network can reach it.

Usage:
  iki-personal preflight [--json] [SIZE] [--archive FILE]
      Check this computer can run Iki, and show what install would make. Changes nothing.
  iki-personal install --name NAME --email EMAIL [--organization NAME]
                       [--samples | --no-samples] [--invitation-out FILE]
                       [SIZE] [--archive FILE]
      Create the guest and install Iki in it, or resume an install that stopped.
  iki-personal status [--json]
  iki-personal start | stop | restart
  iki-personal upgrade [--archive FILE]
      Move to this iki-personal's release (or the archive's), from a verified backup.
  iki-personal backup configure (--backup-folder DIR | --backup-target URL)
                                --recovery-kit-out FILE [--backup-credentials-file FILE]
                                [--backup-every 1h] [--keep-hourly N] ...
  iki-personal backup run | status [--json]
  iki-personal restore-test
  iki-personal owner-reset [--invitation-out FILE]
      A new one-time link to set up or replace your passkey.
  iki-personal samples load
  iki-personal uninstall [--confirm-delete ID]
  iki-personal version

SIZE (Mac only; WSL's size is set for all distributions in .wslconfig):
  --cpus N (default 4)  --memory-gib N (default 12)  --disk-gib N (default 64)

--archive FILE installs an installer archive you downloaded, with its .sigstore.json
beside it, instead of downloading this release's.

docs/installer.md has the details.";

#[derive(Debug, Default, PartialEq, Eq)]
pub struct Args {
    pub command: Vec<String>,
    pub json: bool,
    pub archive: Option<PathBuf>,
    pub resources: Resources,
    pub name: Option<String>,
    pub email: Option<String>,
    pub organization: Option<String>,
    pub samples: Option<bool>,
    pub invitation_out: Option<PathBuf>,
    pub backup_folder: Option<String>,
    pub backup_target: Option<String>,
    pub backup_credentials: Option<PathBuf>,
    pub recovery_kit_out: Option<PathBuf>,
    /// Backup schedule options, passed to the guest's installer as they are.
    pub backup_passthrough: Vec<String>,
    pub confirm_delete: Option<String>,
    pub registry_mirrors: Vec<String>,
    pub registry_ca: Option<PathBuf>,
}

const PASSTHROUGH: &[&str] = &[
    "--backup-every",
    "--backup-region",
    "--keep-hourly",
    "--keep-daily",
    "--keep-weekly",
    "--keep-monthly",
    "--restore-test-every",
];

const COMMANDS: &[&[&str]] = &[
    &["preflight"],
    &["install"],
    &["status"],
    &["start"],
    &["stop"],
    &["restart"],
    &["upgrade"],
    &["backup", "configure"],
    &["backup", "run"],
    &["backup", "status"],
    &["restore-test"],
    &["owner-reset"],
    &["samples", "load"],
    &["uninstall"],
    &["version"],
    &["help"],
];

fn number(flag: &str, value: &str, minimum: u64, maximum: u64) -> Result<u64, String> {
    value
        .parse::<u64>()
        .ok()
        .filter(|n| (minimum..=maximum).contains(n))
        .ok_or_else(|| format!("{flag} takes a whole number from {minimum} to {maximum}"))
}

fn allowed(command: &[String], flag: &str) -> bool {
    let first = command.first().map(String::as_str).unwrap_or_default();
    let configure = command.len() == 2 && command[1] == "configure";
    match flag {
        "--json" => {
            matches!(first, "preflight" | "status")
                || (first == "backup" && command.get(1).is_some_and(|c| c == "status"))
        }
        "--archive" => matches!(first, "preflight" | "install" | "upgrade"),
        "--cpus" | "--memory-gib" | "--disk-gib" => matches!(first, "preflight" | "install"),
        "--name" | "--email" | "--organization" | "--samples" | "--no-samples"
        | "--registry-mirror" | "--registry-ca" => first == "install",
        "--invitation-out" => matches!(first, "install" | "owner-reset"),
        "--backup-folder"
        | "--backup-target"
        | "--backup-credentials-file"
        | "--recovery-kit-out" => configure,
        "--confirm-delete" => first == "uninstall",
        other => configure && PASSTHROUGH.contains(&other),
    }
}

pub fn parse(input: &[String]) -> Result<Args, String> {
    let mut args = Args::default();
    let mut words = input.iter();
    while let Some(word) = words.next() {
        if !word.starts_with("--") {
            args.command.push(word.clone());
            continue;
        }
        let (flag, inline) = match word.split_once('=') {
            Some((flag, value)) => (flag, Some(value.to_owned())),
            None => (word.as_str(), None),
        };
        if flag == "--help" {
            args.command = vec!["help".to_owned()];
            return Ok(args);
        }
        if !COMMANDS.iter().any(|c| {
            c.iter()
                .copied()
                .eq(args.command.iter().map(String::as_str))
        }) {
            return Err(format!(
                "{flag} goes after a command. See iki-personal --help."
            ));
        }
        if !allowed(&args.command, flag) {
            return Err(format!(
                "{} doesn't take {flag}. See iki-personal --help.",
                args.command.join(" ")
            ));
        }
        match flag {
            "--json" => args.json = true,
            "--samples" => args.samples = Some(true),
            "--no-samples" => args.samples = Some(false),
            _ => {
                let value = match inline {
                    Some(value) => value,
                    None => words
                        .next()
                        .cloned()
                        .ok_or_else(|| format!("{flag} needs a value"))?,
                };
                if value.is_empty() {
                    return Err(format!("{flag} needs a value"));
                }
                match flag {
                    "--archive" => args.archive = Some(value.into()),
                    "--cpus" => {
                        args.resources.cpus =
                            u32::try_from(number(flag, &value, MIN_CPUS.into(), 64)?)
                                .map_err(|e| e.to_string())?;
                    }
                    "--memory-gib" => {
                        args.resources.memory_gib = number(flag, &value, MIN_MEMORY_GIB, 512)?;
                    }
                    "--disk-gib" => {
                        args.resources.disk_gib = number(flag, &value, MIN_DISK_GIB, 4096)?;
                    }
                    "--name" => args.name = Some(value),
                    "--email" => args.email = Some(value),
                    "--organization" => args.organization = Some(value),
                    "--invitation-out" => args.invitation_out = Some(value.into()),
                    "--backup-folder" => args.backup_folder = Some(value),
                    "--backup-target" => args.backup_target = Some(value),
                    "--backup-credentials-file" => args.backup_credentials = Some(value.into()),
                    "--recovery-kit-out" => args.recovery_kit_out = Some(value.into()),
                    "--confirm-delete" => args.confirm_delete = Some(value),
                    "--registry-mirror" => args.registry_mirrors.push(value),
                    "--registry-ca" => args.registry_ca = Some(value.into()),
                    _ => {
                        if !crate::guest::safe(&value) {
                            return Err(format!("{flag} {value:?} isn't a plain value"));
                        }
                        args.backup_passthrough.extend([flag.to_owned(), value]);
                    }
                }
            }
        }
    }
    if args.command.is_empty() {
        args.command = vec!["help".to_owned()];
    }
    if !COMMANDS.iter().any(|c| {
        c.iter()
            .copied()
            .eq(args.command.iter().map(String::as_str))
    }) {
        return Err(format!(
            "iki-personal has no command {:?}. See iki-personal --help.",
            args.command.join(" ")
        ));
    }
    if args.backup_folder.is_some() && args.backup_target.is_some() {
        return Err("Give --backup-folder or --backup-target, not both.".to_owned());
    }
    Ok(args)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn argv(line: &str) -> Vec<String> {
        line.split_whitespace().map(str::to_owned).collect()
    }

    #[test]
    fn reads_commands_and_their_flags() {
        let args = parse(&argv(
            "install --name Priya --email=priya@example.org --no-samples --cpus 6",
        ))
        .expect("parsed");
        assert_eq!(args.command, ["install"]);
        assert_eq!(args.email.as_deref(), Some("priya@example.org"));
        assert_eq!(args.samples, Some(false));
        assert_eq!(
            args.resources,
            Resources {
                cpus: 6,
                ..Resources::default()
            }
        );
        let backup = parse(&argv(
            "backup configure --backup-folder /Volumes/Lab/Iki --recovery-kit-out kit.txt --backup-every 6h --keep-daily 30",
        ))
        .expect("parsed");
        assert_eq!(
            backup.backup_passthrough,
            ["--backup-every", "6h", "--keep-daily", "30"]
        );
        assert_eq!(parse(&[]).expect("help").command, ["help"]);
        assert_eq!(
            parse(&argv("status --help")).expect("help").command,
            ["help"]
        );
    }

    /// A shell line's words: whitespace splits them, except inside double quotes.
    fn words(line: &str) -> Vec<String> {
        let mut found = Vec::new();
        let (mut word, mut quoted, mut started) = (String::new(), false, false);
        for c in line.chars() {
            match c {
                '"' => (quoted, started) = (!quoted, true),
                c if c.is_whitespace() && !quoted => {
                    if started {
                        found.push(std::mem::take(&mut word));
                    }
                    started = false;
                }
                c => (word, started) = (word + &c.to_string(), true),
            }
        }
        if started {
            found.push(word);
        }
        found
    }

    #[test]
    fn the_coding_agents_guide_runs_commands_iki_personal_takes() {
        let guides = [
            include_str!("../../../../.agents/skills/iki-install/SKILL.md"),
            include_str!("../../../../docs/guides/install-iki-with-a-coding-agent.md"),
        ];
        let mut checked = 0;
        for guide in guides {
            let joined = guide.replace("\\\n", " ");
            for line in joined.lines() {
                // In a shell block, or quoted inline as `./iki-personal ...`.
                for command in line
                    .split('`')
                    .filter(|s| s.trim_start().starts_with("./iki-personal "))
                {
                    let words = words(command.trim());
                    let parsed = parse(&words[1..]);
                    assert!(parsed.is_ok(), "{command}: {parsed:?}");
                    checked += 1;
                }
            }
        }
        assert!(checked >= 8, "only {checked} iki-personal commands found");
    }

    #[test]
    fn refuses_what_a_command_doesnt_take() {
        for (line, said) in [
            ("start --json", "doesn't take --json"),
            ("install --confirm-delete x", "doesn't take"),
            ("frobnicate", "no command"),
            ("--json status", "goes after a command"),
            ("install --cpus 2", "from 4 to 64"),
            ("install --memory-gib 10", "from 12 to 512"),
            ("install --name", "needs a value"),
            (
                "backup configure --backup-folder /a --backup-target s3://h/b --recovery-kit-out k",
                "not both",
            ),
            ("backup configure --backup-every 1h;reboot", "plain value"),
            ("backup run --keep-daily 3", "doesn't take"),
        ] {
            let refused = parse(&argv(line)).expect_err(line);
            assert!(refused.contains(said), "{line}: {refused}");
        }
    }
}
