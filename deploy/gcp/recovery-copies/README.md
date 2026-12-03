# Google Cloud recovery project

Use a separate project in the same organization with its own administrators,
OpenTofu state and keys. Configure the recovery provider under that identity.
Give the operator attaching the backup plan the scoped Cloud SQL association
permissions in the workload project. Keep source administrators out of
recovery project management.

Set the source project's ID and number, deployment name, file prefix, Cloud SQL
region and common recovery window. Choose the RFC 3339 time at which the vault
retention locks. Mirror the released Iki server image by digest into a recovery
Artifact Registry repository. The copy job uses that image without a database,
credentials file or Helm deployment.

Apply first with `association_enabled = false`. Pass `source_configuration`
to production and provision the instance with the recovery project's database
key. The production root allows the recovery copy job's identity to read the
source file generations. Apply again with `association_enabled = true` to
attach the backup plan and start capture. The recovery project reads the source
versions and creates independent archive objects under per-generation keys.
The source SQL service agent can use the key without changing retention or
key policy. The writer can create archive objects and read existing copies.

Cloud SQL's plan controls the PITR window. The vault keeps six-hourly snapshot
anchors. Take the separate recovery credentials and evidence into
[the account-loss runbook](../../../docs/disaster-recovery.md#recovering-after-loss-of-source-credentials).
