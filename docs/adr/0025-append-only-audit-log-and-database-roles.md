# 0025. An append-only audit log, and an app role that can't change the schema

- Status: Accepted
- Date: 2026-11-09
- Refines: [0003](0003-roles-and-permissions.md),
  [0005](0005-postgres-only-data-infrastructure.md),
  [0024](0024-project-access-and-org-admin-boundaries.md)

## Context

Enterprises need to answer "who did what, when, and from where", and to
trust that the answer hasn't been edited. ADR 0024 promised that an Org
Admin reading a project's data is recorded. And a bug or a compromised web
pod must not be able to rewrite history or change the database schema.

## Decision

**Every change, sign-in and setup step writes its audit history** in the
same transaction. A record change writes its numbered revision (ADR 0035).
An action such as signing or checking a date rule also has its own event.
The log reads both sources and keeps each source's ID. A record edit needs
just its revision.

- An event records:
  - the action (a fixed list, such as `project.role_granted`);
  - the actor and their email at the time;
  - the channel: web, API, MCP, command line or system;
  - the target and its name at the time;
  - the project and team, where there is one;
  - details, which never include secrets;
  - the request ID and the client address.
- Sign-ins are recorded, and so are sign-ins that the identity provider
  authenticated but Iki refused, such as an email conflict.
- Failed or forged OAuth callbacks are only logged, not audited. Anyone can
  send one, and an unauthenticated caller must not be able to grow the
  audit log.

