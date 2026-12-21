# Recovery-owned database standby

[ADR 0377](adr/0377-recovery-administrators-own-the-database-standby.md)
defines the recovery standby and the tests that qualify it for production.
Use the existing [disaster recovery runbook](disaster-recovery.md) for
deployments still running the previous database topology.

## Prepare a generation

Provision the recovery database and journal from
[`deploy/aws/recovery-standby`](../deploy/aws/recovery-standby) or
[`deploy/gcp/recovery-standby`](../deploy/gcp/recovery-standby). Use a separate
account or project, Region, private network, key and infrastructure state. Give
the source's Backup Health identity read access to its authority object.
Run journal updates, backup and database administration under recovery
credentials. Set the publishing deployment's generation in the source chart's
`backupHealth.authority` values. At source startup and every 30 seconds the
poller reads that record. If the journal becomes unreachable, the primary keeps
serving and Backup Health pages the operators.

For each control command, use `--operator OPERATOR`. Name the responsible
person or automation service. Set `IKI_BACKUP_HEALTH` on the **recovery
operator's** job with the provider and the authority bucket, key, generation
and AWS Region where applicable. Grant that identity list and create access
for the journal's operation records. Keep the publishing deployment's
authority access limited to reading the authority object.

Use `iki-server plan_standby_wal --help` to calculate the source slot
retention. Supply the busiest measured 72-hour WAL total, a planned peak
rate, burst and checkpoint allowance, and the seed-and-retry horizon. Save
the inputs beside the capacity plan. Reserve disk for database growth, the
resulting retention and checkpoint overshoot. Set the flag using
`standby.wal_keep_mib` on the source root. Use storage autoscaling with a
ceiling that covers the reserve. Use `db.r7g.large` or
`db-perf-optimized-N-2` as the compute floor, and increase capacity where
the measured apply rate or catch-up target requires it.

With the source schema installed, run `configure_standby_publisher --operator OPERATOR --publication
PUBLICATION --reader SOURCE_REPLICATION_ROLE`. Create the named `pgoutput`
slot on the source through its managed replication administrator. On Cloud SQL,
explicitly grant the slot operator and dedicated publisher login the PostgreSQL
`REPLICATION` attribute. On RDS, use the managed `rds_replication` role.
Only its
recovery subscriber uses that slot. Record source instance, timeline,
confirmed-flush LSN and slot name in the recovery generation's evidence.
Create a different slot for a new seed so an existing consumer cannot advance
its position.

Publisher setup waits up to five seconds for each PostgreSQL lock, or less
if the session has a shorter limit. If setup reports a lock timeout, its
publication and reader grants have rolled back. Let maintenance finish and
rerun `configure_standby_publisher` with the same arguments. Leave vacuum
that prevents transaction ID wraparound running. During a release, check
the retained cutoff and migration state before resuming the release.

## Seed from a quiet window

Use this sequence for first setup, lost slots and failed apply or verification.
Use a new recovery candidate and keep the last retained point available.
A disconnected standby with an intact slot uses the same slot to reconnect.
Give each standby control command the database owner's connection and set
`IKI_APP_DATABASE_URL` to the app's existing database connection. The owner
verifies the app login against the same primary before arming the guard. If
the check fails, correct the app connection or role membership before continuing.
On a new Cloud SQL source, wait until `gcloud sql instances get-latest-recovery-time`
reports a usable recovery window before taking the quiet-window marker.

1. Run `capture_standby_seed --operator OPERATOR --slot SLOT --publication PUBLICATION
--clock-error-ms BOUND` on the source. Save the JSON result. It captures
   two adjacent published commits and an exact whole-second restore timestamp
   between them. Use the source database owner's connection. PostgreSQL blocks
   application writes until the command removes the guard.
   Wait for the provider to archive WAL through that timestamp.

   If the controller stopped while a short guard was armed, inspect the
   deployment and journal state before resuming. When there is no other
   active drain, the owner can remove the interrupted guard with
   `read_only_mode disable --operator OPERATOR --reason REASON`.

2. Restore the source at `restore_at` with native PITR. Put the resulting copy
   in isolated networking and keep it outside Iki service routing. On AWS,
   take a manual snapshot of the restored instance, share that snapshot and
   temporary KMS use with recovery, then copy it into the recovery account
   and Region encrypted with the recovery key. Set `database.snapshot` to
   that copy's ARN. On Google Cloud, submit the PITR clone and its on-demand
   backup asynchronously. Wait for each returned operation ID with
   `gcloud sql operations wait` and an explicit timeout before proceeding.
   Set the source clone and backup run in the recovery root's
   `publisher` input and restore under the recovery CMEK. In a private seed
   scenario, set `gcp_seed_access` with `source_instance`, `clone`,
   `restore_at`, `backup_run` and `recovery_service_account`. Prefix the restore command
   with `recovery restore-gcp-seed`. The source administrator's identity
   grants the recovery service account time-limited read access to the
   clone's backups. The driver waits until the recovery identity can read
   the selected backup before starting the restore. It removes the IAM binding when the step exits
   and records both changes in `seed-access.jsonl`. For a source backup
   encrypted with CMEK, grant the recovery Cloud SQL service agent temporary
   use of the source key on that key only and revoke it after transfer.
   Confirm that recovery storage and subsequent backups remain usable after
   the source grants are removed.
