# Disaster recovery

Iki’s production deployments use local point-in-time recovery on AWS and Google
Cloud. Regional recovery uses a PostgreSQL standby in an independently administered
recovery account or project. The regional recovery point target is 30 minutes on
AWS and five minutes on Google Cloud. The time-to-serve target is four hours on
both clouds. See [ADR 0377](adr/0377-recovery-administrators-own-the-database-standby.md)
and the [recovery standby runbook](recovery-standby.md).

| What           | Local protection                | Recovery protection                                |
| -------------- | ------------------------------- | -------------------------------------------------- |
| Database       | Native PITR                     | Recovery-owned logical standby with locked history |
| Durable files  | Versioned storage               | Replicated versions and independent locked copies  |
| Secrets        | Encrypted provider secret store | Approved recovery escrow                           |
| Infrastructure | OpenTofu and encrypted state    | Recovery-owned state and the pinned release        |

For AWS commands below, use `out() { tofu -chdir=deploy/aws/production output -raw "$1"; }`.

`iki-server check_restore` decides whether a restore is whole, whichever
way it was made. It checks that every migration is applied, every encrypted
value decrypts, and every file and artifact is in storage at its size. It
also says how far the data reaches. Run it before anyone signs in.

## Deployment and recovery regions

Both production templates require a primary region (`region`) and a
different disaster recovery region (`dr_region`). Use these templates only
if your data placement policy permits at least two regions on the chosen
cloud. For a single-country requirement, both regions must be in that
country.

The recovery-side root provisions the standby and its locked database history
in the recovery region. The source keeps local backups. The production roots
place file and secret replicas in the approved locations. Review Cloud Storage's
dual-region bucket and state and key locations separately on Google Cloud.

## Be ready, before you need it

- **A certificate in the DR region.** ACM certificates are regional: issue
  one there for Iki's host name, and note its ARN.
- **A short DNS TTL** on Iki's host name, such as 60 seconds, so switching
  takes effect quickly.
- **This repository, and your `terraform.tfvars`, somewhere the region's
  loss doesn't take**, such as your Git host.
