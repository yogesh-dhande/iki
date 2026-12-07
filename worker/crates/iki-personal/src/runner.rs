//! The programs iki-personal runs on the laptop: limactl, wsl.exe and the host's own
//! tools. Everything goes through [`Runner`], so tests see exactly what would run.

use std::io::Write;
use std::process::{Command, Stdio};

/// What to do with a program's output.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    /// Keep it, for iki-personal to read. Nothing reaches the terminal.
    Capture,
    /// Show it as it comes: the guest installer's progress.
    Show,
}

/// One program to run, with its arguments, extra environment and input.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Cmd {
    pub program: String,
    pub args: Vec<String>,
    pub env: Vec<(String, String)>,
    /// Bytes for its standard input; it gets none otherwise.
    pub stdin: Option<Vec<u8>>,
    pub mode: Mode,
}

impl Cmd {
    pub fn new(program: impl Into<String>, args: &[&str]) -> Self {
        Self {
            program: program.into(),
            args: args.iter().map(|a| (*a).to_owned()).collect(),
            env: Vec::new(),
            stdin: None,
            mode: Mode::Capture,
        }
    }

    #[must_use]
    pub fn arg(mut self, value: impl Into<String>) -> Self {
        self.args.push(value.into());
        self
    }

    #[must_use]
    pub fn args<S: Into<String>>(mut self, values: impl IntoIterator<Item = S>) -> Self {
        self.args.extend(values.into_iter().map(Into::into));
        self
    }

    #[must_use]
    pub fn env(mut self, key: &str, value: impl Into<String>) -> Self {
        self.env.push((key.to_owned(), value.into()));
        self
    }

    #[must_use]
    pub fn stdin(mut self, input: Vec<u8>) -> Self {
        self.stdin = Some(input);
        self
    }

    #[must_use]
    pub fn show(mut self) -> Self {
        self.mode = Mode::Show;
        self
    }

    /// The command as a person would read it, without its input.
    #[cfg(test)]
    pub fn display(&self) -> String {
        std::iter::once(self.program.as_str())
            .chain(self.args.iter().map(String::as_str))
            .collect::<Vec<_>>()
            .join(" ")
    }
}

/// What a program did.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Ran {
    pub code: i32,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

impl Ran {
    pub fn ok(&self) -> bool {
        self.code == 0
    }

    pub fn text(&self) -> String {
        String::from_utf8_lossy(&self.stdout).into_owned()
    }

    /// The last lines of its errors, to say why it failed.
    pub fn why(&self) -> String {
        let text = String::from_utf8_lossy(&self.stderr);
        let lines: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty()).collect();
        lines[lines.len().saturating_sub(4)..].join(" ")
    }
}

/// Runs programs. Tests use a recording fake.
pub trait Runner {
    /// Runs `cmd` to the end.
    fn run(&self, cmd: &Cmd) -> Result<Ran, String>;
    /// Starts `cmd` in the background, with no window and no terminal, to outlive
    /// iki-personal: WSL keeps the guest running only while a session is open.
    fn spawn(&self, cmd: &Cmd) -> Result<(), String>;
}

/// Runs programs for real.
pub struct System;

fn command(cmd: &Cmd) -> Command {
    let mut command = Command::new(&cmd.program);
    command.args(&cmd.args);
    for (key, value) in &cmd.env {
        command.env(key, value);
    }
    command
}

impl Runner for System {
    fn run(&self, cmd: &Cmd) -> Result<Ran, String> {
        let mut command = command(cmd);
        command.stdin(if cmd.stdin.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        });
        if cmd.mode == Mode::Capture {
            command.stdout(Stdio::piped()).stderr(Stdio::piped());
        }
        let mut child = command
            .spawn()
            .map_err(|e| format!("couldn't run {}: {e}", cmd.program))?;
        if let Some(input) = &cmd.stdin {
            let mut pipe = child.stdin.take().ok_or("no input pipe")?;
            let input = input.clone();
            // Written from a thread of its own: a program that answers before reading all
            // its input would otherwise wait on us while we wait on it.
            let writer = std::thread::spawn(move || {
                let written = pipe.write_all(&input);
                drop(pipe);
                written
            });
            let output = child
                .wait_with_output()
                .map_err(|e| format!("{} failed: {e}", cmd.program))?;
            writer
                .join()
                .map_err(|_| format!("couldn't write to {}", cmd.program))?
                .map_err(|e| format!("couldn't write to {}: {e}", cmd.program))?;
            return Ok(Ran {
                code: output.status.code().unwrap_or(-1),
                stdout: output.stdout,
                stderr: output.stderr,
            });
        }
        let output = child
            .wait_with_output()
            .map_err(|e| format!("{} failed: {e}", cmd.program))?;
        Ok(Ran {
            code: output.status.code().unwrap_or(-1),
            stdout: output.stdout,
            stderr: output.stderr,
        })
    }

    fn spawn(&self, cmd: &Cmd) -> Result<(), String> {
        #[cfg(windows)]
        {
            let started = self.run(&detached(cmd)?)?;
            if started.code != 0 {
                return Err(format!(
                    "couldn't start {}: {}",
                    cmd.program,
                    String::from_utf8_lossy(&started.stderr).trim()
                ));
            }
            Ok(())
        }
        #[cfg(not(windows))]
        {
            command(cmd)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .map(drop)
                .map_err(|e| format!("couldn't start {}: {e}", cmd.program))
        }
    }
}

