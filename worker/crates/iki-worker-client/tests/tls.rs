//! The worker's HTTP client uses AWS-LC and offers hybrid key exchange on the wire.

use std::net::TcpListener;
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use iki_worker_client::agent_config;
use rustls::NamedGroup;
use rustls::server::Acceptor;

#[test]
fn worker_https_uses_aws_lc() {
    let config = agent_config().build();
    let provider = config
        .tls_config()
        .unversioned_rustls_crypto_provider()
        .as_ref()
        .expect("the worker sets its own TLS provider");
    assert_eq!(provider.kx_groups[0].name(), NamedGroup::X25519MLKEM768);
}

#[test]
fn worker_https_offers_hybrid_key_exchange() {
    let timeout = Duration::from_secs(10);
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("https://{}", listener.local_addr().unwrap());
    let (offered, groups) = mpsc::channel();
    let _server = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        stream.set_read_timeout(Some(timeout)).unwrap();
        let mut acceptor = Acceptor::default();
        loop {
            assert_ne!(acceptor.read_tls(&mut stream).unwrap(), 0, "no ClientHello");
            if let Some(accepted) = acceptor.accept().map_err(|(error, _)| error).unwrap() {
                let first_group = accepted
                    .client_hello()
                    .named_groups()
                    .and_then(|groups| groups.first())
                    .copied();
                offered.send(first_group).unwrap();
                break;
            }
        }
    });
    let agent = agent_config()
        .proxy(None)
        .timeout_global(Some(timeout))
        .build()
        .new_agent();
    // The test server closes after reading the ClientHello. It never sends a certificate.
    assert!(agent.get(url).call().is_err());
    assert_eq!(
        groups.recv_timeout(timeout).unwrap(),
        Some(NamedGroup::X25519MLKEM768)
    );
}