- **Watch replication** in [Admin → Backup health](#backup-health). The standby
  observer reports the last applied point, slot health and its locked history.
  The source collector reports local PITR and file replication separately.
- **A drill every quarter**, timed against the recovery target.

## Fence the deployment

Use the affected cluster's context. Pause any automation or operators that
can restart Iki or apply migrations. If using [idle activation](idle-activation.md#upgrades-maintenance-and-recovery),
close its public routes and fence its external scaling controllers first. Fence direct database and bucket
writers outside Iki, and stop self-hosted workers and any of this
deployment's run machines still active on the VM tier. Keep the fence in
place until the restore passes verification. In a regional outage, isolate
the old deployment at the cloud level if its Kubernetes API is unreachable.
Keep it isolated on return until the workloads below are stopped.

Hold the maintenance, verification and backup-health CronJobs suspended before
stopping their running Jobs. The commands skip a CronJob the
release doesn't have. The fence holds each one under a field manager of
its own, `iki-fence`, and takes the field from whoever set it before, so
the hold always lands. A Helm upgrade neither conflicts with the hold nor
lifts it. A CronJob runs again only once neither the fence nor
recovery mode holds it: [lift the fence](#lift-the-fence) when the
recovery or upgrade is done. Run these commands in Bash from the
affected context.

```console
set -euo pipefail
for cronjob in iki-maintenance iki-verify-records iki-backup-health; do
  if kubectl -n iki get cronjob "$cronjob" -o name --ignore-not-found | grep -q .; then
    printf '{"apiVersion":"batch/v1","kind":"CronJob","metadata":{"name":"%s"},"spec":{"suspend":true}}' "$cronjob" |
      kubectl -n iki apply --server-side --field-manager=iki-fence --force-conflicts -f -
  fi
done
```

Then delete the CronJobs' Jobs: their finished pods stay until their Jobs
go, and the wait below would time out on them. Scale the Deployments down
and wait for their pods to exit, including the provisioner, before
deleting run Jobs.

```console
set -euo pipefail
kubectl -n iki get jobs -o json |
  jq -r '.items[] | select(any(.metadata.ownerReferences[]?; .kind == "CronJob" and (.name == "iki-maintenance" or .name == "iki-verify-records" or .name == "iki-backup-health"))) | .metadata.name' |
  while IFS= read -r job; do
    kubectl -n iki delete job "$job" --ignore-not-found --cascade=foreground
  done
kubectl -n iki scale deploy --all --replicas=0
kubectl -n iki wait --for=delete pod \
  -l 'app.kubernetes.io/instance=iki,app.kubernetes.io/component notin (maintenance,migrate)' \
  --timeout=10m
kubectl -n iki delete job iki-migrate --ignore-not-found --cascade=foreground
```

For each run namespace configured by `containerTier.namespace` and
`containerTier.extraNamespaces`, delete Iki's Jobs and their pods. Repeat
for any namespaces that still hold Jobs from this deployment's previous
configuration.

```console
kubectl -n iki-runs delete jobs -l app.kubernetes.io/managed-by=iki-provisioner --cascade=foreground
```

Confirm the CronJobs are suspended and no writer pods or run Jobs remain before
restoring. Keep reconciliation paused during the checks.

### Lift the fence

Lift the hold once the deployment serves again and nothing the fence
protects remains at risk: after leaving recovery mode, or once an
upgrade's rollback retention arrangements are in place. While recovery
mode is on, the CronJobs stay suspended until it ends.

```console
set -euo pipefail
for cronjob in iki-maintenance iki-verify-records iki-backup-health; do
  if kubectl -n iki get cronjob "$cronjob" -o name --ignore-not-found | grep -q .; then
    printf '{"apiVersion":"batch/v1","kind":"CronJob","metadata":{"name":"%s"},"spec":{}}' "$cronjob" |
      kubectl -n iki apply --server-side --field-manager=iki-fence -f -
  fi
done
```

## Recover earlier file versions

Use the recovered database's file records and the storage version list to
identify each missing or damaged object. Recover the matching bytes, and
verify their size and recorded checksum. For an unpinned key, make the
matching version live at the same key. Keep pinned version IDs intact.

- **AWS:** Find earlier versions with `aws s3api list-object-versions` in
  the production bucket, or in the S3 replica for a regional restore.
  If the right data is hidden behind a delete marker, a recovery operator
  can remove that marker by version ID. Otherwise copy the selected version
  to the same key if it needs to become current. Pinned versions already
  resolve by ID in either bucket.
- **Google Cloud:** List earlier generations with
  `gcloud storage ls --all-versions` in the same versioned dual-region bucket.
  List soft-deleted generations with `gcloud storage ls --soft-deleted`.
  Use `gcloud storage restore 'gs://BUCKET/KEY#GENERATION'` to recover
  a deleted generation. Restore or copy an older generation to the live
  key if the record reads the current object. A restore creates a new
  generation, so an object pinned to a generation must still resolve at
  the recorded generation. Coordinate recovery of registered files with
  the owners of their storage.

Retiring a discarded draft upload only changes the file catalog in the
database. Its append-only metadata and content-addressed object are kept
at their original IDs and keys. An earlier database recovery point can
still resolve those bytes. See [ADR 0342](adr/0342-discarded-draft-files-age-out-of-files.md).

## Verify before resuming writes

For a new recovery cluster, set `recoveryMode=true` and
`recoveryVerificationOnly=true` on the Helm install. The Deployments
stay at zero, maintenance stays suspended and the migration hook is
skipped. For an existing deployment, keep the fence in place and use
the web Deployment with the image and settings that match the restored
database. Check that the database address, storage bucket and any bucket
aliases point to the recovery environment. Keep the independent
`recovery-receipts/` prefix from the source deployment available.
Set `RESTORE_TIME` to the timestamp selected when restoring the database
and `OPERATOR` to the person or deployment identity running recovery.

Run a one-off Job with the web Deployment's identity, environment and
network policy. Its only command is the restore check. The Deployment
stays at zero.

```console
set -euo pipefail
kubectl -n iki get deploy iki-web -o json |
  jq --arg point "$RESTORE_TIME" --arg operator "$OPERATOR" '{
    apiVersion: "batch/v1", kind: "Job", metadata: {name: "iki-check-restore"},
    spec: {backoffLimit: 0, template: (.spec.template
      | .spec.restartPolicy = "Never"
      | .spec.containers = [.spec.containers[] | select(.name == "web")
          | del(.startupProbe, .livenessProbe, .readinessProbe, .lifecycle)
          | .args = ["check_restore", "--external", "--hashes",
            "--restored-at", $point, "--operator", $operator]])}
  }' |
  kubectl -n iki create -f -
kubectl -n iki wait --for=condition=complete job/iki-check-restore --timeout=4h
kubectl -n iki logs job/iki-check-restore
```

The Job enables recovery mode and captures unresolved work before it
checks the copy. Save the report and its exit status. Correct a failed
check while the deployment remains fenced. Delete the check Job after
saving its report and before retrying it. Retrying the same restore
point preserves the recovery session and its decisions.

Once the check passes, keep `recoveryMode=true` and clear
`recoveryVerificationOnly` to make the web app and exports available
during reconciliation. Set `recoveryReason` and `recoveryOperator` to
the reason people should see and the responsible operator. The recovery
banner and the separate read-only banner both appear after a page load.

Run these commands inside a web pod using the restored database. The
restored copy must remain isolated from source writers and workers.

```console
iki-server recovery_mode reconcile --operator "$OPERATOR" --reason "Compare outside receipts"
iki-server recovery_mode status --json
iki-server recovery_mode settle --item "$ITEM_ID" --outcome not_done \
  --operator "$OPERATOR" --reason "Provider confirmed no effects" --evidence "$PROVIDER_REFERENCE"
iki-server recovery_mode disable --operator "$OPERATOR" --reason "Verified the restored work"
```

Use `done` for proven outside effects and `not_done` when the operation
can safely resume. Check the worker's attempt report, the webhook
receiver's message ID, the mail provider's Message-ID, or the connector's
external ID and idempotency record. Use a provider reference that can
be checked again and keep secrets and payloads out of the audit reason.
The receipt scan can be repeated as evidence arrives. A successful
send outside may leave a local run without restored results. Iki
records that decision and holds it from replay.

If some outcomes remain unknown, inspect their IDs and pass one
`--accept ITEM_ID` per item to `recovery_mode disable`, with the reason
for accepting them. Accepted work stays held from replay. To allow
specific work to resume, settle it as `not_done` after verifying the
outside system. See [ADR 0347](adr/0347-recovery-reconciles-outside-effects-before-dispatch.md).

Finally, run the normal Helm upgrade with `recoveryMode=false` and
`recoveryVerificationOnly=false`, with the image the restored database
last finished deploying, pinned by `image.digest`. It needs no recovery
evidence and no override: its migrate Job proves nothing changes and
records `deployment.unchanged` instead
([ADR 0344](adr/0344-deployment-migrations-start-from-a-verified-recovery-point.md#amendment-of-2026-12-07--a-migration-run-that-changes-nothing-needs-no-recovery-point)).
If the Job asks for evidence, the image, plugin lockfile or migrations
differ from what the database records: find out why before going on.
Confirm the expected replicas and traffic, then [lift the fence](#lift-the-fence)
so maintenance runs on its schedule, before resuming external writers. Keep the old deployment fenced after a
regional cutover.

For a planned move to another database endpoint, follow the [verified database cutover](database-cutover.md) runbook.

## Check environment volumes

After losing the account or project, volumes are rebuilt from their pinned setup and
checked against what each version recorded. The recovery copies hold the database and
files, not volume images
([ADR 0373](adr/0373-volumes-are-derived-data-recorded-checked-and-rebuilt.md)). If a
lab's reference data can't be downloaded again, keep your own copy of the source, for
example in a bucket under your own retention, and point the setup at it.

Environments' volumes (reference databases that setup builds fill) are derived data
([ADR 0373](adr/0373-volumes-are-derived-data-recorded-checked-and-rebuilt.md)). Each
version records what it held when it was built. The restore check above confirms that
every ready version has that record. Before people launch runs, read each version back
and compare. Its Job needs the provisioner's Kubernetes identity, so it runs from the
`iki-provisioner` Deployment's template, with only the volume check. The files check
stays with the web identity, which reads the files bucket.

```console
set -euo pipefail
kubectl -n iki get deploy iki-provisioner -o json |
  jq '{
    apiVersion: "batch/v1", kind: "Job", metadata: {name: "iki-check-volumes"},
    spec: {backoffLimit: 0, template: (.spec.template
      | .spec.restartPolicy = "Never"
      | del(.spec.initContainers)
      | .spec.containers = [.spec.containers[] | select(.name == "provisioner")
          | del(.startupProbe, .livenessProbe, .readinessProbe, .lifecycle)
          | .args = ["check_restore", "--volumes", "--only", "volumes"]])}
  }' |
  kubectl -n iki create -f -
until kubectl -n iki get job iki-check-volumes -o jsonpath='{.status.conditions[*].type}' |
  grep -qE 'Complete|Failed'; do sleep 15; done
kubectl -n iki logs job/iki-check-volumes
kubectl -n iki get job iki-check-volumes -o jsonpath='{.status.succeeded}' | grep -qx 1
kubectl -n iki delete job iki-check-volumes
```

A Job in each run namespace mounts each version read-only, as runs' pods do, and
`iki-worker manifest` reads it. On Google Cloud's VM tier, a small Compute Engine
machine gets a read-only disk made from each version's image, reads it the same way and
says what it found on its console. The check deletes it after. Reading takes as long as
reading the bytes: give large volumes `--volume-timeout` in seconds (an hour by
default). A version that holds other contents than recorded fails the check by name.
Retire it under **Compute → Volumes** and build the environment again. Versions on AWS's
VM tier can't be read by this check yet, and fail it, saying so.

After losing the account that held the snapshots, every version is lost. Under
**Compute → Volumes**, build each environment again, with the same plugin version, then
run the check again. A lost version passes only if the new build recorded exactly the same
contents. If the check says the rebuild's contents differ, the upstream release has
changed, or the setup isn't deterministic: decide with the data's owner whether runs
may use the new version, and record that decision with the build's reason.

## Read the independent audit stream

Keep a recovery identity with read access to the archive and its decryption
key, independent of the database and application. Restrict the working
directory and temporary disk to that identity. Allow space for the inputs
and the reader's temporary SQLite tables of parts and complete bodies.
Collect one deployment at a time. Include the original and promoted
destinations after a move or restore. Use a broad collection interval,
including complete windows before and after the point, to allow late
delivery. A log timestamp can be far from the database event time.

**Google Cloud.** Grant the recovery identity access to the log bucket's
view. Set `PROJECT`, `REGION` and `NAME` from the production configuration.
Confirm a recent `stream.checkpoint` and the bucket lock before setting
`audit_archive.verified`. Keep operational queries on that view.

```console
umask 077
gcloud logging buckets describe "$NAME-audit" --location="$REGION" --project="$PROJECT"
gcloud logging read 'jsonPayload.logger="iki.audit"' --project="$PROJECT" \
  --bucket="$NAME-audit" --location="$REGION" --view=_AllLogs --freshness=7d \
  --format=json | jq -c '.[] | .jsonPayload' > audit-stream.jsonl
```

**AWS.** Use the bucket and key from the production `audit_archive`
output. Grant the reader `s3:ListBucketVersions`, `s3:GetObjectVersion`
and `kms:Decrypt` for that archive. Check default retention separately.
Fetch the retained versions, including those under a delete marker.
Run in an empty directory. Narrow the prefix to complete UTC days when
needed and include the adjacent days.

```bash
set -euo pipefail
umask 077
aws s3api get-object-lock-configuration --bucket "$BUCKET"
aws s3api list-object-versions --bucket "$BUCKET" --prefix windows/ --output json |
  jq -r '.Versions[] | [.Key,.VersionId] | @tsv' > versions.tsv
while IFS=$'\t' read -r key version; do
  aws s3api get-object --bucket "$BUCKET" --key "$key" --version-id "$version" part.jsonl >/dev/null
  cat part.jsonl
done < versions.tsv > audit-stream.jsonl
```

**Installer.** On a separate machine, use the recovery kit to
[open the backup](installer.md#read-the-backups-on-another-machine).
Set `POINT` to the point snapshot ID. Compare the size and hash with
the point manifest before use.

```console
umask 077
restic dump "$POINT" /var/lib/iki-installer/audit/point.jsonl > audit-stream.jsonl
restic dump "$POINT" /run/iki-backup/point/point.json | jq .audit
wc -c audit-stream.jsonl
sha256sum audit-stream.jsonl
```

**Check completeness.** Expect a checkpoint at least once a minute
while the publisher is active. Check that the interval covers the known
deployment receipt and extends to a recent checkpoint. A lost tail needs
that external check. Use `rollback_point --audit-stream` below to verify
the links, counts, IDs, parts and digests offline. It reports superseded
windows on stderr. Preserve them for the Auditor. To investigate an
abandoned branch, use an archive cut ending before the recovery fork.
The reader chooses by database `occurred_at`, then event ID. Name
`--attempt` explicitly for a legacy receipt without database time.

On a gap, stop and widen the interval. Check Backup health, the tasks
runner, collector buffers, disk and archive access. The publisher reports
a local flush. Confirm the actual copy by reading the destination.
Recover missing lines from retained pod logs or another archive and
check again. Never discard an incomplete window to select an older point.

## Prepare a recovery point for an upgrade

Before scheduling an upgrade, [preflight the exact hop](upgrade-preflight.md) and
save its approved JSON for the migration Job.

Every Helm upgrade or rollback that runs migrations against an initialized
database requires verified recovery evidence. The migration Job records
the attempt before changing the database. It consumes one point per
attempt. Use a fresh point if the Job began migrating and failed. A Helm
upgrade that changes nothing, the build the database last finished
deploying with nothing to migrate, needs neither evidence nor an override:
the Job proves it from the database and records `deployment.unchanged`.
Nothing can declare a run unchanged.

If Helm reports that "the server is currently unable to handle the
request", the cluster's API server was briefly unavailable. Wait a minute
and run the same command again. If its Job then refuses with "A migration
began after this recovery marker", run the command once more without the
evidence reference. If the first Job finished, the database already
records this build and the Job records `deployment.unchanged`. If the Job
asks for evidence, the first Job began migrating and failed: use a fresh
point.

1. Retain the current server image by digest, its deployment configuration,
   and the immutable versions of the secrets needed to run it. Set
   `migrate.recovery.keyVersions` to a map of secret names to provider
   version IDs, such as `secret-key: projects/…/secrets/…/versions/7`.
   Include the Django, encryption and bundle-signing keys used by the
   deployment. Keep the key material in the deployment's secret store.
   During an encryption rotation, keep the outgoing Fernet key among the
   candidate's decryption keys until the new deployment starts.
2. Fence writers and file-expiry jobs as described above. In an operator
   Job using the current server image and source configuration, invoke
   `iki-server prepare_recovery_point --image "$SOURCE_IMAGE" --operator "$OPERATOR"`
   against the source database. Keep the marker ID and time. A cluster
   principal authorized to deploy runs this command and records their
   identity or the responsible automation identity.
3. Choose a UTC time after the marker that the database provider can
   restore. Restore that exact time to an isolated instance. On AWS use
   RDS point-in-time restore and keep the source instance or automated
   backup ARN. On Google Cloud use Cloud SQL point-in-time clone and
   keep the source instance and clone operation identifiers. A site
   with logical snapshots can take one after the marker and use the
   snapshot's recorded point and immutable backup identifier. Keep the
   tested recovery artifact until the rollback window closes.
4. Run the current image against the isolated copy with the source key
   versions and reads to the storage that recovery will use. Treat the
   manifest as access-controlled backup data. Use an immutable archive
   locator, and save the manifest and evidence outside the deployment.

   ```console
   iki-server verify_recovery_point      --image "$SOURCE_IMAGE" --marker "$MARKER" --restorable-at "$RESTORE_TIME"      --backup "$BACKUP_ID" --manifest "$MANIFEST_ARCHIVE_URI"      --manifest-output versions.jsonl --evidence-output evidence.json
   ```

   Verification reads each referenced object version and compares its
   SHA-256 with the database. It includes registered files, kept run
   artifacts and checkpoints, and ready exports. Stage and import work
   in progress may be restarted. Coordinate retention with external
   bucket owners. Preserve the manifest's versions through the rollback
   window, including the files normally removed by housekeeping.

5. After archiving the manifest, make a one-use Secret in Iki's namespace.
   Pass its name in `migrate.recovery.evidenceSecret` for the deployment.
   Use a candidate pinned by `image.digest`. Set `migrate.preflightSecret`
   to the Secret containing the approved `report.json` for an upgrade.

   ```console
   kubectl -n iki create secret generic "$POINT_SECRET" --from-file=evidence.json      --dry-run=client -o json |
     jq '.immutable = true' | kubectl -n iki create -f -
   helm upgrade iki ./deploy/helm/iki -n iki -f production-values.yaml      --set-string "migrate.recovery.evidenceSecret=$POINT_SECRET"
   ```

   Evidence expires 24 hours after the restore point. Keep the audit ID
   printed by the migrate Job with the archived manifest and deploy
   record. Remove the temporary Secret and its reference after the Job
   finishes. The upgrade leaves the fence's hold on the CronJobs:
   [lift the fence](#lift-the-fence) when the release and its rollback
   retention arrangements are in place.

If the upgrade cannot proceed and an emergency warrants it, supply a
one-time Helm values file with `migrate.recovery.overrideReason` and
`migrate.recovery.overrideOperator`, with the evidence reference unset.
Name the incident and decision maker. The Job writes an append-only
override event before migrating, including when the migration later
fails. Preserve the Job's audit ID and remove the override values after
use. Existing deployments adopting the guard need the preparation and
verification commands in their outgoing image. An operator can backport
them to that build or record an explicit adoption override.

### Roll back to the recorded point

When a check after an upgrade finds a problem, roll the deployment back to the
point its deploy record names. Archived evidence and the `iki.audit` stream
must be readable even if the primary database is lost. Each command below runs
in an operator Job of the **source** image, the one the upgrade replaced,
with the source configuration and key versions.

1. Find the point to recover. From the archived audit stream, as JSON lines,
   or, if the primary database can still be read, from it:

   ```console
   iki-server rollback_point --audit-stream audit-stream.jsonl --output rollback-point.json
   ```

   It prints the attempt, the backup and `restorable_at`, the source image
   digest, plugin lockfile and key versions, and the candidate. It takes the
   newest deploy attempt; name another with `--attempt`. An emergency override
   recorded no point, and has none to roll back to.

2. Fence the failed deployment as described above. Keep its database: it holds
   the failed upgrade's work, and the auditors' copy of what happened.
3. Restore `recovery.backup` at `recovery.restorable_at` into a new database
   instance, as when the point was verified. On Google Cloud, set the
   production root's `restored_database` to a new instance cloned from the
   failed one at that time, and make it with the `restore_database` output
   ([ADR 0375](adr/0375-a-restored-database-is-made-by-its-restorer-and-adopted.md)):

   ```console
   # restored_database = { instance = "iki-production-r1",
   #   point_in_time = "<restorable_at>", source_instance = "iki-production" }
   eval "$(tofu output -raw restore_database)"
   ```

4. Against the new database, make the manifest's file versions current. Use
   the manifest archived with the point: the command refuses any other.

   ```console
   iki-server restore_file_versions --rollback-point rollback-point.json \
     --manifest versions.jsonl --operator "$OPERATOR" --reason "$INCIDENT" --dry-run
   ```

   Run it again without `--dry-run`. A pinned version is only checked. An
   unpinned object written over after the point has its manifest version made
   current again. A version that is gone is named; recover it as in
   [Recover earlier file versions](#recover-earlier-file-versions).

5. Check the restore with the source image, then as any restore:

   ```console
   iki-server verify_rollback --rollback-point rollback-point.json \
     --manifest versions.jsonl --image "$SOURCE_IMAGE" --operator "$OPERATOR"
   iki-server check_restore --external --hashes --restored-at "$RESTORE_TIME" \
     --operator "$OPERATOR"
   ```

   `verify_rollback` fails unless the evidence's signature verifies, the
   database is the point's and not one the upgrade touched, and the image,
   plugin lockfile, key versions and files are the source's. Run
   `check_restore --volumes` too, as in
   [Check environment volumes](#check-environment-volumes).

6. Point the deployment at the new database, and deploy the source image by
   digest with its recorded plugin lockfile and secret versions, with
   `recoveryMode=true`. On Google Cloud, take the failed instance and its
   database out of OpenTofu's state, keep the instance, and let the next apply adopt the
   clone, and point the database secrets at it:

   ```console
   tofu state rm module.database.google_sql_database_instance.this \
     'module.database.google_sql_database_instance.dr[0]'
   tofu apply
   deploy/gcp/scripts/rehost-database-secrets.sh "$PROJECT" iki-production "$(tofu output -raw database_address)"
   ```

   With recovery copies, have their administrators set the recovery-copies
   reseed the standby after the restored writer is verified. Reconcile outside effects as in
   [Verify before resuming writes](#verify-before-resuming-writes), then
   leave recovery mode with the normal Helm upgrade of the source image.
   The restored database last finished deploying that build, so the
   upgrade needs no evidence or override. Then [lift the fence](#lift-the-fence)
   and resume writes.

Work done after the point under the failed version is not in the restored
database. The archived stream and the failed deployment's database still hold
it, for whoever re-enters what's needed. The dev cluster's release exercise
(`make dev-release-exercise`) runs these steps on every nightly
([ADR 0344](adr/0344-deployment-migrations-start-from-a-verified-recovery-point.md)).

## Backup health

Org Admins see **Admin → Backup health** in the web app
([ADR 0366](adr/0366-backup-health-is-shown-and-told-against-targets.md)).
It lists each check with what was measured, its target and its state: good,
warning, failing or can't be read. The checks are:

| Check                       | Measured                                         | Default target                          |
| --------------------------- | ------------------------------------------------ | --------------------------------------- |
| Audit publisher and backlog | Last completed window and oldest pending receipt | Five minutes                            |
| Record verification         | Time since the last complete comparison          | Eight days                              |
| Database recovery point     | Age of the latest local PITR point               | Five minutes                            |
| Recovery standby            | Age of the last durably applied heartbeat        | 30 minutes on AWS, five on Google Cloud |
| Failed backups              | Provider-reported failures in the last 24 hours  | None                                    |
| File replication lag        | Lag reported for the files bucket                | 15 minutes                              |
| Last verified restore drill | Age of the successful drill receipt              | 90 days                                 |

The standby also reports the verified cutoff during a fence, locked history,
source slot retention, authentication and the authority's reachability. Locked
file retention and replication are checked separately. Access the same report
through `GET /api/v1/backup-health`, Python `client.backup_health()` or the
`get_backup_health` MCP tool.

Record verification runs weekly at 03:17 UTC on Sunday. Set the Helm
values `verifyRecords.schedule` (UTC cron) and `verifyRecords.maxAgeDays`
together, allowing time for a delayed start and four hours to finish.
On a single machine use the [installer timer](installer.md#record-verification).
Check the `record_verification` reading even when backups are disabled.
“Not yet” means the first result is pending. If the first record check
hasn't finished within the configured interval after installation, Iki
shows an overdue warning. The audit publisher waits for the first event.
`iki_backup_health_alert` reports `records_mismatch`, `records_unavailable`,
`records_interrupted` and `records_overdue`. Ask an Auditor to check the
individual events before correcting a record. Reinstall missing types.
For a missed start, verify the scheduler and the deployment fences.
After lifting the fence, run the Job to resume from its last completed
batch or start a new comparison if the previous one finished.

```sh
kubectl -n iki create job "iki-verify-$(date +%s)" --from=cronjob/iki-verify-records
```

Set targets with `backupHealth.targets` using `databaseMinutes`,
`standbyMinutes`, `fileReplicationMinutes` and `restoreDrillDays`. The source
collector reads local backup telemetry and file replication every two minutes.
The recovery observer writes the standby report through the authority journal.
Google Cloud's Turbo Replication reports numeric file lag and adds a per-GB
charge. A missing or stale sample is shown as unreadable.

A deployment with no provider integration shows each check as one Iki can't
read. A deployment known to have no PITR can declare
`backupHealth.provider=disabled`: its database check fails, saying point-in-time
recovery is off.

The single-machine installer declares `installer`
([ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md)). Until its
backups are configured, the database check fails and says how to configure them.
After that, the installer reports each backup and restore test to Iki
(`iki-server record_backup` and `record_restore_test`). The page then shows how old
the latest recovery point is against its schedule, the files and keys it holds,
failed backups in the last 24 hours, whether a copy is kept off the machine, and the
latest restore test. A Backups card shows where backups go, how often, what's kept
and when the recovery kit was issued. A failed restore test fails its check and is
told like any other condition until a later test passes. See
[Back up and test a restore](installer.md#back-up-and-restore-test).

Iki tells Org Admins, in Iki and by email unless they turn it off, when a
condition lasts. Critical conditions are sent after five minutes and warnings
after ten. Iki sends a second notice when the condition clears. Each notice is
audited as `backup_health.alerted` or `backup_health.cleared` and is available to
organization webhooks and the chart's Prometheus alerts.

## Restoring in the same region

For data lost or damaged while the region still stands, such as a mistaken
bulk change or a bad migration:

1. [Fence the deployment](#fence-the-deployment).
2. Restore the database to just before the damage, as a new instance
   beside it:

   ```console
   aws rds restore-db-instance-to-point-in-time \
     --source-db-instance-identifier iki-production \
     --target-db-instance-identifier iki-production-restored \
     --restore-time 2026-11-16T09:41:00Z \
     --db-subnet-group-name iki-production \
     --vpc-security-group-ids "$(out database_security_group_id)" \
     --db-parameter-group-name iki-production-postgres17 \
     --multi-az --no-publicly-accessible --deletion-protection
   ```

3. Swap their names, so the restored one answers at the host name the
   secrets already hold. Rename the damaged one first, and wait for each:

   ```console
   aws rds modify-db-instance --db-instance-identifier iki-production \
     --new-db-instance-identifier iki-production-damaged --apply-immediately
   aws rds modify-db-instance --db-instance-identifier iki-production-restored \
     --new-db-instance-identifier iki-production --apply-immediately
   ```

4. Hand the restored instance to OpenTofu, which puts back what a restore
   doesn't carry over (monitoring, logs' export). Its master user comes with
   it, still a member of `rds_iam`, so it signs in with IAM tokens as before
   ([ADR 0371](adr/0371-the-aws-database-master-signs-in-with-iam-tokens-alone.md)):

   ```console
   tofu state rm module.database.aws_db_instance.this
   tofu import module.database.aws_db_instance.this iki-production
   tofu apply
   ```

5. [Recover earlier file versions](#recover-earlier-file-versions) where needed,
   then [verify the restore before resuming writes](#verify-before-resuming-writes).
6. Keep the damaged instance while you investigate, then lift its deletion
   protection and delete it.

## Recovering from a lost region

Use the recovery-side identity and follow
[Promote or recover history](recovery-standby.md#promote-or-recover-history).
If the original writer is reachable, [fence the deployment](#fence-the-deployment).
Confirm it is drained or unreachable, preserve the verified
cutoff, and detach the subscriber before enabling serving. The recovery
control plane switches DNS, revokes the old workers, supplies the serving
secrets and keeps dispatch paused until reconciliation succeeds.

Attach the existing recovery-owned database to the serving cluster over its
private route. Set the production root's `recovery.database` from that endpoint
and its subnet ranges. Run `iki-server check_restore` before accepting writes.
For a historical cutoff, restore the selected locked point into a private
recovery-side instance and attach that instance by the same procedure.

When the earlier region returns, rebuild a fresh standby there from the current
writer. Record acknowledged writes beyond the recovered cutoff and keep them
outside the recovered database.

## Signing in as the database's master user

RDS's master user signs in with IAM tokens alone
([ADR 0371](adr/0371-the-aws-database-master-signs-in-with-iam-tokens-alone.md)).
No password of it is kept anywhere: not in Secrets Manager, OpenTofu's state
or a vault. A stored master password is a standing credential to protect,
rotate and audit, and RDS refuses to make a read replica of a database whose
master password it manages itself. Iki uses the master only to create its
two roles.

To sign in as the master, allow your IAM identity `rds-db:connect` on the
`database_master_user_arn` output, then connect from inside the cluster,
which is the only place the database admits connections from, with a token
as the password:

```console
aws rds generate-db-auth-token --hostname "$(out database_address)" \
  --port 5432 --username iki_admin
```

A token lasts 15 minutes, and CloudTrail records the IAM policy change that
allowed it. Signing in with it isn't recorded there; the database's own
connection log records it.

If the master can no longer sign in with a token, for example because
someone revoked its `rds_iam` membership, an operator with AWS rights takes
it back by setting a new master password. RDS also restores the master's
privileges when its password is set
([Master user account privileges](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/UsingWithRDS.MasterAccounts.html)).
CloudTrail records the change as `ModifyDBInstance` (without the password),
and the database's events record the reset:

1. Run `deploy/aws/scripts/create-database-roles.sh <deployment>`. If the
   master no longer has `rds_iam`, it sets a one-time password held only in
   its memory, grants `rds_iam` again, and shows the password no longer
   signs in. It then checks the roles.
2. If you need a session as the master yourself while it lacks `rds_iam`,
   set a password with `aws rds modify-db-instance --apply-immediately`.
   Pass it with `--cli-input-json file://…`, from a file only you can read,
   so it never appears on a command line. Sign in, then run step 1 so the
   master signs in with tokens alone again. Treat the password as spent:
   step 1 makes it useless.

Record who did it, when and why. The CloudTrail event is the evidence.

## Drills

Every change runs a restore in CI
([`deploy/dev/restore-test.sh`](../deploy/dev/restore-test.sh)): it backs
up the dev cluster's database, restores it into a new one, and fails unless
`check_restore` passes and nothing was lost. Production's procedure is
proven by drills:

- **Quarterly**: restore the database in the same region to a new instance,
  point a staging install of Iki at it, run `check_restore`, and time it.
- **Yearly**: recover into the DR region as above, in a separate account
  or with another name, short of switching DNS, and time it against the
  RTO. Drill both direct standby promotion and isolated restore of a retained standby backup.

Record each drill's date, timings, `check_restore`'s report and what you
changed after it, for your validation file.

For a drill with a recovery marker and a verified file manifest, record
the result on its source deployment with
`iki-server record_restore_drill --evidence evidence.json --operator "$OPERATOR"`.
Record it before running a subsequent migration.

## Recovering after loss of source credentials

Keep the recovery state, release image and plugin lock, application key versions,
file bucket and vault references available to the recovery administrators. Use the
recovery journal to select the standby cutoff or its locked history. The
[standby procedure](recovery-standby.md#promote-or-recover-history) works with
recovery credentials alone.

On Google Cloud, run `deploy/gcp/scripts/escrow-secrets.sh` after provisioning
and at every rotation. Retain each decryption key while a record or backup
depends on it. Restore file versions for the selected cutoff before verifying
the recovered deployment.

### Runs' images after losing the source

Plugins pin each environment's image by its digest, in the registry the source
deployment's build pushed it to, which goes with the source. Keep each released
image in the recovery project's `<deployment>-recovery-images` registry as it's
released, copied with its digest kept:

```console
crane copy "$SOURCE_REGISTRY/live_check-machine@sha256:…" "$RECOVERY_REGISTRY/live_check-machine:v1.4"
```

Then set the restored deployment's `images.registryAliases`, one entry per source
repository, each a whole repository URL:

```yaml
images:
  registryAliases:
    us-central1-docker.pkg.dev/lost-project/iki-production-plugins: us-central1-docker.pkg.dev/recovery-project/iki-production-recovery-images
```

Run pods, VM-tier machines, setup builds and warm workers then pull each image
pinned in a source repository from the mirror, by the same digest
([ADR 0375](adr/0375-a-restored-database-is-made-by-its-restorer-and-adopted.md)).
Only references pinned by a digest are moved. Runs and launches keep the
plugin's reference; each launch's `worker.launched` audit event names the
reference pulled. Signatures are checked against the digest, so the approvals
the source's build made still apply: keep the approvals repository readable,
or copy it too.

For new instrument registrations, set `files.registrationPolicy` to `warn`,
`refuse`, or `copy`. With `warn` and a configured window, a pinned version
without enough confirmed retention is flagged on the registration and file.
`refuse` requires a configured window and sends the operator to upload a copy
when the lock cannot be verified. `copy` retains Iki-owned bytes and shows the
source on the file page. A previously registered file keeps its original
registration decision. Check the existing catalog before relying on an
instrument bucket's retained data.
