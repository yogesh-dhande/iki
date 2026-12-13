# Disaster recovery

How a production deployment on AWS
([`deploy/aws/production`](../deploy/aws/production)) comes back after
losing data or its region, and how you prove it would.
[ADR 0097](adr/0097-reference-aws-infrastructure-in-opentofu.md) sets the
targets. Losing the region loses at most **30 minutes of data** (RPO): the
database's copy in the DR region is RDS's replicated automated backups, whose
latest restorable time a drill measured 7 to 21 minutes behind. With the
[regional recovery tier](#the-regional-recovery-tier) on, a read replica in the
DR region brings that to about **5 minutes**. Restoring in the same region
uses point-in-time recovery, to within 5 minutes. Either way, Iki serves again
**within 4 hours** (RTO).
[ADR 0099](adr/0099-restores-are-checked-and-tested-automatically.md) and
[ADR 0100](adr/0100-recovering-from-a-lost-region-from-the-same-code.md)
cover the checks and the recovery. On Google Cloud
([`deploy/gcp/production`](../deploy/gcp/production), ADR 0107), the
database's replica is promoted and the dual-region files bucket adopted
instead. The replica is seconds behind, so losing a region loses at most 5
minutes of data there. Its runbook's
[Recovering from a lost region](../deploy/gcp/production/README.md#recovering-from-a-lost-region)
has the provider-specific steps. Both clouds use the fencing and verification below.

For the recovery-owned logical standby, follow the [standby runbook](recovery-standby.md)
and [ADR 0377](adr/0377-recovery-administrators-own-the-database-standby.md).
That topology becomes the production recovery path after both live proofs pass.

Commands run from the repository's root, with the production runbook's
helper: `out() { tofu -chdir=deploy/aws/production output -raw "$1"; }`.

| What               | Kept                                                      | Copied to the DR region                                                                                           |
| ------------------ | --------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| The database       | Multi-AZ with 35 days of point-in-time recovery           | Automated backups and transaction logs for 35 days by default, and a read replica with the regional recovery tier |
| Durable files      | S3 keeps earlier versions without a lifecycle expiry      | S3 replicates versions to the DR bucket                                                                           |
| Secrets            | Secrets Manager, with a key of their own                  | Replicas, with a key there                                                                                        |
| The infrastructure | This repository's OpenTofu, and its state in the region's | Rebuilt from the same code (below)                                                                                |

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

- **AWS** places RDS backup copies, S3 file versions, and Secrets Manager
  replicas in the recovery region. An enabled RDS read replica also runs there.
- **Google Cloud** places its standard Cloud SQL backups and the default
  read replica in the recovery region. Cloud Storage uses a dual-region
  bucket, and Secret Manager keeps a replica in each region. Review the
  selected multi-region location for bootstrap state and its key, and for
  the key of a custom dual-region files bucket.

When restoring service in the recovery region while the original primary
region is unavailable, choose an approved third region for the recovered
deployment's new copies. The [AWS procedure](#recovering-from-a-lost-region)
and the [Google Cloud procedure](../deploy/gcp/production/README.md#recovering-from-a-lost-region)
show where to set it.

## Be ready, before you need it

- **A certificate in the DR region.** ACM certificates are regional: issue
  one there for Iki's host name, and note its ARN.
- **A short DNS TTL** on Iki's host name, such as 60 seconds, so switching
  takes effect quickly.
- **This repository, and your `terraform.tfvars`, somewhere the region's
  loss doesn't take**, such as your Git host.
- **Watch replication** on [Admin → Backup health](#backup-health). It reads
  the files' replication lag from S3 (`ReplicationLatency`, with
  `replication_time_control`), the backups' from RDS
  (`describe-db-instance-automated-backups`, `RestoreWindow`), and the read
  replica's from CloudWatch (`ReplicaLag`) when the tier is on.
- **A drill every quarter** (below), timed against the RTO.

## The regional recovery tier

How much data losing the region loses depends on the database's copy there
([ADR 0368](adr/0368-aws-can-keep-a-read-replica-in-its-other-region.md)):

| Tier                   | The database's copy in the DR region                              | Data lost (RPO)    | Serving again (RTO) | What it adds                                                                                                     |
| ---------------------- | ----------------------------------------------------------------- | ------------------ | ------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Standard (the default) | Replicated automated backups, 7 to 21 minutes behind when drilled | At most 30 minutes | Within 4 hours      | Nothing beyond the backups' copies                                                                               |
| Regional recovery tier | A read replica, seconds behind, and the replicated backups        | About 5 minutes    | Within 4 hours      | A second database instance of the database's class in the DR region, its storage, and cross-Region data transfer |

Both tiers restore within the region to within 5 minutes. With the tier on, a
recovery from losing the region falls back to the replicated backups when the
replica can't be promoted, losing up to 30 minutes.

The AWS live test checks both tier states in one deployment, turning the tier on
as below. Promoting the replica and recovering from it, with the fallback to the
replicated backups, is still to be proven by a live outage drill
([ADR 0368](adr/0368-aws-can-keep-a-read-replica-in-its-other-region.md)): until
then, rehearse it in your own drill before relying on it.

To turn it on, add to `terraform.tfvars` and apply, as for any change:

```hcl
database_replica = {
  zones = ["eu-central-1a", "eu-central-1b"]   # two or more zones in the DR region
  # instance_class = "db.r7g.large"            # the database's by default
  # multi_az       = true                      # one zone by default
  # cidr           = "10.41.0.0/16"            # the replica's own network; nothing is routed to it
}
```

It makes `<name>-dr` in the DR region: encrypted with the DR region's database
key, with the database's parameters, deletion protected, in a network of its own
that nothing reaches. The first copy takes as long as a snapshot of the database
and its transfer. Upgrade the chart with the new `helm_values`, so Backup Health
measures the replica against 5 minutes and the replicated backups against 30.

To turn it off, apply once with `deletion_protection = false` in
`database_replica`, which leaves the database's own protection on, then remove
`database_replica` and apply again. The saved-plan check allows deleting the
replica while it is still one, never once it's been promoted.

## Fence the deployment

Use the affected cluster's context. Pause any automation or operators that
can restart Iki or apply migrations. If using [idle activation](idle-activation.md#upgrades-maintenance-and-recovery),
close its public routes and fence its external scaling controllers first. Fence direct database and bucket
writers outside Iki, and stop self-hosted workers and any of this
deployment's run machines still active on the VM tier. Keep the fence in
place until the restore passes verification. In a regional outage, isolate
the old deployment at the cloud level if its Kubernetes API is unreachable.
Keep it isolated on return until the workloads below are stopped.

Hold the maintenance and backup-health CronJobs suspended before
stopping any running maintenance Jobs. The commands skip a CronJob the
release doesn't have. The fence holds each one under a field manager of
its own, `iki-fence`, and takes the field from whoever set it before, so
the hold always lands. A Helm upgrade neither conflicts with the hold nor
lifts it. A CronJob runs again only once neither the fence nor
recovery mode holds it: [lift the fence](#lift-the-fence) when the
recovery or upgrade is done. Run these commands in Bash from the
affected context.

```console
set -euo pipefail
for cronjob in iki-maintenance iki-backup-health; do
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
  jq -r '.items[] | select(any(.metadata.ownerReferences[]?; .kind == "CronJob" and (.name == "iki-maintenance" or .name == "iki-backup-health"))) | .metadata.name' |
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
for cronjob in iki-maintenance iki-backup-health; do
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
   replica out of OpenTofu's state, keeping both, let the next apply adopt the
   clone, and point the database secrets at it:

   ```console
   tofu state rm module.database.google_sql_database_instance.this \
     'module.database.google_sql_database_instance.dr[0]'
   tofu apply
   deploy/gcp/scripts/rehost-database-secrets.sh "$PROJECT" iki-production "$(tofu output -raw database_address)"
   ```

   With recovery copies, have their administrators set the recovery-copies
   root's `instance` to the clone and apply, so the vault protects it. Reconcile outside effects as in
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

| Check                                | Measured                                                             | Default target                                                  |
| ------------------------------------ | -------------------------------------------------------------------- | --------------------------------------------------------------- |
| Database recovery point              | How old the latest restorable database time is                       | 5 minutes                                                       |
| Database copy in the other region    | How far the cross-region copy is behind                              | 30 minutes on AWS, 5 on Google Cloud or with AWS's read replica |
| Database backups in the other region | With AWS's read replica: how far the replicated backups are behind   | 30 minutes                                                      |
| Failed backups                       | Failures the provider reported in the last 24 hours                  | None                                                            |
| File replication lag                 | The files bucket's replication lag                                   | 15 minutes                                                      |
| Last verified restore drill          | How long ago the last drill was recorded with `record_restore_drill` | 90 days                                                         |

With [recovery copies](adr/0349-recovery-copies-have-independent-administrators.md),
it also checks the locked recovery window, the newest locked database copy and
locked file replication. The same report is `GET /api/v1/backup-health`, Python
`client.backup_health()` and the `get_backup_health` MCP tool. Tokens need read
and admin scopes and access to all projects. A reported database recovery window
alone does not qualify as evidence for an upgrade.

Set other targets with `backupHealth.targets` (`databaseMinutes`,
`replicaMinutes`, `backupCopyMinutes`, `fileReplicationMinutes`,
`restoreDrillDays`). Left unset, `replicaMinutes` is the copy's: 30 for AWS's
replicated automated backups, 5 for a replica, Google Cloud's or AWS's with the
[regional recovery tier](#the-regional-recovery-tier). With AWS's replica, the
replicated backups are a second check against `backupCopyMinutes`, which warns
rather than fails: the replica still holds the recovery point. A replica that is
gone, has been promoted, or that RDS reports as not replicating fails. The page shows each reading beside the target
it's measured against, so a missed target shows.

Production OpenTofu configures a dedicated collector identity and network
route. It reads the provider every two minutes. On AWS it reads RDS, the
automated backups replicated to the DR region, the read replica if there is one,
and CloudWatch's replication metrics in the replica region. On Google Cloud it reads Cloud SQL, the replica's
lag and Cloud Monitoring. The reference GCP deployment enables Turbo Replication
to report file lag. Turbo Replication adds a per-GB charge. Setting
`turbo_replication=false` on GCP leaves numeric lag unavailable. Readings
older than ten minutes aren't trusted. Missing samples or access failures
appear as can't be read, never as passing.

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
condition lasts. That is five minutes for a critical one: no PITR, an
unreadable or late database point, a missing, broken or late cross-region copy,
or a locked copy that fails. It is ten minutes for a warning: failed backups,
unreadable backup history or replica, replicated backups missing, late or
unreadable beside AWS's read replica, file replication lag over its target or
unavailable, or a restore drill missing or overdue. Iki tells them again when
those conditions end. Each notice is audited as `backup_health.alerted` or
`backup_health.cleared`, and organization webhooks receive both, to forward to
an on-call tool. With Helm's monitoring alerts enabled, Prometheus alerts on the
same conditions.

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

The deployment is stood up again in the DR region from the same code, with
another name, `iki-production-r1` in the examples. Bucket and IAM role
names are global, and the lost deployment's still exist. With the
[regional recovery tier](#the-regional-recovery-tier), its database is restored
from the lost deployment's read replica, once promoted: about 5 minutes before
the region was lost. Otherwise, or when the replica can't be promoted, it's
restored from the replicated backups, to the latest time they reach: up to 30
minutes before. Its secrets are copied from their
replicas, so the same keys decrypt the same values. Its files bucket is
the lost deployment's replica. Check which files made it there at the
database's recovery point. The records still name the lost bucket, so the chart is told
the replica is now where its objects are (`files.bucketAliases`).

Keep a record as you go: who decided, when each step started and ended,
and what `check_restore` said. It's your evidence of the recovery.

### 1. Fence the lost deployment

[Fence the lost deployment](#fence-the-deployment) before restoring from
its backups. Keep it fenced through cutover and afterwards.

### 2. State for the new deployment

The lost deployment's state is in the lost region. The new one's goes in
this region, in a workspace of its own:

```console
export AWS_REGION=eu-central-1    # the DR region
cd deploy/aws/bootstrap
tofu init
tofu workspace new r1
tofu apply -var region=$AWS_REGION -var name=iki-production-r1
tofu output -raw backend_hcl > ../production/backend-r1.hcl
```

### 3. The database's copy

With the regional recovery tier, promote the lost deployment's read replica.
Fence first (step 1): promotion is irreversible, and a promoted replica takes no
more of the lost database's changes. Note the time you promote it.

```console
aws rds describe-db-instances --region "$DR_REGION" --db-instance-identifier iki-production-dr \
  --query 'DBInstances[0].[DBInstanceStatus,StatusInfos,KmsKeyId]'
aws rds promote-read-replica --region "$DR_REGION" --db-instance-identifier iki-production-dr \
  --backup-retention-period 35
aws rds wait db-instance-available --region "$DR_REGION" --db-instance-identifier iki-production-dr
aws rds describe-db-instances --region "$DR_REGION" --db-instance-identifier iki-production-dr \
  --query 'DBInstances[0].[ReadReplicaSourceDBInstanceIdentifier,LatestRestorableTime,KmsKeyId]'
```

RDS refuses to promote a replica while it's taking a backup: wait and try
again. Go on when it names no source and its latest restorable time is after
you promoted it, which takes up to about 5 minutes more. Note its `KmsKeyId`
for step 4. Record how far behind Backup Health last measured it before the
region was lost: that is the data the recovery loses.

If the replica is gone, isn't `available`, or can't be promoted within your
RTO, use the replicated backups instead and record why. They lose up to 30
minutes.

### 4. The infrastructure

Use the recovery Region and credentials that work there. Identify the
replicated database backups by the saved RDS resource ID and select the
backup ARN, its restore window, and its exact KMS key. Save the replica
bucket's default KMS key and look up each key required by the file and
receipt versions chosen for that recovery point. These reads go to the
destination Region.

```console
aws rds describe-db-instance-automated-backups --region "$DR_REGION" \
  --dbi-resource-id "$SOURCE_DBI_RESOURCE_ID" \
  --query 'DBInstanceAutomatedBackups[].[DBInstanceAutomatedBackupsArn,RestoreWindow,KmsKeyId]'
aws s3api get-bucket-encryption --region "$DR_REGION" --bucket "$REPLICA_BUCKET"
aws s3api head-object --region "$DR_REGION" --bucket "$REPLICA_BUCKET" \
  --key "$OBJECT_KEY" --version-id "$OBJECT_VERSION" --query '[VersionId,SSEKMSKeyId]'
```

From the promoted replica, `promoted_replica = true` takes the place of
`database_backups_arn`, and `database_key_arn` is the replica's `KmsKeyId`.
The restore is a point-in-time restore of the promoted replica, into this
deployment's own network, to its latest restorable time unless told a moment.

Copy `terraform.tfvars` to `recovery.tfvars` and change the name and
Regions. Recheck each supplied role ARN. Use the selected backup and
bucket keys under `recovery`. Any other active role in the recovery
Region and its new replica Region needs a key in its own Region.

```hcl
name            = "iki-production-r1"
region          = "eu-central-1"       # the old DR Region
dr_region       = "eu-north-1"         # where the new copies go
zones           = ["eu-central-1a", "eu-central-1b", "eu-central-1c"]
certificate_arn = "arn:aws:acm:eu-central-1:…"

recovery = {
  name                 = "iki-production"
  database_backups_arn = "arn:aws:rds:eu-central-1:…:auto-backup:ab-…"
  # promoted_replica   = true  # instead of database_backups_arn: restore from iki-production-dr
  database_key_arn     = "arn:aws:kms:eu-central-1:…:key/…"
  files_key_arn        = "arn:aws:kms:eu-central-1:…:key/…"
  # restore_time = "2026-11-16T09:41:00Z"  # omit to restore to the last available time
  # historical_file_key_arns = ["arn:aws:kms:eu-central-1:…:key/…"]
}
```

Ask the key owner to authorize the recovery operator's access to the
backup and object keys, and the restored deployment's pod and replication
roles' use of the file keys. Keep any historical keys required by selected
versions available with decrypt permission through S3. RDS PITR uses
the selected backup's key. The saved-plan check reads its ARN from the
destination's backup metadata. For a separately administered,
retention-locked snapshot, record the copied snapshot's key in the
recovery account and use the [account-loss procedure](#recovering-after-loss-of-source-credentials).
See the [AWS deployment key permissions](../deploy/aws/production/README.md#existing-aws-kms-keys).

```console
cd deploy/aws/production
tofu init -reconfigure -backend-config=backend-r1.hcl
umask 077
tofu plan -var-file=recovery.tfvars -out=recovery.tfplan
python3 ../modules/key-reference/check_plan.py recovery.tfplan \
  --file-version "$REPLICA_BUCKET" "$OBJECT_KEY" "$OBJECT_VERSION"
tofu apply recovery.tfplan
unlink recovery.tfplan
```

From a promoted replica, the check also refuses to go on while `<name>-dr` is
still a replica, if its key isn't `database_key_arn`, or if it has no
restorable time yet.

Repeat `--file-version` with exact version IDs to verify access to the
selected object and receipt versions and their original keys. Use the
later recovery verification to check all bytes against the restored
database. Keep `recovery` set while this deployment runs so subsequent
plans retain the restored database and adopted bucket.

### 5. Secrets and the database's roles

```console
deploy/aws/scripts/recover-secrets.sh iki-production iki-production-r1 "$(out database_address)"
deploy/aws/scripts/create-database-roles.sh iki-production-r1
out external_secrets | kubectl apply -f -
```

The first copies each secret from its replica into the new deployment's,
pointing the database's at the new host. The second signs in as the master
with an IAM token, since the restored database kept the master's `rds_iam`
grant. It finds the roles already there, with their passwords, and stores
this region's RDS CA. Your identity needs `rds-db:connect` on the new
deployment's `database_master_user_arn` output.

### 6. The cluster's controllers and Iki

Install the controllers and Iki as in steps 3 and 5 of the
[production runbook](../deploy/aws/production/README.md), adding
`--set recoveryMode=true,recoveryVerificationOnly=true` to the Helm install and deferring the commands
that need running web pods. `helm_values` names the replica as the files
bucket, with the lost bucket aliased to it. Keep DNS on its existing target.

### 7. Check it

[Recover earlier file versions](#recover-earlier-file-versions) where needed,
then [verify the restore before resuming writes](#verify-before-resuming-writes).
Record "Data until" and the time the region was lost to measure the data lost.

### 8. Switch over

Check the bucket's CORS and lifecycle rules as in the production runbook,
then point Iki's host name at the new ALB (`kubectl -n iki get ingress iki-web`).
People sign in as before. Self-hosted workers and those on the VM tier
reconnect by the host name. Tell people what time their work was kept to.

### The promoted replica

Once the recovered deployment is verified and serving, the promoted replica
has done its job. Keep it until your recovery record is closed, then delete it
with a final snapshot:

```console
aws rds modify-db-instance --region "$DR_REGION" --db-instance-identifier iki-production-dr \
  --no-deletion-protection --apply-immediately
aws rds delete-db-instance --region "$DR_REGION" --db-instance-identifier iki-production-dr \
  --final-db-snapshot-identifier iki-production-dr-final
```

Its network, keys and log groups are the lost deployment's, and go when you
tear the lost deployment down. To keep the tier in the recovered deployment,
set `database_replica` in `recovery.tfvars`: it makes a replica of the new
database in the new DR region.

### Failing back

The recovered deployment is production now, with its own copies in its own
DR region. To return to the original region, recover again in the other
direction, in a planned window, with step 1 fencing the current one, and step 3 promoting its replica if it
has one. The
lost region's old resources stay until you delete them; they're protected
from deletion until you lift that.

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
  RTO. With the regional recovery tier, recover from the promoted replica,
  and from the replicated backups as well, since either may be the one you
  use.

Record each drill's date, timings, `check_restore`'s report and what you
changed after it, for your validation file.

For a drill with a recovery marker and a verified file manifest, record
the result on its source deployment with
`iki-server record_restore_drill --evidence evidence.json --operator "$OPERATOR"`.
Record it before running a subsequent migration.

## Recovering after loss of source credentials

Use separate administrators and credentials for the AWS recovery account or
Google Cloud recovery project. Keep the recovery infrastructure state, release
image and plugin lock, application decryption-key versions, and the recovery
bucket and vault identifiers available to those administrators. Copy signing
and decryption material through the deployment's approved secrets escrow. On
Google Cloud, that's the recovery project's escrow: run
`deploy/gcp/scripts/escrow-secrets.sh` after `put-secrets.sh` and after every
rotation ([the recovery-copies root](../deploy/gcp/recovery-copies/README.md)).
Retain each source decryption key version while any retained record or backup
depends on it.

| Case                                                                          | Database recovery point                                                          | Target and evidence                                                                                                                                                                                                                                                                 |
| ----------------------------------------------------------------------------- | -------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AWS everyday recovery                                                         | Native RDS PITR                                                                  | Five minutes. Check the latest restorable time in Backup Health.                                                                                                                                                                                                                    |
| AWS regional recovery                                                         | Replicated RDS PITR in the DR region                                             | Thirty minutes. Check how far the copy in the other region is behind in Backup Health.                                                                                                                                                                                              |
| AWS regional recovery with the regional recovery tier                         | The read replica in the DR region, promoted                                      | About five minutes. Check how far the copy in the other region is behind in Backup Health; the replicated backups are the fallback, at thirty.                                                                                                                                      |
| AWS source credentials lost                                                   | Completed snapshot in the independent AWS Backup vault                           | One hour. The hourly schedule has a start window, and completion, copy delays or maintenance can extend actual data loss. Backup Health alerts when the source snapshot is older than one hour.                                                                                     |
| Google Cloud everyday recovery, and project loss with the source's IAM intact | Cloud SQL PITR through the independently administered plan and vault data source | Five minutes. The recovery administrators' conditioned clone role on the serving instance authorizes the cross-project PITR. Backup Health reports the latest restorable time. If transaction logs are unavailable, recover the selected retained backup and report its actual age. |

Google Cloud has no restore from the vault that the recovery administrators can make
alone once the source project's IAM is lost or tampered with: both a point-in-time
restore and a whole-backup restore check a permission on the source instance
([ADR 0375's findings](adr/0375-a-restored-database-is-made-by-its-restorer-and-adopted.md#findings-what-a-restore-from-the-vault-checks-in-the-source-project-2026-12-07)).
The per-cloud recovery paths are being unified into one architecture on both
clouds: a standby copy of the database owned by the recovery project or account,
which its administrators promote alone (roadmap row 62ao). Until it's proven, no
recovery point is promised for that case.

Allow for the file copy lag when choosing a point. The S3 recovery rule uses
replication time control. The GCP copy job starts every five minutes and writes
a watermark after copying the observed source generations. A lag sample or
watermark helps select a candidate restore. The verified hash and receipt
checks establish that the selected point is complete. Versions that had
already disappeared when replication was enabled need independent evidence or
an existing backup. Existing S3 versions must be backfilled using Batch
Replication before claiming coverage.

1. Use the independent credentials and fence source traffic and dispatch.
   Create an isolated replacement database and an empty versioned destination
   files bucket. Keep source aliases and file prefixes in the recovery record.
2. On AWS, list completed recovery points in the locked vault and restore the
   selected RDS snapshot with AWS Backup. Record the copied snapshot's KMS key
   and confirm the recovery identity can use it through RDS in the vault Region.
   Obtain the cutoff from the retained
   RDS snapshot's `SnapshotDatabaseTime`, or its original snapshot creation
   time when the former is unavailable. Record the recovery point ARN, the
   cutoff and the observed lag. On GCP, find the Cloud SQL data source in the
   recovery vault:

   ```console
   gcloud backup-dr data-sources list --project "$RECOVERY_PROJECT" \
     --location "$REGION" --backup-vault "$VAULT"
   ```

   As the recovery administrators, apply the production root for the
   replacement deployment, in the recovery project or a new one, with
   `restored_database = { instance, point_in_time, data_source }` and
   `restored_files` naming the lost deployment's files bucket. Apply its
   network and keys first, make the instance with the `restore_database`
   output, which restores it under the replacement's own database key, then
   apply in full
   ([ADR 0375](adr/0375-a-restored-database-is-made-by-its-restorer-and-adopted.md)).
   Copy the escrowed secrets into it, naming its database host, then let
   `put-secrets.sh` set Cloud SQL's `postgres` password:

   ````console
   deploy/gcp/scripts/recover-secrets.sh "$PROJECT" iki-production iki-production \
     "$(tofu output -raw database_address)" --from "$RECOVERY_PROJECT" "$ESCROW_PREFIX"
   ``` [AWS Backup restore](https://docs.aws.amazon.com/aws-backup/latest/devguide/restoring-rds.html)
   and [Cloud SQL vaulted PITR](https://docs.cloud.google.com/sql/docs/postgres/backup-recovery/pitr#perform_a_pitr_using_the_backup_vault).
   ````

3. With the recovery credentials, materialize the matching durable object
   versions. Run one of these from the released server environment with the
   correct AWS region or Google credentials. Supply the original configured
   file prefix if there was one.

   ```sh
   python -m iki_server.core.recovery_files s3-restore LOCKED_BUCKET EMPTY_BUCKET --cutoff "$RECOVERY_TIME"
   python -m iki_server.core.recovery_files gcs-restore LOCKED_BUCKET EMPTY_BUCKET --cutoff "$RECOVERY_TIME"
   ```

   For each file key the command copies the newest version at or before the
   cutoff. It also carries the later receipt entries to the replacement bucket
   so recovery mode can reconcile effects that took place after the database
   point. The production credentials have no write access to the replacement
   bucket. Set the restored chart's file bucket, alias the former primary
   bucket, and retain the prefix. External in-place registrations continue to
   use their original bucket and version. Verify them with `--external`.

4. Follow the [verified recovery and upgrade procedure](#prepare-a-recovery-point-for-an-upgrade)
   and [recovery-mode instructions](#verify-before-resuming-writes). Match
   all owned and external files to the database with `check_restore --hashes
--external --restored-at "$RECOVERY_TIME" --operator "$OPERATOR"`. Treat a missing or
   mismatched object as a failed recovery point. Finish receipt reconciliation
   and resolve uncertain effects before resuming scheduling and delivery.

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
