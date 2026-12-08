# Google Cloud recovery project

Use a separate project in the same organization with its own administrators,
OpenTofu state and keys. Configure the recovery provider under that identity.
Keep source administrators out of recovery project management.

Set the source project's ID and number, deployment name, file prefix, Cloud SQL
region and common recovery window. Choose the RFC 3339 time at which the vault
retention locks (`vault_lock_time`): Backup and DR takes 1 to 30 days after the
apply that makes the vault. Until then the bucket's retention is already locked
and the vault's backups are already kept for the window, but the vault's minimum
retention can still be lowered, so Backup Health shows the locked recovery window
and the newest locked database copy as unverified, a critical alert, rather than
claiming them. List the recovery administrators in `administrators`, and the
source's administrators, or their automation, in `escrow_writers`.

Apply first with `association_enabled = false`. Pass `source_configuration`
to the production root as `recovery_copies`, and provision the instance with the
recovery project's database key. The production root lets the recovery copy
job's identity read the source file generations. It makes the vault's service
account a Cloud SQL backup operator in the source project, and gives the
`administrators` the `<name>_recovery_attach` role there: attaching the plan and
starting backups, and nothing else
([ADR 0375](../../../docs/adr/0375-a-restored-database-is-made-by-its-restorer-and-adopted.md)
lists its permissions, and how to grant them without the production root).

List the source's release automation in `image_pushers`. It pushes every
released image (server, worker, and plugins' environment images) into the
`images` output's registry by digest, with `crane copy`, which keeps it. It may
add images and tag them once, never move a tag or delete or change an image.
Set `replicator_image` to the server image there. The copy job uses that image without a
database, credentials file or Helm deployment. Apply again with
`association_enabled = true` to attach the backup plan and start capture. The
recovery project reads the source versions and creates independent archive
objects under per-generation keys. The source SQL service agent can use the key
without changing retention or key policy. The writer can create archive objects
and read existing copies. After a rollback, the source serves from a clone: set
`instance` to it and apply, which attaches the clone before the failed instance
is detached.

Escrow the source's secrets here with the `escrow` output, after
`put-secrets.sh` and after every rotation:

```console
deploy/gcp/scripts/escrow-secrets.sh <source-project> <deployment> <escrow.project> <escrow.prefix>
```

The `escrow_writers` can add versions and nothing more: they can't read, disable
or destroy one.

Cloud SQL's plan controls the PITR window. The vault keeps six-hourly snapshot
anchors. Take the separate recovery credentials and evidence into
[the account-loss runbook](../../../docs/disaster-recovery.md#recovering-after-loss-of-source-credentials).

## Retiring

The bucket's objects, the vault's backups and the keys are locked for the
window, whoever asks. Once it has passed, set `deletion_protection = false`,
apply, then destroy. Destroying schedules each key's versions for destruction
after the window.
