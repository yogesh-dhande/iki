# Preflight an Iki upgrade

Run deployment preflight while the source is still serving traffic. Keep
the resulting JSON with the change record for this hop. For the version rules
and format, see [ADR 0350](adr/0350-deployment-preflight-checks-one-upgrade-hop.md).

## Identify the two builds

1. Wait for the source rollout to converge. From the running web workload,
   record the digest-pinned image reference and check that every web replica
   uses it. Verify the image's provenance. Read the exact server package
   version and the `org.opencontainers.image.revision` label from the image
   configuration. Keep both the image digest and the full Git revision for
   development builds.
2. Read the source's loaded lockfile hash. For a deployment image made by
   `iki deploy build`, read `lockfile_sha256` from
   `/opt/iki/plugins/iki_installed_plugins/lock.json` in the source web
   container. Iki compares the observed digests with the successful migration
   record and the saved plugin baseline on the primary.
3. Verify the candidate's digest and build the proposed plugins from the
   intended `plugins.lock.yaml`. Use the final image containing the built
   plugins as the candidate. Read its lockfile digest the same way. For a
   released hop, use the [signed release manifest](supply-chain.md) to
   verify the base server image and migration anchor.

A deployment without a digest-pinned successful migration record or saved
plugin baseline returns `incomplete`. After an interrupted rollout, confirm
which build actually serves traffic and resolve the interrupted deployment
before scheduling another upgrade.

## Check a plugin's pending purge before changing its state

Check **Admin → Plugins** before changing a detached plugin to `active`
in `plugins.lock.yaml`. Reattaching a plugin cancels its scheduled purge.
The deploy records both changes in the audit log. To purge it later,
deploy it as `detached` again and have an Org Admin review a fresh report
and confirm a new request. The full wait starts again.

Once maintenance writes the first tombstone, Iki refuses both cancellation
and a deploy that would reattach the plugin. Keep it detached while
maintenance finishes. A legal hold pauses the remaining batches. When
the Plugins page shows the records have been purged, deploy with
`state: purged` to drop the tables. See
[ADR 0092](adr/0092-purging-a-detached-plugin-under-legal-holds.md).

## Deploy with only the built-in plugins

Use the published image by its verified digest. The immutable stock lock
ConfigMap represents a deployment lock with an empty plugin list. Iki still
loads the plugins that come with the image. Prepare one ConfigMap for each
build and keep it for as long as that build can serve, run a migration, or
verify a recovery point.

```console
# IMAGE is the exact verified registry reference ending in @sha256:...
# REVISION is the 40-character org.opencontainers.image.revision from that image.
python3 deploy/stock-plugins/manifest.py "$LOCK_CONFIGMAP" "$IMAGE" "$REVISION" |
  kubectl -n iki create -f -
```

For a fresh Helm install, set `image.repository`, `image.digest` and
`plugins.stockLockConfigMap`. On the first successful install the migrator
records this image and empty lock in the deployment audit and plugin baseline.
The chart gives the migrator and serving workloads the same read-only lock.
The package checks the image digest and revision, verifies the lock bytes,
and refuses to start over an installed plugin package.

For preflight, mount the candidate ConfigMap read-only at
`/etc/iki/stock-plugins/iki_installed_plugins`, set
`PYTHONPATH=/etc/iki/stock-plugins` and set `IKI_DEPLOYMENT_IMAGE` as
described below. Use the candidate's ConfigMap on apply as well. Read
`lockfile_sha256` from
`/etc/iki/stock-plugins/iki_installed_plugins/lock.json` in each running
container when identifying the source and candidate.

### Reconcile an existing stock database

Use this procedure if the verified image currently serving traffic has a
successful digest-pinned deployment record but was installed without a
deployment lock. The recorded version, revision and applied migrations must
match the serving build, and its saved built-in plugin baseline must be
intact. A database with uncertain history, a later unresolved migration
attempt, or a record of additional plugins requires investigation before
approval. Keep the existing audit records and plugin baseline as evidence.

1. Schedule a change window and confirm the exact image and original
   configuration on every serving replica. Under that configuration prepare
   and verify a fresh [recovery point](disaster-recovery.md). Create the
   immutable recovery evidence Secret for the verified point.
