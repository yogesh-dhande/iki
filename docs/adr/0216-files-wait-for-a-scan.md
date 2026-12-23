# 0216. Files wait for a scan before use

- Status: Accepted
- Date: 2026-11-25
- Refines: [0036](0036-files-content-addressed-uploads.md), [0044](0044-run-results-are-written-all-or-nothing.md)

## Context

A file can enter a project through an upload, an instrument bucket, a worker or
a bundle. Some instrument files are hundreds of gigabytes. A hash identifies
content but says nothing about what a malware scanner found in it.

## Decision

Keep scan decisions beside the immutable blob. All names for that blob
share its current decision. A registered object is identified by its pinned version
and scanned from the approved bucket. Temporary worker artifacts and checkpoints
have a decision on their own upload and keep their existing retention periods. Worker results take the ordinary file path.

Until a decision exists the state is pending, including for older data.
The task runner streams the verified object to the deployment's scanner.
ClamAV is the default. The deployment can install its own scanner adapter.
A clean decision requires checking the complete stream. An outage leaves
the object pending for retry. The result names the scanner, signatures,
time and finding or reason. Updating signatures affects future scans.
Signature updates apply to future inspections.

Choose the scan ceiling at setup based on the lab's largest data files. The
chart on every cloud and the single-machine installer use the same scan
adapter interface and oversize policy. Bundled clamd defaults to 100 MiB
with `refuse`, so operators explicitly decide before accepting bytes
without a scan. Iki refuses oversize uploads before starting a transfer and
refuses oversize registrations after reading the pinned object's storage
metadata. The upload limits API reports the effective ceiling before transfer.

Operators can raise the bundled ClamAV ceiling below 2 GiB, with sufficient
scanner capacity, or run the chart with a deployment-provided adapter that
can inspect larger objects.
[ClamAV scan limits](https://github.com/Cisco-Talos/clamav/blob/main/docs/man/clamd.conf.5.in)
The signed single-machine installer offers the
bundled scanner. Both setup paths offer an explicit `allow` exception for
objects over the scan ceiling. Iki verifies their identity and records
`not_scanned`, `too_large` and `allow_unscanned`. Other incomplete inspections
remain held. Media type and extension cannot exempt a file.

Each new decision records the size ceiling and oversize policy. The existing
scan recovery task re-evaluates size decisions after the ceiling rises or the
policy changes. It also re-evaluates legacy size decisions once because their
original ceiling is unknown. The task streams the same immutable source if
inspection is now possible. It appends a decision linked to the one it
supersedes. One decision can have one successor for the same source, with
the last decision in the chain governing access. Existing incomplete
decisions for other reasons and infected findings keep their original
review process. With `refuse`, the API stops authorizing access under earlier
size exceptions while re-evaluation runs in the background.

Check permission to see a file before revealing its state. A person can
follow the progress of an upload or registration. Attaching a new upload
waits for the decision. Metadata stays visible while content is held.
Downloads, viewer URLs, file fields, run inputs and results, parsers, restored
checkpoints and bundle exports require a usable decision. The same rule applies
when reading earlier revisions or preparing an already queued job.

**Signed bundle imports.** Iki treats each incoming bundle as private input to
the bundle reader. The bundle limit applies to the uploaded archive and to
the total size of its expanded members. Iki checks the upload size and digest,
the member names, sizes and digests, the manifest signature and the trust
placed in its source. It bounds and validates the structured data it reads.
The signed manifest, signature and source audit lines are private evidence
for verification. Readers and exports use the parsed data.

The destination applies its scan ceiling to each file, including a nested
archive. Before a direct import or move group commits, every distinct file
blob needs a usable local scan decision. This includes reused blobs and
registered versions. The plan names files above the ceiling and distinguishes
a blocker from a permitted exception. A failed import can keep staged bytes
and findings for retry. Only a committed import publishes the new files and
records.

Run clamd in its own Deployment behind a cluster-internal service. Only the
components that perform scans may connect. FreshClam can use the deployment's
signature mirror. Keep network policy default-deny and use a pinned official
image in development and CI. EICAR exercises the real scanner.

## Consequences

Existing content can spend time waiting after an upgrade. The recovery task
retries unfinished scans and rechecks size decisions using the same queue.
Users can retry requests after the new decision is available. Scanning adds
an object read and scanner capacity to plan for.
A person reviewing a large file can distinguish an operator's exception
from a successful inspection.
