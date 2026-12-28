# 0423. A copy of the audit log reconciles by event ID

- Status: Accepted
- Date: 2026-12-27
- Amends: [0025](0025-append-only-audit-log-and-database-roles.md) (what
  each line of the `iki.audit` stream carries) and
  [0378](0378-a-whole-project-moves-in-its-bundle-with-its-history.md)
  (what a bundle says of the audit events it carries)

## Context

The audit table is append-only, and every event reaches the `iki.audit` log
stream once it commits (ADR 0025). The lab's SIEM or log archive keeps its
own copy outside the database. That copy is what shows a database
administrator's change: the trigger stops everyone else, but a superuser
can turn it off. A bundle's `audit.ndjson` carries a project's events, signed
when it's exported (ADR 0378).

A copy outside the database protects the record only if someone can compare
it with what Iki holds. The comparison has to say three things: whether each
event is the same on both sides, which events one side has and the other
lacks, and which absences are expected because the other side was read
before the event committed. It also has to work years later, from a bundle
and the copy alone, without the deployment.

## Decision

**Each line of the stream carries the event's database time and digest.**
`occurred_at` is the row's time, from the database's clock. `event_sha256`
is the SHA-256 of the event's RFC 8785 canonical JSON. The digested form is
the event exactly as `audit.ndjson` carries it: its ID, time, action, actor
by ID with their email and name, project name, agent by ID, channel,
target, data and request ID. The line also carries each of those, so the
digest can be worked out again from the line. The client's address and
OAuth client stay on the line but outside the digest, because a bundle
never carries them. Revisions keep their own stream receipts (ADR 0025).

**A bundle says which events it carries.** `bundle.json`'s `audit` gives
its scope, when its one read of the database began (`through`, the
snapshot transaction's start), and how many events it carries.

- With `project`, it carries every event of the project, and every event
  about one of its records, registry entries or runs.
- With `selection`, it carries the events about what goes, its folders and
  container counts included.

The signature covers `audit` with the rest of `bundle.json`.

**The comparison goes by event ID, and is one function.** Reading a bundle
and reading the database both use it. It puts the copy on disk, then reads
the other side's events one at a time, so its memory stays fixed however
long the log.

- **Matched:** the event is on both sides, and the copy's line digests to its
  own `event_sha256`, which is also the event's digest.
- **Changed:** the event is on both sides, but a digest differs, or the copy
  has it twice with different digests.
- **Not in the copy:** the other side has the event and the copy doesn't.
- **Missing:** the copy logged an event in scope before `through`, and the
  other side doesn't have it.
- **Later:** the copy logged an absent event at or after `through`. It may
  have committed after the read, so it counts as later, not missing.

`iki bundle reconcile BUNDLE COPY` reconciles a bundle offline, with no
server, Django or database, on every Python the CLI supports. The canonical
form, the digest and the comparison live in iki-spec beside the offline
bundle reader, and the server and the CLI both use them, so there is one
implementation. It reconciles the events the source recorded. Events a
bundle carries from another deployment reconcile against that deployment's
copy. `iki-server reconcile_audit COPY` reconciles the database, for the
events that occurred in the copy's window or from `--from` to `--to`, and
optionally for one project.

## Consequences

- A lab can show an inspector that its retained copy and a bundle, or the
  database, hold the same events, and list each one that differs.
- The bundle's `through` is a database time and a line's `timestamp` an
  application server's. Both are the deployment's clocks, kept in step by
  its time service. A line logged within that skew of `through` may be
  counted as missing when it committed after the read. The report names it
  with its times.
- A copy that starts after the deployment did reconciles only from its first
  event on. What came before rests on the database and the bundles.
- Adding a field to the digested form changes every digest. A later change
  to it is a new version of `audit.ndjson`'s line, with its own reading.

## Alternatives considered

- **Signed hourly checkpoints over the audit rows.** A root over a window
  doesn't check a project's subset of it. Commit windows also miss
  transactions that commit late. Reconciling with the lab's own copy answers
  what the copy can answer now. Checkpoints come back if an obligation needs
  an attestation the copy can't give.
- **A hash chain through the events.** ADR 0025 rejected it: it serializes
  every write. The copy outside the database gives the assurance without
  that cost, once it can be reconciled.
- **Digest only the IDs.** That says nothing about changed values, which is
  what a database administrator's change would be.