2. Create the stock lock ConfigMap for this **same serving image**. Run a
   one-off Job with the release's migrator identity, primary database
   connection and immutable recovery evidence. The following renders the
   existing migration Job with those settings and replaces its command with
   the stock reconciliation command.

   ```console
   helm template iki ./deploy/helm/iki -n iki -f production-values.yaml \
     --set-string "plugins.stockLockConfigMap=$LOCK_CONFIGMAP" \
     --set-string "migrate.recovery.evidenceSecret=$POINT_SECRET" \
     --show-only templates/migrate-job.yaml |
     kubectl -n iki create --dry-run=client -f - -o json |
     jq '.metadata.name = "iki-reconcile-stock-lock" | del(.metadata.annotations)
       | (.spec.template.spec.containers[] | select(.name == "migrate") | .args) =
         ["shell", "-c", "from iki_installed_plugins.reconcile import reconcile; reconcile("/etc/iki-recovery/evidence.json")"]' |
     kubectl -n iki create -f -
   kubectl -n iki wait --for=condition=complete job/iki-reconcile-stock-lock --timeout=5m
   kubectl -n iki logs job/iki-reconcile-stock-lock -c migrate
   ```

3. After the Job succeeds, roll out **only** the stock lock setting with the
   same image and database. Use `helm upgrade --no-hooks` for this rollout
   because the one-off Job already recorded the change and consumed its
   recovery evidence. Keep the regular hooks enabled for later upgrades.
   Verify the loaded lock in each serving replica before requesting preflight.
   Keep the successful reconciliation Job output and its recovery evidence
   with the deployment record.

## Check the next hop

Prepare `request.json` with these fields. Substitute the verified values
and infrastructure measurement for your deployment.

```json
{
  "source": {
    "version": "0.1.0.dev0",
    "image_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "build_revision": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "plugin_lockfile_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
  },
  "candidate_image_digest": "sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
  "candidate_plugin_lockfile_sha256": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
  "capacity": {
    "available_bytes": 53687091200,
    "extra_required_bytes": 2147483648,
    "evidence": "2026-12-03 change 182, primary volume metrics and staging rehearsal"
  }
}
```

Start the exact candidate image as a one-off process. Set
`IKI_DEPLOYMENT_IMAGE` to the candidate reference pinned by digest and
`IKI_DATABASE_URL` to a dedicated read-only connection to the **source
primary**. That role needs `CONNECT`, schema `USAGE` and `SELECT` on
Iki's source tables, including plugin tables and the audit log. Use the
source encryption keys to sign the report and set `IKI_DB_POOL=false`.
Use the same runtime settings used to load the proposed plugins.

```console
iki-server deployment_preflight --request request.json > report.json
```

For remote automation, run the candidate's `iki-server serve` privately
with the same read-only database configuration. Expose only
`POST /api/v1/deployment/preflight` through the operator endpoint. Send the
same request JSON using a bearer token issued by the source. The token
needs `read` and `admin` scopes and access to all projects. Its operator
needs the Org Admin role and read access to every project, including archived
ones. Pass the source-issued token through `IKI_TOKEN` when using the CLI.

```console
iki deploy preflight request.json --url "$CANDIDATE_OPERATOR_URL" > report.json
```

The versioned report includes the source database's `postgres_major`, the applied-migration fingerprint, both image
and lockfile digests, the path status, plugin findings, migration steps in
execution order and the capacity used. REST returns HTTP 200 for a completed
assessment, including a refusal. The CLI and management command use these exit codes.

| Exit | Verdict                         | Operator action                                          |
| ---- | ------------------------------- | -------------------------------------------------------- |
| 0    | `approved`                      | Save the JSON and prepare the independent recovery point |
| 1    | `intermediates_required`        | Install the first named release and preflight that hop   |
| 1    | `refused`                       | Resolve the reported findings before scheduling the hop  |
| 2    | `incomplete` or a command error | Supply the missing measurements or retry the check       |

### Which releases one hop reaches

