# 0375. A restored database is made by its restorer and adopted

- Status: Accepted
- Date: 2026-12-07
- Refines: [0344](0344-deployment-migrations-start-from-a-verified-recovery-point.md) and
  [0349](0349-recovery-copies-have-independent-administrators.md); builds on
  [0373](0373-volumes-are-derived-data-recorded-checked-and-rebuilt.md)

[ADR 0377](0377-recovery-administrators-own-the-database-standby.md) uses the
recovery project's own database and vault for regional recovery. The local
point-in-time clone and adoption procedure still applies to rollback. The
source-side grants below record the earlier source-vault restore design.

## Context

ADR 0349 keeps locked recovery copies under separate administrators: on Google Cloud, a
Backup and DR vault and plan for Cloud SQL, a locked bucket of file versions, and keys,
all in a recovery project. ADR 0344 rolls a failed upgrade back to the point its deploy
record names. Both ended in a runbook step that said "restore into a new instance", and
then nothing the production root could manage:

- **The production root couldn't take a restored instance on.** Its `recovery` input
  covers losing a region: it adopts the promoted replica. A restore from the vault, or a
  rollback's point-in-time clone, has a name and a key of its own, and nothing adopted
  it. Cloud SQL can't rename an instance, so the AWS same-region trick of swapping names
  doesn't exist here.
- **OpenTofu can't make the restore.** The Google provider's
  `point_in_time_restore_context` takes no private network, address range or key, so a
  restore from another project's vault can't land in the deployment's private network
  under its key. `gcloud sql instances point-in-time-restore` and `clone` can.
- **The recovery administrators couldn't attach.** The recovery-copies root granted the
  vault's service account a role in the source project, which its administrators can't
  do there by design, and the runbook left their own permission to attach the plan as
  "scoped Cloud SQL association permissions" with no list.
- **Nothing kept the application's secrets beyond the source.** A database restored after
  losing the source project holds values encrypted with Iki's encryption keys, bundles
  signed with its signing key, and its roles' passwords. The runbook said "the
  deployment's approved secrets escrow", which Iki didn't provide.

## Decision

**A restored database is made by whoever restores it, with a command the production root
writes, and adopted by the next apply.**

- The production root's `restored_database` input names the instance, the point in time,
  and where it comes from: the recovery copies' vault (`data_source`) after losing the
  source, or the deployment's own instance (`source_instance`) after a failed upgrade.
  Its `restore_database` output is the command, `scripts/restore-database.sh`, with the
  deployment's network, address range and database key filled in.
- The order is: apply the network and keys (`-target=module.network -target=module.kms`),
  run the command, then apply. An import block adopts the instance, as it adopts a lost
  region's promoted replica, and the apply puts back what a restore doesn't carry
  (flags, maintenance, backups, deletion protection).
- The command gives the instance its certificate from Certificate Authority Service if
  the restore didn't. A restore from the vault doesn't carry the source's CA mode, and
  only with that CA does Cloud SQL give the instance a name of its own under Private
  Services Access. The adopting apply needs that name for the private zone before it can
  change anything (live run ikic-12072111).
- A rollback serves from the clone. The failed instance and its replica are taken out of
  the state and kept, as ADR 0344 asks. The clone's replica is named for the clone,
  since Cloud SQL holds a deleted instance's name for a week.
  `scripts/rehost-database-secrets.sh` adds versions of the two database URIs naming the
  clone's host. The roles and passwords came with the clone.
- After losing the source, the restored deployment runs in another project, the recovery
  project or a new one, under its own keys: the restore is made under its database key,
  not the source's. Its files are the locked copies, restored by `recovery_files
