# 0437. Recovery receipts share a report deadline

- Status: Accepted
- Date: 2026-12-29
- Builds on [0347](0347-recovery-reconciles-outside-effects-before-dispatch.md)
  and [0418](0418-a-recovery-receipt-a-later-release-wrote-is-read.md)

## Context

A worker can report many runs together. Completion holds the job and
run locks while Iki writes an independent receipt for each attempt.
Sending email also holds a lock on the notification. A slow store can
keep a cancellation or a change to read-only mode waiting behind those
writes.

## Decision

Iki writes the receipts while the transaction is open. The evidence
in object storage survives a restore to a point before the database
commit. A queued database task alone would share the fate of the
commit.

Each receipt gets one storage request with one-second connect and read
timeouts. S3 and S3-compatible stores use the same client as cleanup.
Google Cloud Storage applies the timeouts and disables retries on the
conditional upload. Both stores keep the first receipt for each key.

Successful and failed worker reports each get three seconds to start
receipt writes across the whole pack. Iki checks one monotonic deadline
before each write, starting with the job the worker leased. A request
already in flight finishes under its own timeouts. A single email or
webhook acknowledgement uses the same request limits.

## Consequences

A storage failure leaves the live result intact. Iki logs
`recovery_receipt_unavailable` for a failed write. When the deadline
expires, one warning names the leased job, the first attempt skipped
and the number skipped. After a restore, work with missing evidence
stays unresolved until reconciliation or an operator settles it under
the recovery rules.