A hop stays within a minor release or moves to the next one. A release of
an LTS line also moves straight to a release of the next LTS line,
skipping the minor releases between them
([ADR 0394](adr/0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)).
A development build first reaches its own release. For a longer jump,
`version_path.intermediates` lists the releases to install in turn, and
the first one is the next hop. Each names the first release of a minor
release, such as `2.0.0`. Install the newest point release of that minor
release instead, so it has every fix your source release has. If the
target lacks a migration the source has applied, the preflight refuses
the hop.

The request can't say which releases are LTS. The candidate build lists
the minor releases that start an LTS line in `version_path.lts_lines` and
decides the path from them. Its [signed release manifest](supply-chain.md)
lists the same releases in `lts_lines`, and the release workflow checks
that the server image agrees. To check a report against the manifest you
verified:

```console
jq -e --slurpfile manifest iki-release-manifest.json \
  '.version_path.lts_lines == $manifest[0].lts_lines' report.json
```

The installer's upgrade makes the same check and refuses a package whose
build and manifest differ.

Each plugin's report also lists, under `waiting`, the work asked for at a
commit this hop changes. That covers workflow steps still to start or
awaiting approval, and runs awaiting approval. Each runs only the code it was
asked for, so after the hop it fails with `action_changed`, and its owner
re-runs the workflow or launches the run again. The list is a warning and
never changes the verdict. Let those who own the work know, or schedule the
hop once it's done.

### Word indexes

The `physical_plan` lists word-index builds and their lock and statement
budgets. On an existing text column, Iki builds an index concurrently
while the old pods can read and write. Once PostgreSQL says the new index
is valid, the deployment activates it in the same transaction as the
plugin guards. The prior index remains available for the old recipe.

See `warnings` for the statement timeout notice. A large build can exceed
the 60-second statement limit or a lower database limit. In that case
the upgrade stops before replacing an existing index. Read the migration
job log for the timeout and affected field. A retry can reuse a valid
side index or replace one left invalid by an interrupted build.
[ADR 0384](adr/0384-the-release-owns-word-indexes.md) describes the
transaction and lock modes.

### Capacity

Iki measures the source database with `pg_database_size` and uses twice
that size as an allowance for database work. Supply the minimum usable additional
capacity across the storage for database files, temporary work and WAL.
Take the measurement on the primary, after other reservations and quotas.
When the plan lists migration-specific work, include any additional bytes
estimated from a rehearsal on production-scale data. Supply zero extra only
when the rehearsal supports that estimate. Include the measurement time and
a reference to the provider data or rehearsal. Verify the measurements
again before the scheduled hop. A missing measurement returns `incomplete`.

An unsupported PostgreSQL major returns `refused`. Run a fresh assessment
after an engine upgrade. See [PostgreSQL versions](postgresql-versions.md)
for the supported majors and the upgrade procedure.

## Apply the exact hop

Before applying, confirm the source rollout still matches the report and the
measured headroom is still available. The report records the database size and
the resulting space requirement at the time of preflight. Apply measures the
size again and requires the supplied headroom to cover the new requirement.
Prepare a fresh, verified recovery point using the
[disaster recovery procedure](disaster-recovery.md). Turn on
[read-only mode](read-only-mode.md) as part of your scheduled change.
If you deploy directly with Helm and have millions of records, always do
this first: an upgrade can hold up saving while PostgreSQL builds an index.

Create an immutable Secret for the approved JSON and a separate Secret for
the verified recovery evidence. Supply the candidate image digest through
`image.digest`.

```console
kubectl -n iki create secret generic "$PREFLIGHT_SECRET" --from-file=report.json \
  --dry-run=client -o json | jq '.immutable = true' | kubectl -n iki create -f -
helm upgrade iki ./deploy/helm/iki -n iki -f production-values.yaml \
  --set-string "migrate.preflightSecret=$PREFLIGHT_SECRET" \
  --set-string "migrate.recovery.evidenceSecret=$POINT_SECRET"
```

The matching management flag is `migrate_deployment --deployment-preflight
report.json`. The migrator verifies the report under its deployment lock and
checks the live source and candidate again. It records the attempt with the
recovery evidence only after those checks pass. Remove the temporary Secret
references after the Job finishes. For a later hop, repeat the assessment
against the deployment then serving traffic.