gcs-restore` into its own bucket. `restored_files` names the source's bucket, and the
  chart reads records that name it from the new one (`files.bucketAliases`).
- `restored_database` and `recovery` can't both be set. A restored instance must be named
  for the deployment and differently from the instance it's cloned from.

**The source grants the recovery administrators one named role, and nothing more.** With
`recovery_copies`, the production root makes the custom role `<name>_recovery_attach`
(dashes become underscores) in the source project, and binds it to the members in
`recovery_copies.administrators`. It holds:

| Permission                                                                                   | Why                                                |
| -------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| `backupdr.backupPlanAssociations.createForCloudSqlInstance`                                  | Attach the vault's plan to the instance            |
| `backupdr.backupPlanAssociations.updateForCloudSqlInstance`                                  | Change the attached plan                           |
| `backupdr.backupPlanAssociations.deleteForCloudSqlInstance`                                  | Move the plan to a rollback's clone (attach first) |
| `backupdr.backupPlanAssociations.triggerBackupForCloudSqlInstance`                           | Start a backup into the vault on demand            |
| `backupdr.backupPlanAssociations.getForCloudSqlInstance`, `fetchForCloudSqlInstance`, `list` | Read the association                               |
| `backupdr.dataSourceReferences.getForCloudSqlInstance`, `fetchForCloudSqlInstance`, `list`   | Read what the vault holds for the instance         |
| `backupdr.locations.get`, `backupdr.operations.get`, `list`                                  | Follow the operations they start                   |
| `cloudsql.instances.get`                                                                     | Read the instance the plan protects                |
| `cloudsql.instances.updateBackupDrConfig`                                                    | Cloud SQL's side of attaching the plan             |

None of it can change the instance, its data, its key or anyone's access. The only
setting of the instance's it reaches is which plan protects it. The plan
tests check that. The root also makes the vault's service account a
`roles/backupdr.cloudSqlOperator` in the source project, the role Backup and DR
documents for backing up Cloud SQL from another project's vault. The recovery-copies
root used to grant this itself, which its administrators can't do in the source project.
Its `source_configuration` output now carries the vault's service account and the
administrators for the source root to grant.

**They may also clone the instance the source serves from, and no other.** A
point-in-time restore from the vault into another project is authorized as a clone of
the source instance, in the source project. Live run ikic-12071144's restore, by
recovery administrators who own the target project, was refused
`cloudsql.instances.clone` on the source instance, while the target side was allowed.
Google's documentation for vaulted PITR lists permissions only on the vault's project
and the target project, so this is known from the audit log alone. The root makes a
second custom role, `<name>_recovery_clone`, holding only `cloudsql.instances.clone`,
and binds it to the same members under an IAM condition naming the serving instance
(`resource.name == "projects/<source-project>/instances/<instance>"`). It's a role of
its own because the attach role's permissions name associations and data sources, not
the instance, so a condition on the instance's name would break attaching. After a
rollback the condition follows the clone with the next apply, as the plan's `instance`
does. Cloning makes a new instance and can't change the source, its data or its key.
The plan tests check the role holds only `clone`, only the administrators hold it, and
the condition names only the serving instance.

**What that means for the recovery point.** Everyday recovery, and losing the source
project's resources while its IAM still stands, keep five minutes: Cloud SQL PITR through
the vault's data source, under the clone role. Once the source's IAM is lost or tampered
with, the recovery administrators have no restore from the vault they can make alone
(the findings below). The per-cloud recovery paths are being unified into one
architecture on both clouds, a standby copy of the database owned by the recovery
project or account, which its administrators promote alone (roadmap row 62ao). Until
it's proven, no recovery point is promised for that case.

**In production**, a customer's source administrators grant this by applying the
production root with the recovery-copies root's `source_configuration` as
`recovery_copies`. A deployment managed some other way grants the same:

```console
gcloud iam roles create <name>_recovery_attach --project <source-project> \
  --title "Attach <name>'s recovery copies" --permissions <the permissions above, comma-separated>
gcloud projects add-iam-policy-binding <source-project> \
  --member <each recovery administrator> --role projects/<source-project>/roles/<name>_recovery_attach
gcloud iam roles create <name>_recovery_clone --project <source-project> \
  --title "Restore <name>'s database from its recovery copies" --permissions cloudsql.instances.clone
gcloud projects add-iam-policy-binding <source-project> \
  --member <each recovery administrator> --role projects/<source-project>/roles/<name>_recovery_clone \
  --condition 'title=Only <instance>,expression=resource.name == "projects/<source-project>/instances/<instance>"'
gcloud projects add-iam-policy-binding <source-project> \
  --member serviceAccount:<the vault's service account> --role roles/backupdr.cloudSqlOperator
