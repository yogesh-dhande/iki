# 0368. AWS can keep a read replica in its other region

- Status: Superseded by [ADR 0377](0377-recovery-administrators-own-the-database-standby.md)
- Date: 2026-12-05
- Refines: [0097](0097-reference-aws-infrastructure-in-opentofu.md), [0100](0100-recovering-from-a-lost-region-from-the-same-code.md) and [0366](0366-backup-health-is-shown-and-told-against-targets.md); follows [0107](0107-reference-gcp-infrastructure-in-opentofu.md)

## Context

ADR 0097's amendment set the most data lost after losing an AWS region to 30
minutes. The database's copy in the DR region is RDS's replicated automated
backups. A live drill measured their latest restorable time 7 to 21 minutes
behind, and no setting makes it closer. Google Cloud loses at most 5 minutes,
because its copy is a replica, seconds behind (ADR 0107).

Some labs need less than 30 minutes: a regulated lab whose batch records are
written all day, or one whose instruments write results that can't be taken
again. They need a choice, priced and proven, without making every deployment
pay for it.

Three facts shape how a replica can be used on AWS:

- **A cross-Region read replica is encrypted with a key in its own Region.** The
  database module already keeps one there, for the replicated backups.
- **A VPC is regional, and AWS documents no way to move an RDS instance from one
  VPC to another.** A replica made before the loss is in a VPC made before it.
  The deployment recovered after it has a VPC of its own.
- **Promoting a replica is irreversible.** It stops replicating, reboots, and
  becomes a database of its own. RDS refuses to promote a replica that is taking
  a backup.

## Decision

**The regional recovery tier is opt-in.** In the production root,
`database_replica = { zones = [...] }` makes a cross-Region read replica of the
database in the DR region, named `<name>-dr` as on Google Cloud. It's off by
default. With it on, losing the region loses about **5 minutes** of data rather
than 30. The replicated backups stay on beside it.

**The replica is as protected as the database.** It's made by its own module
(`deploy/aws/modules/database-replica`):

- Encrypted with the database's DR-region key, the one its replicated backups
  use, for storage and Performance Insights.
- The database's parameters, in a parameter group of the DR region with the same
  family. RDS keeps it on the database's engine version and upgrades them
  together.
- The database's instance class, so a promoted replica takes the same load. Set
  `instance_class` to choose another.
- One zone, unless `multi_az = true`. A zone lost in the DR region as well as
  the region lost means recovering from the replicated backups instead, so a
  second zone would double the replica's cost for a rare case.
- Deletion protected. Its Postgres logs and its network's flow logs go to
  CloudWatch, encrypted with keys of their own. Enhanced Monitoring uses the
  database's role.
- In a VPC of its own, with subnets with no route out and a security group that
  admits nothing. RDS replicates over its own network, and nothing should
  connect to the replica until it's promoted.
- Seven days of its own backups, so promotion takes an incremental backup.

A later apply ignores where the replica came from, so a promoted replica isn't
made a replica again. The saved-plan check (`check_plan.py`) lets a plan delete
the replica only while it is still one, as turning the tier off does. It refuses
a plan that would delete or replace a promoted one.

**Recovery promotes the replica, then restores from it.** The runbook promotes
`<name>-dr`, waits until it's available and its latest restorable time is past
the promotion, then sets `recovery = { name, promoted_replica = true, … }`. The
recovered deployment's database is restored from the promoted replica with
point-in-time recovery, into its own VPC, as it's restored from the backups
otherwise. Everything after that is the same as without the tier: the same
Multi-AZ database, encrypted with its own key, deletion protected, its own
backups and its own DR copies; the same fencing; the same `check_restore`. The
saved-plan check refuses a recovery from a replica that hasn't been promoted,
one with a key other than the one supplied, or one with no restorable time yet.
When the replica can't be promoted, or it's gone, the recovery uses the
replicated backups, losing up to 30 minutes. Once the recovered deployment is
verified, the promoted replica is deleted, with a final snapshot.

Google Cloud promotes its replica and imports it into the recovered deployment
(ADR 0107). AWS restores from it for the same reason: the recovered deployment
owns a database made by its own code, in its own network.

**Backup Health measures what recovery would use.** With the tier on, the chart
is told the replica (`backupHealth.replicaInstance`):

- "Database copy in the other region" is the replica. The collector describes it
  in the DR region and reads its `ReplicaLag` from CloudWatch there. The default
  target is 5 minutes. A replica that is gone fails. One that replicates another
  database, has been promoted, or that RDS reports as not replicating, fails as
  broken. One whose lag CloudWatch can't give (no reading, or -1) can't be read.
