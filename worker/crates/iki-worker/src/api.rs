//! Retries and test doubles for the compute worker's shared API client.

use std::thread;
use std::time::Instant;

#[cfg(test)]
use std::time::Duration;

pub use iki_worker_client::{Api, Error, agent_config, backoff};

#[cfg(test)]
use std::sync::Arc;

/// Whether a refusal says the server speaks another version of the worker protocol (ADR
/// 0441): nothing this worker asks of it will work, so it stops.
pub(crate) fn another_protocol(code: &str) -> bool {
    matches!(code, "worker_outdated" | "server_outdated")
}

/// Calls `call` until it succeeds, fails for a reason trying again won't fix, or
/// `deadline` passes, waiting a little longer each time.
pub fn retrying<T>(
    deadline: Instant,
    mut call: impl FnMut() -> Result<T, Error>,
) -> Result<T, Error> {
    let mut attempt = 0;
    loop {
        attempt += 1;
        match call() {
            Err(Error::Transient(detail)) => {
                let wait = backoff(attempt);
                if Instant::now() + wait > deadline {
                    return Err(Error::Transient(detail));
                }
                crate::say::warn(
                    "A call to the server failed; trying again.",
                    &[("detail", &detail), ("in_seconds", &wait.as_secs())],
                );
                thread::sleep(wait);
            }
            done => return done,
        }
    }
}

/// Retry only the same report, with the same lease token. A watch or heartbeat
/// can learn that the attempt ended while we were backing off.
pub(crate) fn reporting<T>(
    deadline: Instant,
    lost: impl Fn() -> bool,
    mut send: impl FnMut() -> Result<T, Error>,
) -> Result<T, Error> {
    retrying(deadline, || {
        if lost() {
            return Err(Error::Stale("The worker no longer holds this job.".into()));
        }
        match send() {
            Err(Error::Refused {
                status: 409,
                code,
                detail,
                ..
            }) if matches!(
                code.as_str(),
                "deployment_read_only" | "deployment_recovery_mode"
            ) =>
            {
                Err(Error::Transient(detail))
            }
            result => result,
        }
    })
}

/// A stand-in server for tests: it answers each request with what `answer` says for its
/// path and JSON body (a status and a JSON body), and counts them.
#[cfg(test)]
pub(crate) fn serving(
    answer: impl Fn(&str, &serde_json::Value) -> (u16, serde_json::Value) + Send + Sync + 'static,
) -> (Api, Arc<std::sync::atomic::AtomicUsize>) {
    use std::io::{BufRead, BufReader, Read, Write};
    use std::sync::atomic::{AtomicUsize, Ordering};
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let calls = Arc::new(AtomicUsize::new(0));
    let counted = Arc::clone(&calls);
    let answer = Arc::new(answer);
    thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { return };
            let answer = Arc::clone(&answer);
            let counted = Arc::clone(&counted);
            thread::spawn(move || {
                let mut reader = BufReader::new(stream.try_clone().unwrap());
                let mut request = String::new();
                let _ = reader.read_line(&mut request);
                let path = request.split(' ').nth(1).unwrap_or_default().to_owned();
                let mut length = 0;
                loop {
                    let mut line = String::new();
                    if reader.read_line(&mut line).unwrap_or(0) == 0 || line == "\r\n" {
                        break;
                    }
                    if let Some((k, v)) = line.split_once(':')
                        && k.eq_ignore_ascii_case("content-length")
                    {
                        length = v.trim().parse().unwrap();
                    }
                }
                let mut body = vec![0; length];
                let _ = reader.read_exact(&mut body);
                let body = serde_json::from_slice(&body).unwrap_or(serde_json::Value::Null);
                counted.fetch_add(1, Ordering::SeqCst);
                let (status, reply) = answer(&path, &body);
                let reply = reply.to_string();
                let _ = write!(
                    stream,
                    "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n\
                     Content-Length: {}\r\nConnection: close\r\n\r\n{reply}",
                    reply.len()
                );
            });
        }
    });
    (Api::new(&url, "token"), calls)
}

/// A stand-in server that answers each request with the next of `answers`, then the last
/// again, whatever it asks.
#[cfg(test)]
pub(crate) fn answering(
    answers: Vec<(u16, serde_json::Value)>,
) -> (Api, Arc<std::sync::atomic::AtomicUsize>) {
    let next = std::sync::Mutex::new(0usize);
    serving(move |_, _| {
        let mut n = next.lock().unwrap();
        let found = answers[(*n).min(answers.len() - 1)].clone();
        *n += 1;
        found
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backoff_doubles_up_to_thirty_seconds_with_some_spread() {
        for (attempt, base) in [(1, 1000), (2, 2000), (3, 4000), (6, 30_000), (40, 30_000)] {
            let wait = backoff(attempt).as_millis();
            assert!(
                wait >= base * 4 / 5 && wait <= base * 6 / 5,
                "{attempt}: {wait}"
            );
        }
    }

    #[test]
    fn retrying_stops_on_errors_that_wont_go_away() {
        let mut calls = 0;
        let result: Result<(), Error> = retrying(Instant::now() + Duration::from_secs(60), || {
            calls += 1;
            Err(Error::Stale("gone".into()))
        });
        assert_eq!(result, Err(Error::Stale("gone".into())));
        assert_eq!(calls, 1);
    }

    #[test]
    fn a_write_window_cannot_extend_the_report_deadline_or_revive_a_lost_lease() {
        let paused = Error::Refused {
            status: 409,
            code: "deployment_read_only".into(),
            detail: "paused".into(),
            body: serde_json::Value::Null,
        };
        let deadline = Instant::now();
        let error = reporting::<()>(deadline, || false, || Err(paused.clone())).unwrap_err();
        assert!(matches!(error, Error::Transient(_)));
        let later = deadline + Duration::from_secs(60);
        let error = reporting(later, || true, || Ok(())).unwrap_err();
        assert!(matches!(error, Error::Stale(_)));
        for error in [
            Error::Stale("gone".into()),
            Error::Unauthorized("revoked".into()),
            Error::Refused {
                status: 409,
                code: "refused".into(),
                detail: "invalid".into(),
                body: serde_json::Value::Null,
            },
        ] {
            let mut calls = 0;
            let result = reporting::<()>(
                later,
                || false,
                || {
                    calls += 1;
                    assert_eq!(calls, 1);
                    Err(error.clone())
                },
            );
            assert_eq!(result, Err(error));
        }
    }

    #[test]
    fn retrying_gives_up_at_the_deadline() {
        let mut calls = 0;
        let result: Result<(), Error> = retrying(Instant::now(), || {
            calls += 1;
            Err(Error::Transient("down".into()))
        });
        assert_eq!(result, Err(Error::Transient("down".into())));
        assert_eq!(calls, 1);
    }
}