/// How Windows starts a program that outlives iki-personal. A child started directly
/// inherits every inheritable handle iki-personal holds, among them the pipes a caller
/// reads its output from, so a program left running would hold them open and the caller
/// would wait for their end forever. `Start-Process` starts it through the shell, which
/// hands down no handles, with no window. The program and its command line travel in the
/// environment, as the facts probe's path does, so nothing needs `PowerShell`'s quoting.
#[cfg(any(windows, test))]
pub fn detached(cmd: &Cmd) -> Result<Cmd, String> {
    let quoted = cmd
        .args
        .iter()
        .map(|arg| {
            if arg.contains('"') || arg.ends_with('\\') {
                Err(format!(
                    "can't pass {arg:?} to a program started on its own"
                ))
            } else if arg.is_empty() || arg.contains([' ', '\t']) {
                Ok(format!("\"{arg}\""))
            } else {
                Ok(arg.clone())
            }
        })
        .collect::<Result<Vec<_>, _>>()?;
    let mut started = Cmd::new(
        "powershell.exe",
        &[
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Start-Process -FilePath $env:IKI_PERSONAL_START -WindowStyle Hidden \
             -ArgumentList $env:IKI_PERSONAL_START_ARGUMENTS",
        ],
    );
    started.env.clone_from(&cmd.env);
    Ok(started
        .env("IKI_PERSONAL_START", cmd.program.clone())
        .env("IKI_PERSONAL_START_ARGUMENTS", quoted.join(" ")))
}

#[cfg(test)]
pub mod fake {
    //! A runner that records what would run and answers from a script.

    use std::cell::RefCell;

    use super::{Cmd, Ran, Runner};

    type Answer = Box<dyn Fn(&Cmd) -> Option<Ran>>;

    /// Records every command; the first matching answer replies, or success otherwise.
    #[derive(Default)]
    pub struct Fake {
        pub ran: RefCell<Vec<Cmd>>,
        pub spawned: RefCell<Vec<Cmd>>,
        answers: RefCell<Vec<Answer>>,
    }

    impl Fake {
        pub fn new() -> Self {
            Self::default()
        }

        /// Replies `stdout` with status `code` to commands whose display contains `pattern`.
        pub fn answer(&self, pattern: &str, code: i32, stdout: &str) -> &Self {
            let pattern = pattern.to_owned();
            let stdout = stdout.as_bytes().to_vec();
            self.answers.borrow_mut().push(Box::new(move |cmd| {
                cmd.display().contains(&pattern).then(|| Ran {
                    code,
                    stdout: stdout.clone(),
                    stderr: if code == 0 {
                        Vec::new()
                    } else {
                        b"it failed".to_vec()
                    },
                })
            }));
            self
        }

        pub fn commands(&self) -> Vec<String> {
            self.ran.borrow().iter().map(Cmd::display).collect()
        }
    }

    impl Runner for Fake {
        fn run(&self, cmd: &Cmd) -> Result<Ran, String> {
            self.ran.borrow_mut().push(cmd.clone());
            for answer in self.answers.borrow().iter() {
                if let Some(ran) = answer(cmd) {
                    return Ok(ran);
                }
            }
            Ok(Ran::default())
        }

        fn spawn(&self, cmd: &Cmd) -> Result<(), String> {
            self.spawned.borrow_mut().push(cmd.clone());
            Ok(())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{Cmd, detached};

    #[test]
    fn a_program_left_running_on_windows_starts_through_the_shell_with_no_handles() {
        let keep_alive = Cmd::new(
            "wsl.exe",
            &[
                "-d",
                "Iki",
                "--exec",
                "/bin/bash",
                "-c",
                "exec -a iki-keep-alive sleep infinity",
            ],
        )
        .env("WSL_UTF8", "1");
        let started = detached(&keep_alive).unwrap();
        assert_eq!(started.program, "powershell.exe");
        assert!(
            started
                .args
                .last()
                .unwrap()
                .starts_with("Start-Process -FilePath $env:")
        );
        let env = |key: &str| {
            started
                .env
                .iter()
                .find(|(k, _)| k == key)
                .map(|(_, v)| v.as_str())
        };
        assert_eq!(env("WSL_UTF8"), Some("1"));
        assert_eq!(env("IKI_PERSONAL_START"), Some("wsl.exe"));
        // One argument with spaces stays one argument on wsl.exe's command line.
        assert_eq!(
            env("IKI_PERSONAL_START_ARGUMENTS"),
            Some(r#"-d Iki --exec /bin/bash -c "exec -a iki-keep-alive sleep infinity""#)
        );
        // Nothing that Windows' command-line rules would read differently passes.
        assert!(detached(&Cmd::new("wsl.exe", &["say \"hi\""])).is_err());
        assert!(detached(&Cmd::new("wsl.exe", &[r"C:\Iki\"])).is_err());
    }
}