- "Database backups in the other region" is a second check: the replicated
  backups, against `backupCopyMinutes`, 30 by default. It only warns when they
  are gone or late, since the replica still holds the recovery point. Recovery
  falls back to them.

Without the tier, the copy is the replicated backups, against 30 minutes, and
there's no second check. The collector's role may describe only the replica's
instance in the DR region. CloudWatch's metric reads in that region already
cover `ReplicaLag`.

PostgreSQL's `ReplicaLag` is the time since the last transaction the replica
replayed. An idle database reads up to 5 minutes behind even when nothing is
missing. Iki's own collector writes every two minutes, which keeps an idle
deployment's reading within its target.

## Costs

The tier adds, in the DR region:

- A second database instance of the database's class, single-AZ, running all the
  time, and its storage, which grows with the database's.
- Cross-Region data transfer for the replication stream, billed per GB written.
- Its own backups (7 days), its two log keys, its logs and flow logs.

The instance costs about half what the Multi-AZ database's does, which runs two.
The replicated backups' costs don't change.

## Effect on recovery targets

- **RPO after losing a region:** about 5 minutes with the tier on, measured by
  Backup Health against its target. 30 minutes when the recovery falls back to
  the replicated backups, or with the tier off.
- **RTO:** still 4 hours. The database's step is likely shorter: promotion
  takes minutes, and a point-in-time restore from a promoted replica replays
  little log. The other steps (state, infrastructure, secrets, the cluster)
  don't change.
- **Restoring in the same region:** unchanged, point-in-time recovery to within 5
  minutes.

## How it's tested

- `tofu test` against a mocked AWS: the replica module's encryption, key,
  parameters, network, logs, deletion protection, zones and tags; the
  production root without it, with it, with another class and Multi-AZ, and
  torn down; the database module and the production root restoring from a
  promoted replica, refusing two sources and none; the collector's role reading
  only the replica.
- The saved-plan check's tests: a replica turned off is allowed, a promoted or
  replaced one is refused, both databases decommission, and a recovery from a
  promoted replica is refused while it's still a replica, has another key, or
  has no restorable time.
- Server tests for each Backup Health state: measured, over target, missing,
  broken, unreadable, the backups' check, and both tiers' defaults; the chart's
  tests for the collector's configuration.
- The AWS live test starts a deployment without the tier and checks there's no
  replica, the copy is measured against 30 minutes and there's no check of the
  replicated backups. It then turns the tier on as the runbook does (a reviewed
  plan of `database_replica`, then Iki upgraded with the new `helm_values`) and
  checks the replica as AWS reports it: replicating from the database, encrypted
  with the DR key, not public, deletion protected, monitored and logged as the
  database is, within 5 minutes by `ReplicaLag`, the replicated backups still
  beside it, and Backup Health measuring both. Tearing down checks nothing of the
  replica is left in the DR region. Its record in `deploy/live-runs.json` names
  that variant, and the release gate counts only a run of it.
- **Pending: the promotion drill.** Promoting the replica, recovering the
  deployment from it, measuring the data lost against the RPO and the time
  against the RTO, and recovering from the replicated backups as the fallback are
  proven by a later live outage drill, not yet run. Until it passes, the recovery
  path is tested against a mocked AWS and by the saved-plan check's tests only,
  and roadmap row 62an stays in progress.

## Consequences

- A lab can choose about 5 minutes of data lost after losing an AWS region, at
  the cost of a second database in the DR region.
- Recovery has two paths on AWS, the replica and the backups. The runbook says
  when to take each, and the saved-plan check guards both.
- With the tier on, Org Admins see two checks for the other region, and are told
  when either fails.
- The replica is a second database to patch. RDS upgrades its minor version with
  the database's. A major version upgrade of the database upgrades the replica
  too, and the parameter group family must change with it.

## Alternatives considered

- **Adopt the promoted replica as the recovered deployment's database.** One
  step less, but it would stay in the VPC made before the loss, with its key,
  its subnets and its security group, none of them the recovered deployment's.
  AWS documents no way to move it.
- **Aurora Global Database.** About a second of lag and managed failover, but
  a different engine, and a different module, cost and validation for every
  deployment.
- **Shorter backup replication.** Not a setting: RDS copies backups when it
  copies them.
- **Logical replication to a database Iki runs in the DR region.** More to run
  and verify, for what RDS already does.