**PostgreSQL supplies event and signature times.** New audit events and
ordinary revisions use statement time. Signing reads database wall time once
for the document and its signature row. Revision numbers establish sequence.
Readiness warns about clock skew without interrupting service. Operators
[synchronize and monitor the clocks](../installer.md#check-the-machine-and-see-the-plan).

**A run has one final outcome in the audit log.** The same transaction
records the outcome and ends the run. An action run names its launcher,
final attempt and worker where present, error code and reproduction verdict.
A retry keeps the run open. Reuse can finish a run without an attempt.
An imported outcome identifies its bundle. The log excludes worker messages
and reproduction differences. Workflow runs record their own outcome.

Automatic approval decisions, move retries and inventory reconciliation
starts identify the work they concern. A setup role grant and its completion
share the grant identifier. Purge completion preserves the requester and
reason alongside the executing service.

**Nobody can change or delete audit events.**

- **Grants:** the app's database role may only INSERT and SELECT audit rows.
- **Trigger:** refuses UPDATE, DELETE and TRUNCATE from every role, including
  the table's owner. Removing it takes a migration, which is reviewed and
  recorded like any other change.
- **Retention:** events are kept for as long as the installation exists.

Every table declared `APPEND_ONLY` has both row and truncate triggers.
Amount movements allow one specific update under ADR 0378. An import can
fill an empty link once when its target arrives. All other values stay fixed.

### Independent audit stream

**The write commits its receipt with the history.** An insert trigger queues
the ID of each immutable event. Revision writers queue attribution, changed
fields, reason and revision ID, including during plugin migrations. A set-based
insert queues one receipt for the statement, with the count, first and last
database times and SHA-256 of the revision IDs in UUID order, each in its
16-byte binary representation. A run receipt identifies the run, person,
agent, project, type and whether it wrote registry entries. Rollback of a
transaction or savepoint removes its receipts too.

**One publisher drains the deployment.** A tasks thread takes an exclusive
PostgreSQL advisory lock across sealing, output and acknowledgement.
Every writer, including a command run with `kubectl exec`, uses this queue.
The migration Job uses the same drain through its committed deployment
receipt before changing the schema, and drains through the last visible
receipt after success. This covers first installation before tasks start.
On adoption from a schema without the queue, the committed deployment
receipt alone makes up bootstrap window zero.

Ordinary read-only maintenance allows publication. A recovery session,
a configured recovery fence, a deposed source or a final standby drain
holds it. Shared admission locks let an in-flight publisher finish before
the fence closes. A standby replicates the queue and cursor and runs no
publisher until promoted and reconciled. The queue holds receipts while
tasks are absent. The web process reads the cursor and oldest queued time
directly for Backup health and `iki_audit_lag_seconds`. Five minutes is the
target for both readings. Check collector delivery separately.

**Delivery to the container log is at least once.** Seal up to 256 visible
committed IDs in a durable window. A late commit can enter a later window
even when its database time is earlier. Each window ends with a
`stream.checkpoint` giving its ID, predecessor, number, count and SHA-256
of the sorted binary receipt IDs. Idle publishers emit an empty window
every minute. Delete the pending rows and acknowledge the cursor together
after flushing the checkpoint. A crash can repeat a whole window or a
prefix. Recovery verifies every part and checkpoint, deduplicates by ID
and refuses contradictory copies, interior gaps and incomplete windows.
A missing prefix or tail needs an independently known boundary, such as
a recovery marker or a recent heartbeat. Keep the archive under separate
access control. The digest alone cannot authenticate its writer.

After a restore the first new checkpoint links to the last acknowledged
window in the restored database. It records the verified rollback marker
or installer marker as `recovery_point`. For a point-in-time restore or
standby promotion without a prepared marker, the recovery session ID
identifies the point. Unacknowledged receipts are sealed again. At a fork
the declared recovery succeeds the common predecessor. The reader reports
the other branch and its descendants as superseded, preserves the archived
evidence and selects attempts from the current branch. Repeated restores
from the same point are ordered by database seal time and then window ID.

**The wire format is common to all targets.** A dedicated `iki.audit`
handler writes UTF-8 JSON regardless of service verbosity or renderer.
`occurred_at` comes from PostgreSQL. Recovery orders by that time and ID,
including when collectors deliver out of order. Count the newline and
envelope against 15 KiB. That leaves 1 KiB below
[containerd's 16 KiB line split](https://github.com/containerd/containerd/blob/main/docs/cri/config.md)
and ample space for collector metadata under
[Cloud Logging's entry limit](https://cloud.google.com/logging/quotas).
A large body travels as numbered `stream.part` lines with ID, byte length,
part count and whole-body SHA-256. Each 10,944-byte piece becomes 14,592
base64 bytes, leaving 768 bytes for headers and newline. An 840,375-byte
body takes 77 parts. The archive alone can reconstruct it during an outage.

| Deployment    | Collection                                                                                                                                                                   | Independent retention and recovery                                                                                                                                                                                                                                                  |
| ------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Google Cloud  | GKE workload logs from the tasks and migrate containers in the deployment cluster and namespace, filtered by `jsonPayload.logger`                                            | A dedicated Cloud Logging sink and CMEK bucket, locked for 365 days by default. Verify the route and lock before excluding the same entries from `_Default`. Operators read the archive view. The production infrastructure log bucket retains its separate `locked=false` setting. |
| AWS           | An EKS Fluent Bit DaemonSet tails those CRI streams with persistent node offsets and buffered writes. Pod Identity allows uploads to one prefix and generation of data keys. | Private versioned S3, a dedicated KMS key and Object Lock compliance retention for 365 days by default. A separate reader retrieves specific retained versions.                                                                                                                     |
| Single server | A root service follows k3s CRI files, with rotation tracking, private local storage and durable offsets.                                                                     | Each encrypted restic point includes the audit prefix through a checkpoint covering its marker and records its size and hash. The restore test verifies that hash. Host protection and off-machine backup retention determine durability.                                           |

Use unlocked, disposable destinations only for rehearsals. Restrict all
archive reads to authorized recovery staff and auditors. Follow the
[recovery runbook](../disaster-recovery.md#read-the-independent-audit-stream).

### Reading the activity log

**Auditors read the log** on an audit page with filters (action, person,
project, channel, dates) and stable keyset pagination. Other roles, Org
Admins included, can't see it unless they also hold the Auditor role.

- **Times are in the viewer's time zone, and always name it,** as the web
  app shows times. A day in the date filter is a day in that zone, so the
  date a project's page shows for its creation finds the event.
  - The browser tells the server its zone in a cookie. The page states the
    zone it used, and each event also gives its time in UTC.
  - The filter's link carries the zone (`tz`), so anyone who opens it sees
    the same events.
  - Without a known zone, the page is in UTC and says so.
- **An event's details read as a change:** a table of what changed, before
  and after, under the labels people set them with, then its other facts.
  The data exactly as recorded is a click away.

An Auditor can ask for the filtered activity as a CSV. The request fixes
the calendar dates, their time zone and a PostgreSQL cutoff in UTC. The
writer selects the ordered event and revision IDs in one repeatable-read
snapshot, including the decision about which discussion is visible.
It includes changes recorded through the cutoff that were
committed when that snapshot began. A transaction that commits later can
carry an earlier timestamp. The file records both times. The request event
names the filters and cutoff. The ready event and each download give both
times, the number of rows, the size and the SHA-256.

Activity uses the record export task, private storage and seven-day
retention (ADR 0229). Up to 100 rows are written during the request. A
bounded probe of keys chooses whether to queue the task. Each attempt
records its multipart upload ID before selection. It keeps the selected
IDs in pages of at most 1,024 in a separate table, which works even on
a database that restricts temporary tables. The writer reads each page
in a short transaction, including the labels named as current at the
time of that read. A missing row requires a fresh attempt and selection.
The writer releases the IDs on completion, failure and retry. Maintenance
releases those of ended tasks, and deleting a request removes its pages.

Both writers send 8 MiB parts outside database transactions and publish
the object when complete. At 10,000 parts the
stores reach the limit for this part size, 78.125 GiB. The requester
can choose a shorter date range. The task runner renews its 60-second
lease every 15 seconds while it works.

Only the requesting Auditor may see the status or obtain a five-minute
download link. Writing checks the Auditor role again and includes
discussion only for records readable in its snapshot. Finishing the
export and downloading it both require that role and current access
to each of those records. A legal hold on any
project represented in the file keeps it past expiry. The status page
identifies such a hold.

The status page is the log with the file's filters, under the file's
state. While the file is prepared, `iki.js` asks for the state again, at
growing intervals of up to 15 seconds, and changes only that part of the
page, once. The log lists the Auditor's own files with their filters until
each is deleted, so they can leave and come back to one.

**Current values are checked against the latest committed revision.**
The record verification view, signature verification and the
`iki-server verify_records` maintenance command use one comparison.
A consistent snapshot covers the current fields and the latest history
of each part of the record, including its registry entry at the entry's
own head. Both sides use the installed schema and units. The result names
the revisions checked. The validity of a signature over a historical
revision is a separate result.

Run `iki-server verify_records` as the app role to check every record and
registry entry with retained values, including archived records. It reads
bounded batches, logs each failed record and revision without copying
field values, alerts Auditors with a link to the log and exits nonzero
if any check fails or cannot run. Detached plugins keep their types
available for verification. For a type that is no longer installed,
the API returns `ok: null` and names the type. The command counts those
records separately and sends Auditors a separate alert with a link to
the affected records in the audit log.

### Scheduled record checks

The weekly check starts on Sunday at 03:17 UTC. Both cloud charts schedule
one Job with concurrent starts forbidden. The installer keeps that CronJob
suspended and starts its Job template with a persistent systemd timer.
This catches a missed start after the machine boots. The timer waits for
the installer lock, and the upgrade stops an active check before migration.
Recovery suspends the schedule. The same database lock excludes manual and
scheduled checks, and each batch admits writes through the maintenance,
recovery and standby fences.

On the 10M import fixture the comparison covered 20,000,004 records and
registry entries in 4,141.5 seconds. A four-hour deadline allows more than
three times that duration. Each invocation starts or resumes one scan.
It captures the greatest live key at the start and reads at most 500 keys
after the last committed key through that bound. Each batch reads a new
consistent snapshot. A concurrent insert behind the cursor is covered by
the next scan. The cursor, counts and individual Auditor events commit
together. The final transaction records the result and sends the notices.
The next invocation resumes an interrupted scan. There is no automatic
retry of a completed check that reported mismatches.

Admin → Backup health includes the last completion, elapsed time, counts
and current progress even without backup collection. A mismatch, missing
type, interrupted check or overdue result activates the corresponding
backup health alert. A process that disappears leaves an interruption
after 15 minutes without progress. The first deadline runs from the
installation of the check. Individual record details stay with Auditors.

**Two database roles.**

- **Migrator:** owns every table. Only the Helm migrate Job connects as it.
  The Job runs `wait_for_database`, then `migrate`, then
  `grant_app_privileges`. The last step idempotently grants the app role
  exactly what it needs, every deploy.
- **App role:** used by web pods and maintenance jobs. It reads and writes
  rows, but:
  - can't create, alter or drop anything;
  - can't truncate;
  - can only read Django's migration history;
  - can only insert into append-only tables.
  - updates `iki_entity.locked_by` and `has_been_locked` only through the
    migrator-owned `iki_transition_record_lock` function. It checks the
    expected lock fields and remembers every lock. Opening a lock requires
    a revision by commit, and releasing it requires the corresponding state
    transition. Readiness checks the column grants for every role and
    requires function access for roles that write records. The database
    cutover preview uses a read-only role without function access.
  - can draw from sequences but not set them. One function the migrator
    owns, `iki_hrid_advance`, moves an HRID sequence forward for it, past
    the HRIDs an import may keep (ADR 0096). It refuses any other sequence and
    never moves one back.
- **Readiness:** a web pod whose role has more power than that never turns
  ready, and the log names the problem. That covers a superuser, a role that
  can create roles or databases, a role with CREATE on the schema, the table
  owner or a member of it, and a role able to change the audit log.
- **Helm:** both Secrets are required values. `grant_app_privileges` refuses
  to run if the two roles are the same.
- **Managed PostgreSQL:** the AWS and Google Cloud bootstrap scripts both run
  [the shared role setup SQL](../../deploy/sql/create-database-roles.sql) to
  create the roles if needed, give ownership of Iki's database to the migrator,
  and enable the audit extension. The RDS script also checks the admin's IAM
  membership as described in [ADR 0371](0371-the-aws-database-master-signs-in-with-iam-tokens-alone.md).
- **Dev cluster:** CloudNativePG manages `iki_app` next to the owner `iki`,
  with a random password per cluster.

### Names in the organization export

An event records the actor's name and address and the names of the project
and team it concerns. A revision records the person's name and address and
the project's name. The organization CSV keeps those labels beside stable
IDs. Separate columns marked current show how the directory names them
when the export is read. An empty historical cell means no label was
recorded. Renaming a person or project leaves the evidence unchanged.

The migrator owns a function for refreshing statistics after bulk imports
(ADR 0056). Only the application role needs an execute grant. The function
checks the caller's insert privilege and accepts only the migrator's own
permanent tables in the public schema. This leaves other maintenance
operations with the owner.

## Consequences

- Positive:
  - "Who did what" has one answer, written atomically with the change and
    copied off the database as it happens.
  - A web-layer bug or a compromised pod can't rewrite the audit log, drop
    tables or change the schema.
  - A misconfigured deployment that hands the app the owner's credentials
    fails at rollout, not silently.
- Negative / trade-offs:
  - Operators manage two database roles and two Secrets.
  - The audit table only grows. Archiving old events to cold storage, if an
    enterprise needs it, will be a deliberate, recorded operation by the
    migrator.
  - A database superuser can still disable the trigger. The SIEM copy is
    the safeguard against that, not the database itself.

## Alternatives considered

- **Hash-chained events:** chaining each event to the previous one makes
  tampering visible inside the database. It serializes every write, though,
  and the SIEM copy gives the same assurance without that cost.
- **One database role with application-level checks:** any bug or code
  execution in the web pod would then have DDL rights and could rewrite the
  audit log.
- **Auditing failed callbacks too:** turns the audit log into something an
  anonymous caller can flood. The request logs keep them.

## Amendment, 2026-12-19. Operator and service attribution

Commands that change deployment settings or access carry the responsible
person or service in the audit context, including nested operations.
`--operator` is a declared identity. An investigator can correlate it
with the authenticated access logs of the host or cluster. Scheduled
maintenance and background services use their service names.

The Helm migration Job identifies the release by namespace, name and
revision, and the execution by its Pod UID. These references accompany
migration evidence including first installation, unchanged deployments
and emergency overrides. An override also keeps the person authorising it.