3. Verify the candidate is private. With publisher egress closed, remove
   inherited source logins and provision recovery-owned database roles. Set
   `database.publisher_egress` on the selected recovery candidate in a second
   apply. Cloud SQL attaches outbound PSC to the provisioned instance in this
   update. When using hostname-verified TLS on Cloud SQL, preserve the final
   dot in the provider's DNS name so it matches the certificate.
   Confirm that the candidate contains the before marker and excludes the
   after marker. Open the private replication route. On AWS, give the source
   `standby.policy_reader_arns` the recovery operator and observer role ARNs.
   Grant those recovery roles `sts:AssumeRole` for the role returned in
   `standby_publisher.policy_reader_role_arn`. Set
   `IKI_RDS_PUBLISHER_ARN` and `IKI_RDS_PUBLISHER_POLICY_ROLE_ARN` on the
   bootstrap and observer processes from `standby_publisher.database_arn`
   and `standby_publisher.policy_reader_role_arn`. The publisher's parameter
   group must be in sync, with SCRAM-only authentication. For a new group,
   allow five minutes after the last update before its first RDS instance
   uses it. [RDS parameter group propagation](https://docs.aws.amazon.com/AmazonRDS/latest/APIReference/API_ModifyDBParameterGroup.html)

   Run `standby_subscription --operator OPERATOR issue-publisher` as the managed source database
   administrator under recovery control. It generates the password in the recovery
   root's `publisher_secret`, installs the SCRAM verifier on the publisher login,
   and lets that login execute the source database's SCRAM policy check.
   Use the reported version, with `--secret`, `--secret-version` and
   `--ca-sha256`, when running `standby_subscription --operator OPERATOR create-seed` on the
   recovery database. Feed the password-free publisher connection string on
   stdin with `sslmode=verify-full`, `sslrootcert` referencing its pinned CA,
   `require_auth=scram-sha-256`, and `channel_binding=require`. The command
   proves that exact login and creates the disabled subscription with
   `copy_data=false` and `run_as_owner=false`. Supply `--worker-ca` whenever a
   pinned CA file has been installed in the apply worker. Otherwise the
   bootstrap probes its managed trust path and uses the approved SCRAM-PLUS
   exception only after a CA failure. The source RDS bundle's pin is in
   `publisher_ca_bundle`. On Cloud SQL prepare the source instance's server CA.
   Run `standby_subscription --operator OPERATOR start-seed` with the boundary's before and
   after marker IDs, original slot and `origin_lsn`. Verify that the slot
   has not advanced past the recorded origin. Keep subscriber commit flushing
   enabled.

4. Confirm that the after marker was the first applied transaction. Use
   `seal_standby_marker --operator OPERATOR` to commit and observe a fresh post-seed marker
   while the source is serving. Record
   the new cutoff in the journal with `recovery_journal … applied` once it
   is within the regional RPO. Backup Health reports **Current, verifying**.
   Run `verify_recovery_standby --operator OPERATOR` from a recovery job with both database
   connections. Pass the recovery journal location so the command can
   select the verified generation or mark it degraded. The verification
   only fences traffic until both common snapshots are pinned. A mismatch
   keeps the last retained recovery point and requires this seed sequence
   again. Measure full hydration separately from the post-seed cutoff.
5. Verify the backup plan on the selected instance, record the actual vault
   lock status, and remove temporary clones, snapshot shares and grants.
   Inventory by provider API to account for every copy.

[AWS PITR and snapshot copying](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_CopySnapshot.html),
[Cloud SQL PITR](https://cloud.google.com/sql/docs/postgres/backup-recovery/pitr),
[Cloud SQL backup restore](https://cloud.google.com/sql/docs/postgres/backup-recovery/restoring).

## Apply a release

Prepare the verified old recovery cutoff and pinned build before starting.
Record the recovery-only backup identifier in the authority journal with
`begin-release`, using the expected journal version and writer generation.
Stage the pinned candidate build. As the source database owner, run
`standby_drain begin --operator OPERATOR --reason REASON` to arm the database
guard and pause dispatch. Keep this owner connection separate from the web
application's role.

Run `apply_standby_release --operator OPERATOR` under recovery control with the source migrator
connection, recovery migrator connection, approved forward plan and old
cutoff. The command drains traffic, confirms the old point, pauses apply,
runs the source migration operations and replays schema on the recovery
database. It records standby execution separately from the published Django
ledger. A schema group refreshes its publication before the following data
group writes rows. The release waits for the applied marker at each boundary.
After the final marker, record the candidate with `applied`. Pin matching
snapshots. As the source owner, run `read_only_mode disable --operator OPERATOR --reason REASON`
and then `recovery_mode disable --operator OPERATOR --reason REASON` to reopen writes and
dispatch while checksum comparison continues. Treat an apply error or a
checksum mismatch as degraded. Once the source release is valid and serving,
run the quiet-window seed again.

If interrupted before the final marker, the previously selected point and
pinned build remain the recovery target. Inspect both ledgers and the slot
before retrying a segment. Use the journal generation and version to exclude
a concurrent promotion.

## Promote or recover history

1. Confirm the source is drained or unreachable. For a planned promotion,
   run `standby_drain begin --operator OPERATOR --reason REASON` as the source
   database owner, publish the final sequence watermark and wait for the final
   marker. If aborting before deposing the source, run
   `standby_drain abort --operator OPERATOR --reason REASON` on the source.
   Read the selected or applied standby cutoff and record who confirmed
   source disposition. Use `recovery_journal PROVIDER BUCKET KEY begin-promotion --operator OPERATOR` with the
   writer generation, journal version, incoming generation and confirmation.
2. Run `standby_subscription --operator OPERATOR detach` on the selected database. It stops
   apply, disassociates the remote slot and removes the local subscription.
   Keep the recovery database fenced while changing its network and HA.
   On AWS, apply `database.publisher_egress = false` to the recovery root
   before enabling serving. On Google Cloud, run
   `deploy/gcp/scripts/prepare-standby-serving.sh <recovery-project> <instance>`
   with recovery credentials. It clears outbound PSC, waits for Cloud SQL
   to confirm the attachment is gone, and then enables regional HA and waits
   for the database to become runnable. Apply the recovery root with
   `database.serving = true` and the selected serving size.
   Run `recovery_sequence_watermark --operator OPERATOR restore` before any writer connects.
   If recovering a historical point, allocate the restored endpoint in isolated
   networking and prove the same steps against the saved build and backup.
3. Restore the pinned build, files and keys and rebuild setup volumes.
   Set the incoming generation in the recovery job. As the recovery database
   owner, run `grant_app_privileges --role APP_ROLE --operator OPERATOR`, then
   `standby_drain promote --operator OPERATOR --reason REASON`. It checks the
   selected cutoff against the detached copy and records promotion there.
   Run `iki-server check_restore --operator OPERATOR` with that owner's connection. Use serving secrets controlled by
   recovery, switch DNS, revoke old worker registrations and register the
   workers again against the recovered endpoint. Keep dispatch paused until
   [ADR 0347](adr/0347-recovery-reconciles-outside-effects-before-dispatch.md)
   reconciliation has cleared it. As the recovery database owner, run
   `standby_drain end --operator OPERATOR --reason REASON` after reconciliation,
   then finish the recovery journal transition.
4. Run `report_source_writes` against the old source and the recovered copy,
   or supply external acknowledgement receipts as newline-delimited JSON.
   Start from an earlier verified common cutoff so the report includes
   transactions that began before the recovery marker and committed after it.
   Record any gap in the evidence when the source is unreachable. If the
   partitioned source can still serve a client, it can accept writes until
   it observes that it has been deposed. These writes remain outside the
   recovered history. Rebuild any returning site as a fresh standby.

## Where to find the evidence

| Action                  | Record to inspect                                                                                                                                                                                                                                                                                                                                                                                                          |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Source drained          | The source audit log names the operator who enabled read-only and recovery modes. The promoted copy includes records that reached its cutoff. Leave a deposed source untouched.                                                                                                                                                                                                                                            |
| Promotion               | The recovery journal identifies the person or service that confirmed the decision. On the promoted database, open `deployment.recovery_mode_enabled` in the audit log or its CSV export. The actor ran the local command. Promoted by and Promoted at identify the decision. Data until and Cutoff marker identify the selected point. Previous generation and New generation identify the change.                         |
| Source unavailable      | Previous database says `unreachable` when the operator could not reach the source to confirm a drain. Otherwise it says `drained`. Drain recorded says whether this copy contains the earlier drain event for that session. An earlier drain may have replicated before contact was lost.                                                                                                                                  |
| Release                 | The source records the named operator in `deployment.schema_migrated` before the final marker. Check the same event on the standby after apply.                                                                                                                                                                                                                                                                            |
| Database administration | Inspect the recovery journal for publisher setup, seed capture, subscription changes, watermark and marker commands, verification, release and drain operations. Seed and verification include installing and removing the short guard. A drain begins or promotes with the guard armed and ends or aborts with it removed. Release includes subscription pause and resume and guard refresh when the publication changes. |
| Cloud administration    | Provider audit logs identify the callers of provider API operations such as creating an instance or changing its availability configuration.                                                                                                                                                                                                                                                                               |

Under `AUTHORITY_KEY.operations/OPERATION_ID/`, the recovery job creates
`intent.json` before starting a control command and `outcome.json` after it
finishes. Each contains the same operation ID, step name and operator, its
timestamp and its outcome. Neither contains connection details. The records
bracket the entire quiet window. Application writes never wait for them.
If the intent cannot be recorded, the step stops before its SQL runs.

If a command reports **started, outcome unknown**, inspect the operation ID
and compare the live database, marker and guard state with the authority
before retrying. The command may still be running or its SQL may have
committed. A failed command can also have completed some steps. Use
`recovery_journal PROVIDER BUCKET KEY read` to check again. Include
`--region REGION` for AWS journal commands.

## Monitor and rehearse

For Iki-run database connections use `IKI_DB_SSLMODE=verify-full`,
`IKI_DB_CHANNEL_BINDING=require`, the CA path in `IKI_DB_SSLROOTCERT`, and
its digest in `IKI_DB_SSLROOTCERT_SHA256`. Use the corresponding
`IKI_RECOVERY_DB_SSLROOTCERT` and `IKI_RECOVERY_DB_SSLROOTCERT_SHA256`
when the standby uses a different CA. Dedicated PostgreSQL management
logins use SCRAM over these connections.

Run `observe_recovery_standby` as a recovery identity with the publisher
connection string on stdin and its pinned CA digest and secret version
in the `--publisher-*` options. The observer checks the publisher login
without reading PostgreSQL's password catalog. On RDS the observer also
checks the active parameter group and its private endpoint through the
source's read-only role. Treat an unavailable policy read as an
authentication check failure in Backup Health. Regional promotion can
proceed from the recovery journal when the source control plane is
unavailable. At each scheduled rotation
issue a version for the replacement login, run `standby_subscription --operator OPERATOR
rotate-publisher` with the same inputs as `create-seed`, and use
`seal_standby_marker --operator OPERATOR` to prove replay on the same slot. Disable the old
login and revoke its execution privilege on
`public.iki_standby_scram_policy()`. Update the observer to test the
replacement version. It also
reports the last applied heartbeat, publisher-slot retention and apply errors.
A broken connection retries the existing slot. During normal service, the
observer marks a failed apply when errors increase on two successive readings
from a reachable publisher and the last applied marker stays fixed. A growing
two-minute backlog calls for checking CPU, memory and I/O and then resizing
from the capacity plan. A resize can interrupt apply briefly. Keep serving
on the source, make sure the slot has headroom, then check catch-up on the
same slot. Backup Health warns at 50% of the reserve, pages at 75%, and
pages when lag exceeds 30 minutes on AWS or 5 minutes on Google Cloud.
Check locked backup freshness and file replication independently.

Use `deploy/dev/recovery-standby-test.sh kind-iki` for the two-PostgreSQL
release and recovery exercise on a local kind node whose address the host
can reach. It creates its own namespace and databases.
The AWS and Google Cloud ownership policies are exercised by `tofu test`
in each recovery root. Exact managed PITR timing, origin privileges, TLS,
source-loss promotion and locked backup restores require the approved
provider probes and live proofs.

The live driver `deploy/live/standby_proof.py` takes a private scenario with
separate source and recovery identities and an explicit phase. Keep the
scenario, provider IDs, terraform inputs and real evidence outside the
repository. The scenario supplies commands for `preflight`, `probe`,
`steady`, `promotion-before-fence`, `promotion-fence-detach-resize`,
`promotion-attached`, `release` and `history`, plus teardown and the
service-native inventory checks. Each command identifies its scope as
`source` or `recovery`. Use a separate work directory for each run and
record the candidate build in the evidence it submits. The phase receipt
records completed commands, so an interrupted attachment can resume without
redoing its earlier steps. The driver runs the existing list-price ledger
command for both identities after each stage and teardown.

Run the local rehearsal before any paid probe. It exercises the live driver
with fake cloud CLIs, the actual kind rollout, short-lived credentials, a
failed attachment and teardown errors. The separate cloud approvals cover
the probe and full-stage resource windows.
