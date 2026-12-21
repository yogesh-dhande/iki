# Locked Google Cloud file and release copies

Use a recovery project with its own administrators, state and keys. Set the
source project's ID, deployment name, file prefix, recovery region and
retention window.

Apply once with `replication_enabled = false`. Pass `source_configuration`
to the production root as `recovery_copies`, which grants the recovery
replicator read access to the source's files. Put the pinned server image in
the recovery registry and set `replicator_image`. Apply again with
`replication_enabled = true` to copy object generations to the locked bucket.
Verify its recovery watermark ahead of a drill.

List the source's release automation in `image_pushers`. Copy each released
server, worker and plugin image with `crane copy` and preserve its digest.
Place the recovery images in the `images` output's registry. Image pushers can
add images and tag them once. Recovery readers use the recorded digest.

Escrow the source secrets after initial provisioning and each rotation:

```console
deploy/gcp/scripts/escrow-secrets.sh <source-project> <deployment> <escrow.project> <escrow.prefix>
```

The `escrow_writers` can add versions. Recovery administrators read the
versions needed to serve from the selected verified cutoff.

The [standby root](../recovery-standby) manages the independent database and
its vault. Follow the [standby runbook](../../../docs/recovery-standby.md) to
select and restore a database cutoff and the corresponding files.
