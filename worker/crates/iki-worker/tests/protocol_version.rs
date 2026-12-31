//! A worker that meets a server speaking another version of the worker protocol stops
//! when it registers, saying why, before it leases anything (ADR 0441).

#[cfg(test)]
mod tests {
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpListener;
    use std::process::Command;
    use std::sync::mpsc;
    use std::thread;

    /// Starts a worker against a server answering every request with `status` and `reply`.
    /// Returns what the worker printed, and the requests the server got.
    fn start_against(status: u16, reply: &'static str) -> (String, Vec<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let (seen, requests) = mpsc::channel::<String>();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(mut stream) = stream else { return };
                let mut reader = BufReader::new(stream.try_clone().unwrap());
                let mut request = String::new();
                let _ = reader.read_line(&mut request);
                let mut length = 0;
                loop {
                    let mut line = String::new();
                    if reader.read_line(&mut line).unwrap_or(0) == 0 || line == "\r\n" {
                        break;
                    }
                    if let Some((name, value)) = line.split_once(':')
                        && name.eq_ignore_ascii_case("content-length")
                    {
                        length = value.trim().parse().unwrap_or(0);
                    }
                }
                // Read the whole request before answering: closing a socket with unread
                // data resets the connection, and the worker could lose the reply.
                let mut body = vec![0; length];
                let _ = reader.read_exact(&mut body);
                let _ = seen.send(request.trim().to_owned());
                let _ = write!(
                    stream,
                    "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n\
                     Content-Length: {}\r\nConnection: close\r\n\r\n{reply}",
                    reply.len()
                );
            }
        });
        let dir =
            std::env::temp_dir().join(format!("iki-protocol-{}-{status}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let ran = Command::new(env!("CARGO_BIN_EXE_iki-worker"))
            .arg("start")
            .env_clear()
            .env("PATH", std::env::var_os("PATH").unwrap_or_default())
            .env("IKI_URL", &url)
            .env("IKI_ALLOW_HTTP", "1")
            .env("IKI_REGISTRATION_TOKEN", "iki_wreg_test")
            .env("IKI_WORKER_CACHE", dir.join("cache"))
            .env("IKI_WORK_DIR", dir.join("work"))
            .env("IKI_WORKER_MEMORY", "1Gi")
            .env("IKI_WORKER_CPU", "1")
            .env("IKI_WORKER_SCRATCH_DISK", "1Gi")
            .output()
            .unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert!(!ran.status.success());
        let stderr = String::from_utf8_lossy(&ran.stderr).into_owned();
        (stderr, requests.try_iter().collect())
    }

    #[test]
    fn a_worker_stops_at_a_server_from_before_its_protocol() {
        // A server from before it has none of its routes.
        let (stderr, requests) = start_against(404, "<h1>Not Found</h1>");
        assert!(
            stderr.contains("it has no version 2 of the worker protocol"),
            "{stderr}"
        );
        assert!(stderr.contains("upgrade the server"), "{stderr}");
        assert_eq!(requests, ["POST /worker/v2/register HTTP/1.1"]);
    }

    #[test]
    fn a_worker_stops_at_a_server_that_says_it_speaks_an_older_protocol() {
        let (stderr, requests) = start_against(
            409,
            r#"{"code": "server_outdated", "protocol": 1, "detail": "This server speaks version 1 of the worker protocol, and this iki-worker speaks version 2: it's newer than the server. Upgrade the server, or run the iki-worker release the server comes with."}"#,
        );
        assert!(
            stderr.contains("This server speaks version 1 of the worker protocol"),
            "{stderr}"
        );
        assert_eq!(requests, ["POST /worker/v2/register HTTP/1.1"]);
    }
}
