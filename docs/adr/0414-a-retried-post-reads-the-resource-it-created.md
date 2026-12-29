# 0414. A retried POST reads the resource it created

- Status: Accepted
- Amended by [0432](0432-keyed-submissions-are-sent-again-under-their-key.md)
- Date: 2026-12-26
- Amends [0027](0027-rest-api-conventions-and-service-accounts.md)
  and [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md)

## Context

A client can lose the answer after Iki has drawn stock, created a sample or
queued a batch. Repeating the work can consume more material or compute.
A name clash cannot tell the client which submission succeeded. A scientist
can also deliberately run the same analysis twice with the same inputs.

## Decision

A POST that creates or launches work accepts an optional `Idempotency-Key`.
The caller chooses a fresh key for each submission and keeps it for retries.
Keys have 1 to 128 visible ASCII characters, excluding commas. A key belongs
to the authenticated user and the operation ID (ADR 0410) for 24 hours.
The request digest covers the path, query and canonical JSON body. Object
order and spacing are immaterial. Array order, the target and the input
values matter.

One route wrapper takes a nonblocking PostgreSQL transaction lock for the
user, operation and key. A concurrent submission gets `409 in_progress`.
The work and its receipt commit together. A rollback leaves the key free.
The receipt holds the key, user, operation, SHA-256 digest, time, HTTP
status and resource type and ID for each result. Response bodies, secrets
and signed links stay out of the receipt. The periodic maintenance task
deletes expired receipts. Expiration applies even between cleanups.

Different input under a committed key gets `422 idempotency_key_reused`.
A matching retry reads the resources with the caller's current permissions.
On success it returns the original status and `Idempotent-Replayed: true`.
A queued export can now be ready. A one-time secret is null on replay.
An inaccessible resource gets the ordinary read error.

OpenAPI names the operations that accept the header. Both SDKs use that
list to select a key once per call, retaining it across retries. The CLI
uses the Python SDK. MCP tools forward an optional `idempotency_key`.
A notebook step names the entry and block. Its work and a table's submitted
rows have permanent identities independent of the HTTP receipt.

## Consequences

A client that may restart saves its key before sending. A correction uses
a fresh key. After 24 hours the client reconciles the work before resubmitting.
Each new create operation supplies a way to read its result under current
access rules. The tests check coverage of every 201 and 202 operation.

Programs can distinguish four conflicts. A duplicate team, project, registry
or mapping name gives `already_exists`, with `existing.id` when the caller can
see it. Repeating a supersession or setting a state already reached gives
`already_done`. A record that needs unlocking gives `locked` and a record
that needs restoring gives `archived`. Clients can act on these codes while
showing the explanation in `detail`.
