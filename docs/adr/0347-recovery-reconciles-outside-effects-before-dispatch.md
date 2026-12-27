# 0347. Recovery reconciles outside effects before dispatch

- Status: Accepted (amended by [0418](0418-a-recovery-receipt-a-later-release-wrote-is-read.md): receipts are versioned and read by the fields a release knows; one it can't read is an unresolved item)
- Date: 2026-12-03
- Builds on [0344](0344-deployment-migrations-start-from-a-verified-recovery-point.md)
  and [0345](0345-operators-can-replay-deployment-usage.md)

## Context

A database restored to an earlier point can show work as queued or
in progress after a worker or outside system acted on it. Letting the
restored scheduler decide from its own state can repeat those effects.
A timeout, a missing receipt or an incomplete log cannot establish
that an external operation did not happen.

## Decision

The operator fences the old deployment before restoring. On the isolated
copy, the restore check enters recovery mode before inspecting recovered
data. A deployment-wide pause stops scheduling, maintenance, dispatch and
outgoing deliveries. Web sign-in, reads and export tasks continue once
the copy can be served. Recovery and read-only mode have independent
admission checks, reasons and audit records.

Capture unresolved work before people or processes use the restored
copy. Match it by stable attempt, delivery, message and outside job
identifiers. Capture outstanding setup builds, workflow continuations
and trigger firings as well. A restored schedule can otherwise create
a new attempt ID for work the source already scheduled. Retain independent acknowledgements in the deployment's
versioned object storage, alongside the database recovery point but
outside its transaction history. A worker report identifies the attempt
that ran. A successful delivery acknowledgement identifies what the
receiver accepted. Outside HTTP requests retain an operation ID and an
idempotency key hash when one was supplied. Receipts contain only
correlation references, status and time. They omit request and response
bodies, credentials and result data. A loss of the receipt store leaves
missing evidence, never a negative acknowledgement.

An operator uses provider records for unfinished or opaque operations.
They settle each item as already acted or safe to resume and record the
provider reference and their reason. Iki only resumes a held worker
attempt when the evidence says it can run safely. A known outside write
prevents replay even if a worker report is missing. When an attempt
finished outside but the restore lacks its results, Iki records why the
run was held rather than manufacturing results or emitting new
completion deliveries. A restored outside job identified as still
pending can resume polling its existing ID. Any unresolved item blocks
resume unless explicitly listed and accepted, with a reason. Acceptance
holds work from replay and remains visible in the audit history.

Recovery does not rewrite usage pages or change the object versions
named by the restored records. Recover and verify those versions as in
ADR 0344, and replay or correct usage as in ADR 0345.

## Consequences

A provider with no independent acknowledgement requires an operator
decision. Raw network tunnels cannot reveal what an encrypted request
did. Operators can use worker, receiver or connector logs to settle
those items. Rapid recovery still requires a tested data copy, an
isolated former deployment and access to receipts and outside systems.

See the [disaster recovery runbook](../disaster-recovery.md).
