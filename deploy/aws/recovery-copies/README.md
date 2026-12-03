# AWS recovery account

Apply this root from the recovery account with a state bucket and encryption
key controlled there. Its provider verifies the recovery account ID. Keep the
AWS Organization's backup cross-account feature enabled. Back up the root's
state and identify the administrators who can recover it independently.

Use the workload deployment name and account ID from production, its DR
region, the separately administered account ID and the same window in days
as the workload's RDS point-in-time retention. Initialize with the recovery
administrator's S3 backend configuration. Supply `source_configuration` to
production as `recovery_copies`. The root names the source roles by deployment
name, so it can be applied before the roles exist.

The S3 bucket applies compliance retention to received versions. The Backup
vault has a three-day compliance cooling-off period. Keep both keys available
for every object and snapshot they protect. AWS KMS rotation retains historical
key material. Keep evidence of copy completion and wait for the compliance
vault lock to become permanent before qualifying the deployment. Recovery roles
must be available through the independent account even if all source roles
are lost. See the [account-loss runbook](../../../docs/disaster-recovery.md#recovering-after-loss-of-source-credentials).
