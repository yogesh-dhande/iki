# 0366. Backup health is shown and told against targets

- Status: Accepted (amended 2026-12-05: the copy's default target is its provider's, 30 minutes on AWS; refined by [0368](0368-aws-can-keep-a-read-replica-in-its-other-region.md): AWS's read replica)
- Date: 2026-12-05
- Refines: [0099](0099-restores-are-checked-and-tested-automatically.md) and [0349](0349-recovery-copies-have-independent-administrators.md); builds on [0097](0097-reference-aws-infrastructure-in-opentofu.md), [0107](0107-reference-gcp-infrastructure-in-opentofu.md) and [0360](0360-a-signed-installer-runs-iki-on-one-machine.md)

## Context

Iki reads each deployment's backup protection from its provider. It reports the
latest restorable database time, failed backups, file replication lag, the last
verified restore drill and the locked recovery copies. Org Admins could read this
from the API or MCP. Prometheus alerted only where the chart's monitoring was on.
An administrator had no page to check, and Iki itself told nobody.

Three cases were easy to miss:

- **The database's copy in its other region was not read.** Region-loss
  recovery restores from that copy, so its lag is what a region loss loses. A
  live drill on AWS measured cross-Region replicated automated backups 7–21
  minutes behind (median 13), against the documented 5-minute target.
- **Targets were constants in code.** A deployment could not set its own, and
  nobody could see which target a reading was measured against.
- **The single-machine installer declared `disabled`.** That is true, but it did
  not say that the installer has no backups at all until its backup slice ships.

## Decision

**Admin → Backup health** is a page in the web app for Org Admins. It shows each
check, with a plain sentence. For each it shows what was measured, its target and
its state: good, warning, failing or can't be read. The checks are the database
recovery point, its copy in the other region, failed backups, file replication,
the last verified restore drill and, with recovery copies, the locked checks.
A summary says whether anything needs attention and how current the provider's
readings are. A stale reading is not trusted: the page says the collector may be
down and shows each check as one Iki can't read. The server decides each check's
state, so the API, the Python SDK and the MCP tool return the same `checks`.

**Nothing passes quietly.** A deployment that doesn't name its provider shows
each check as one Iki can't read. One declared `disabled` fails its database check:
point-in-time recovery is off. The installer declares a provider of its own,
`installer`. Its database check fails as "no backups are configured yet", and the
page says so in words until installer slice 3 adds backups. Missing provider
checks are not shown as passing.

**The database's copy in its other region is read.** On AWS, the collector reads the
replicated automated backups' `RestoreWindow.LatestTime` in the replica region.
It finds them through the instance's `DBInstanceAutomatedBackupsReplications`.
On Google Cloud, it reads the replica's `replica_lag` from Cloud Monitoring. A
copy that is gone fails. One that can't be read is a warning, as unread file
replication is. The collector's AWS role reads
`rds:DescribeDBInstanceAutomatedBackups` only in the replica region.

**The QA configuration report uses these readings.** It separates the file
registration window and the expected locked retention from the observed
window. Each observation names its source and observation time. An absent
reading has no time. A stale reading keeps its date so the reader can tell
when collection stopped. The measured window is `unknown` in both cases.
On a single server the report also gives the installer's last reported
backup interval, retention counts and restore test schedule, dated to
the reporting run. See [ADR 0392](0392-regulated-corrections-and-pending-signatures.md).

**Targets are the deployment's.** `backupHealth.targets` sets the database
recovery point, the replica, file replication and the restore drill interval.
Their defaults are the documented ones: 5 minutes for the database and its copy,
15 for files, 90 days for drills. The page shows each target beside its reading,
so a missed target is visible. This change makes no new recovery point claim:
whether the 5-minute target stands on AWS is a separate decision. Until then, the
measured lag is shown against it.

**Lasting conditions are told through Iki's channels.** Every task runner's
housekeeping sweeps once a minute, so a deployment without the collector, such as
one installed by the installer, also has its conditions told. The sweep records
when it first sees each condition. A critical condition that lasts five minutes,
or a warning that lasts ten, is told to Org Admins once. The waits match the
Prometheus rules' `for`. Admins see it in Iki and by email unless they turn it off.
It is audited as `backup_health.alerted`, which the organization's webhooks
receive. When conditions that were told end, a second notice is sent, audited as
`backup_health.cleared`. A condition that ends before it is told is never told.
One advisory lock lets one runner tell each change.

## Amendment of 2026-12-05 — the copy's default target is its provider's

ADR 0097 now sets 30 minutes as the most data lost after losing an AWS region,
so the database's copy in its other region is measured against its provider's
target. Left unset in `backupHealth.targets`, `replicaMinutes` is 30 on AWS,
whose copy is replicated automated backups, and 5 on Google Cloud, whose copy is a
replica. The server holds these defaults, so a deployment on AWS that doesn't use
the reference OpenTofu gets the same one. The chart doesn't set it, and a
deployment can still set its own. The database recovery point, files and drill
defaults are unchanged. A copy 13 minutes behind, as the drill measured, is now
good on AWS. One over 30 minutes behind fails and is told.

With AWS's read replica on
([ADR 0368](0368-aws-can-keep-a-read-replica-in-its-other-region.md)), the copy is
the replica: its `ReplicaLag`, against 5 minutes unless `replicaMinutes` is set. A
replica that is no longer replicating this database fails as broken. The
replicated backups become a check of their own, "Database backups in the other
region", against `backupCopyMinutes` (30), which warns rather than fails.

## Consequences

- An administrator can see each backup check and why it passes or fails. A lab
  can send these conditions to its on-call tool through an organization webhook,
  with no Prometheus.
- On AWS, a deployment whose cross-Region backups lag as the drill measured shows
  that check failing, and Org Admins are told, until the target decision is made
  or the lag is reduced.
- Changing `backupHealth.targets` changes the configuration revision. Readings
  taken before the change are not trusted until the collector runs again, two
  minutes at most.
- Readings, notes and alert messages are English sentences from the server, as
  other administrative notices are.

## Recovery-owned standby

[ADR 0377](0377-recovery-administrators-own-the-database-standby.md) defines the
regional database check for the recovery-owned subscriber. The check includes the
last applied heartbeat, slot retention, apply errors, verification and recovery
authority. It observes the source's local PITR and the standby's locked backup
history separately. The recovery journal marks a partitioned authority as unknown
without blocking the active writer.
