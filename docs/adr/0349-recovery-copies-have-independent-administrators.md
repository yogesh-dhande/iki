# 0349. Recovery copies have independent administrators

- Status: Accepted (refined by [0366](0366-backup-health-is-shown-and-told-against-targets.md))
- Date: 2026-12-03
- Builds on [0344](0344-deployment-migrations-start-from-a-verified-recovery-point.md)
  and [0347](0347-recovery-reconciles-outside-effects-before-dispatch.md)

## Context

Regional replicas and routine point-in-time recovery protect against ordinary
failures. The people and credentials that administer the source can also change
those copies. Recovery after losing the source credentials needs a separate
administrative boundary for the database, the object versions and the keys.

## Decision

AWS recovery administrators own the compliance-locked S3 bucket, destination
encryption keys and compliance-locked Backup vault in a second account. The
production S3 replication role writes versions into that bucket with the
destination key. The production backup role copies scheduled RDS snapshots into
the vault. Neither role can administer the destination. Keep native RDS PITR
and the existing regional replication. Schedule locked snapshots hourly, the
shortest AWS Backup schedule. The normal database RPO target stays five minutes.
The AWS separate-account database RPO target is one hour, measured from the
source time of the newest completed, retained copy. Scheduling, snapshot and
copy delays and RDS maintenance can leave it older than an hour. Backup Health
alerts at that threshold. [AWS Backup scheduling and maintenance windows](https://docs.aws.amazon.com/aws-backup/latest/devguide/plan-options-and-configuration.html)
and [cross-account copy behavior](https://docs.aws.amazon.com/aws-backup/latest/devguide/point-in-time-recovery-copying.html).

On Google Cloud the recovery project owns the locked Cloud Storage bucket, the
Cloud SQL Backup and DR vault and backup plan, and their keys. Enhanced Cloud SQL
backups inherit the instance key. Provision that key in the recovery project and
grant the source SQL service agent cryptographic use. Copy files and receipts
by source generation with a recovery-project job that reads the workload
bucket and can create archive objects. Schedule snapshot anchors every six
hours and retain transaction logs for vaulted PITR. Target five-minute database
RPO for PITR and report the age of the newest usable snapshot separately against
the six-hour interval. Google manages transaction logs separately from the
vault's locked snapshots. [Cloud SQL enhanced backups](https://docs.cloud.google.com/sql/docs/postgres/backup-recovery/backup-options)
and [vault retention](https://docs.cloud.google.com/backup-disaster-recovery/docs/cloud-console/backup-vault-create).

Use the same minimum window for source AWS PITR or GCP vaulted PITR, locked
snapshots, file versions and usable key versions. Keep a GCP snapshot anchor
beyond the oldest backed-up log. Keep durable files and their keys even if the
files were created before the PITR window: any retained database can still name
them. Keep the application's decryption key versions in independently controlled
escrow for records that still use them. Backup Health reports the shortest
observed database and object lock window and flags missing evidence or drift.

For instrument files, the deployment chooses whether to warn, refuse, or keep
an Iki-owned copy. In-place registration requires a pinned version. With a
window configured, verify the version's S3 compliance lock or the GCS locked
bucket and generation expiry. An unverifiable or shorter lock is a warning or
a refusal according to policy. Copy mode reads a pinned version, or the exact
S3 object identified by an ETag, and checks and scans the copy as an upload.
Each file shows the decision and original identity.

## Recovery

Fence the source, restore the chosen AWS snapshot or GCP point into an isolated
environment, and materialize file versions at the same cutoff. Retain later
receipts for reconciliation before admitting dispatch. Verify sizes, hashes,
the plugin lock and decryption keys against the recovered database. The live
release exercise in 62ah restores a chosen locked AWS snapshot and a vaulted
GCP PITR point using the independent recovery identities. See the
[disaster recovery runbook](../disaster-recovery.md#recovering-after-loss-of-source-credentials).
