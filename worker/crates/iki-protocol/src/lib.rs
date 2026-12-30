//! Wire types for the Iki worker protocol (ADR 0010, ADR 0043).
//!
//! - [`RunInput`] and [`RunOutput`]: what the worker receives when it leases a run and what the
//!   command writes (`output.json`). Both follow schemas in `spec/`. The command’s `input.json` contains only
//!   the job ID, timeout and resource limits from the worker’s lease.
//! - The request and response bodies of the `/worker/v2` API, from its description
//!   (`worker-openapi.json`, beside this crate), its [`paths`], and the
//!   [`PROTOCOL_VERSION`] they're under.
//!
//! The types are generated (`make protocol`), and CI fails if they drift from the
//! server's. Unknown fields are ignored and unknown enum values read as `Unknown`, so a
//! worker keeps working against a newer server of the same protocol version. A worker and
//! a server of different versions tell each other so, and the worker stops (ADR 0441).

#[rustfmt::skip]
#[allow(missing_docs, clippy::all, clippy::pedantic)]
mod generated;

pub use generated::*;

pub mod globs;

/// Fills a path's `{placeholders}` from [`paths`], in order.
///
/// ```
/// use iki_protocol::{fill, paths};
/// assert_eq!(
///     fill(paths::JOBS_UPLOADS_PARTS, &["j1", "u2"]),
///     "/worker/v2/jobs/j1/uploads/u2/parts",
/// );
/// ```
#[must_use]
pub fn fill(path: &str, values: &[&str]) -> String {
    let mut out = String::with_capacity(path.len());
    let mut values = values.iter();
    let mut rest = path;
    while let Some(start) = rest.find('{') {
        out.push_str(&rest[..start]);
        let Some(end) = rest[start..].find('}') else {
            break;
        };
        out.push_str(values.next().copied().unwrap_or_default());
        rest = &rest[start + end + 1..];
    }
    out.push_str(rest);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fill_replaces_placeholders_in_order() {
        assert_eq!(fill(paths::JOBS_LOGS, &["abc"]), "/worker/v2/jobs/abc/logs");
        assert_eq!(fill(paths::LEASE, &[]), "/worker/v2/lease");
    }

    #[test]
    fn paths_carry_the_protocol_version() {
        assert!(paths::REGISTER.starts_with(&format!("/worker/v{PROTOCOL_VERSION}/")));
    }

    #[test]
    fn run_input_reads_the_server_payload() {
        let input: RunInput = serde_json::from_value(serde_json::json!({
            "apiVersion": "iki/v1",
            "kind": "RunInput",
            "run": {
                "id": "r", "hrid": "RUN-1", "attempt": 1, "action": "iki/protein.fold",
                "plugin": {"name": "iki/protein", "version": "1.0.0", "sha": null},
                "project": "p",
            },
            "job": {
                "id": "j", "lease_token": "t", "lease_expires_at": "2026-01-01T00:00:00Z",
                "heartbeat_every": 20, "timeout": 3600, "resources": {"cpu": 0.5},
                "added_later": true,
            },
            "command": ["python", "fold.py"],
            "environment": "default",
            "params": {"seed": 1},
            "inputs": {"protein": [{
                "id": "e", "hrid": "PRO-1", "type": "iki/protein.Protein",
                "types": ["iki/protein.Protein", "iki/core.Sequence", "iki/core.Entity"],
                "roles": {"residues": {"field": "sequence", "alphabet": "protein"}},
                "schema_version": 1, "revision": 2, "values": {"name": "abl"},
            }]},
        }))
        .unwrap();
        assert_eq!(input.api_version, RunInputApiVersion::IkiV1);
        assert_eq!(input.run.plugin.sha, None);
        assert_eq!(input.job.resources.cpu, Some(0.5));
        assert_eq!(input.inputs["protein"][0].r#type, "iki/protein.Protein");
        assert_eq!(input.inputs["protein"][0].types[1], "iki/core.Sequence");
    }

    #[test]
    fn run_output_writes_camel_case_and_skips_what_is_unset() {
        let output = RunOutput {
            api_version: RunOutputApiVersion::IkiV1,
            kind: RunOutputKind::RunOutput,
            updates: None,
            holds: None,
            creates: None,
            creates_file: None,
            park: None,
            metrics: Some([("score".to_owned(), 0.9)].into()),
            messages: None,
        };
        assert_eq!(
            serde_json::to_value(&output).unwrap(),
            serde_json::json!({"apiVersion": "iki/v1", "kind": "RunOutput", "metrics": {"score": 0.9}}),
        );
    }

    #[test]
    fn unknown_enum_values_read_as_unknown() {
        let state: UploadOutState = serde_json::from_str("\"quarantined\"").unwrap();
        assert_eq!(state, UploadOutState::Unknown);
        assert!(serde_json::from_str::<RunOutputKind>("\"Other\"").is_err());
    }
}
