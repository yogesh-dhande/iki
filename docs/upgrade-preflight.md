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
plugin baseline returns `incomplete`. Reconcile that source with the Iki
build currently serving it before scheduling an upgrade. After an
interrupted rollout, confirm which build actually serves traffic.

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

The versioned report includes the applied-migration fingerprint, both image
and lockfile digests, the path status, plugin findings, migration steps in
execution order and the capacity used. REST returns HTTP 200 for a completed
assessment, including a refusal. The CLI and management command use these exit codes.

| Exit | Verdict                         | Operator action                                          |
| ---- | ------------------------------- | -------------------------------------------------------- |
| 0    | `approved`                      | Save the JSON and prepare the independent recovery point |
| 1    | `intermediates_required`        | Select the first named release and preflight that hop    |
| 1    | `refused`                       | Resolve the reported findings before scheduling the hop  |
| 2    | `incomplete` or a command error | Supply the missing measurements or retry the check       |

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

## Apply the exact hop

Before applying, confirm the source rollout and capacity still match the
report. Prepare a fresh, verified recovery point using the
[disaster recovery procedure](disaster-recovery.md). Turn on
[read-only mode](read-only-mode.md) as part of your scheduled change.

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