```

The role is named for the deployment. IAM keeps a deleted custom role for 7 days and
refuses its ID for 37, so two deployments in one project, or a deployment made again
under the same name within that time, can't share one. Retiring the copies removes the
binding and the role with the deployment's next apply without `recovery_copies`.

**The source's secrets are escrowed in the recovery project.** The recovery-copies root
makes a Secret Manager secret for each of Iki's secrets a restored database needs (the
secret key, encryption keys, signing key, the two database URIs, plugins' run secrets,
the mail server and a backend worker token) under a key of its own. The members in
`escrow_writers`, the source's administrators or their automation, may add versions and
nothing else. They can't read, disable or destroy one, so losing their credentials loses
nothing escrowed. `scripts/escrow-secrets.sh` adds the current versions after
`put-secrets.sh` and after any rotation. After losing the source,
`scripts/recover-secrets.sh ... --from <escrow-project> <prefix>` copies the latest
versions into the restored deployment's own secrets, naming its database host. Cloud
SQL's `postgres` password isn't escrowed: `put-secrets.sh` sets a new one there.

**The source's released images are kept in the recovery project, add-only.** The
source's server image pins plugins' environment images by digest in the source's
registries, which go with the source. The recovery-copies root makes a registry,
`<deployment>-recovery-images`, under a key of its own, with tags that can't be moved.
The source's release automation (`image_pushers`) pushes each released image there by
digest (`crane copy` keeps it) under the custom role `<deployment>_release_push`:

| Permission                                                                              | Why                                      |
| --------------------------------------------------------------------------------------- | ---------------------------------------- |
| `artifactregistry.repositories.uploadArtifacts`                                         | Push an image's layers and manifest      |
| `artifactregistry.tags.create`                                                          | Tag it, once: tags can't be moved        |
| `artifactregistry.repositories.downloadArtifacts`, `repositories.get`                   | See what's there already, as a push does |
| `artifactregistry.dockerimages.get`, `list`, `tags.get`, `list`, `versions.get`, `list` | Read what was pushed                     |

`roles/artifactregistry.writer` isn't used: it can move a tag (`tags.update`), delete
attachments and change files and packages. So the source's identities can add an image
and never remove or rewrite one. A restored deployment's `restored_images` names the
registry: its nodes and VM tier may read it, Binary Authorization allows it, and the chart's
`images.registryAliases` has runs pull each image pinned in a source registry from it,
by the same digest.

**The copy job is made once its image is mirrored.** The recovery-copies root's
`replicator_image` may be left unset until attaching. Attaching needs it, so the file
copies start when the database's do. The plan's `instance` follows the instance the
source serves from: after a rollback, attach the clone before detaching the failed
instance.

## Consequences

- Recovering after losing the source is a sequence of applies and two scripts, each
  checked by the plan tests against a mocked provider. No step is a hand-written
  `gcloud` command with network and key paths copied from elsewhere.
- The restore needs `gcloud` and the restorer's own permission to restore: Cloud SQL
  Admin in the target project, Backup and DR Restore User on the vault's project, and,
  for a point in time, the conditioned clone role in the source project. OpenTofu never
  holds the right to restore from the vault.
- With the source's IAM lost or tampered with, the recovery administrators can't
  restore from Google Cloud's vault at all (the findings below). The per-cloud recovery
  paths are being unified into one standby architecture owned by the recovery project or
  account (roadmap row 62ao).
- A rollback leaves the failed instance and its replica running, outside OpenTofu, until
  someone lifts their deletion protection and deletes them. They hold the failed
  upgrade's work.
- The escrow is only as current as its last `escrow-secrets.sh` run. Backup Health
  doesn't check it yet. The live recovery test (`make check-gcp-recovery-live`) restores
  from it and fails if anything a restored database needs is missing.
- The recovery project's leftovers after a test are what the copies' retention locks:
  the bucket's objects, the vault's backups and the keys. A follow-up after the window
  removes the rest.
- Backup and DR takes a vault's lock time 1 to 30 days ahead, so the test can't prove
  the lock itself: it proves what holds before it, and that Backup Health flags the
  window as unverified. Its teardown keeps the vault and its backups and notes a day-2
  follow-up: `make check-gcp-recovery-locks`, once the lock is in effect, has the
  source's identity and the recovery administrators each try to delete or shorten the
  vault, its backups and the bucket's retention. Every attempt must be refused.

## Amendment: how runs pull from the recovery images (2026-12-07)

`images.registryAliases` maps each source repository, a whole repository URL, to the
`<deployment>-recovery-images` registry (`IKI_IMAGE_REGISTRY_ALIASES`). Where a run's,
a setup build's or a warm worker's environment image becomes what a machine is given
(a run pod's container, a VM's host configuration and the registry Docker signs in to,
a Slurm job's payload), a reference pinned by its digest in an aliased repository, or
in a repository under it, is given in the mirror, with the same digest. The longest
alias wins. A reference without a digest is never moved: a tag in a mirror is whatever
was last pushed there, and Iki's worker refuses one anyway. Nothing else changes: the run, its
launch and which runs a worker may lease keep the plugin's reference, so the restored
database's records and grouping stay as they were. The launch's `worker.launched`
audit event adds `pulled`, the reference the machine was given, and what an
administrator is told to check names both. The runtime refuses any other bytes under
the digest, and signatures are checked by digest, so an aliased pull runs exactly what
the build approved.

## Findings: what a restore from the vault checks in the source project (2026-12-07)

Google's documentation for restoring Cloud SQL from a backup vault lists Backup and DR
Restore User on the vault's project and Cloud SQL Admin on the target project. Live runs
found that both kinds of restore also check a permission on the source instance, in the
source project, as the audit logs show:

| Restore                                             | Run           | Source instance | Checked on the source      | Granted                                |
| --------------------------------------------------- | ------------- | --------------- | -------------------------- | -------------------------------------- |
| Point-in-time, from the vault's data source         | ikic-12071144 | serving         | `cloudsql.instances.clone` | No, before the clone role existed      |
| Point-in-time, from the vault's data source         | ikic-12071550 | deleted         | `cloudsql.instances.clone` | No: the source root's grants were gone |
| Whole backup, `restoreBackup` with `backupdrBackup` | ikic-12071550 | deleted         | `cloudsql.backupRuns.get`  | No: the source root's grants were gone |

In each case the target-side permission (`cloudsql.instances.clone` or
`cloudsql.instances.restoreBackup` on the new instance in the recovery project) was
granted. The probes ran as the recovery administrators alone, after the run's teardown,
and made no instance. So while the source's IAM stands, the conditioned clone role keeps
point-in-time recovery; once it's lost or tampered with, neither restore can be made.
