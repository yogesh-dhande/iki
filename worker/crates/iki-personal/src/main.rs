//! iki-personal: Iki for one person on a Mac or Windows laptop. It makes a Linux guest of
//! Iki's own, installs Iki in it with the one-machine installer, and runs it there, on the
//! laptop's loopback only (ADR 0376).

mod app;
mod cli;
mod facts;
mod guest;
mod personal;
mod plan;
mod release;
mod runner;

use std::io::Write;
use std::process::ExitCode;

fn main() -> ExitCode {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let mut out = std::io::stdout();
    let result = cli::parse(&argv).and_then(|args| app::run(&args, &runner::System, &mut out));
    match result {
        Ok(code) => ExitCode::from(u8::try_from(code).unwrap_or(1)),
        Err(message) => {
            let _ = out.flush();
            let _ = writeln!(std::io::stderr(), "iki-personal: {message}");
            ExitCode::from(2)
        }
    }
}
