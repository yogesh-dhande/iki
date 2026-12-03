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

The recovery account can supply an existing key for either role through
`kms_key_arns = { files = "<S3 key ARN>", vault = "<Backup vault key ARN>" }`.
Both keys must belong to the recovery account and be in its configured
Region. Omit a role to use the root's protected key. The source's
`recovery_copies` input continues to use the ARNs in
`source_configuration`. The key owners prepare the permissions before
the plan, including the S3 replication role and regional encryption
context shown in this root's file-key policy and the recovery roles that
use the vault and files. Leave the keys available throughout the lock window.

Use a saved plan under the recovery administrator's identity:

```console
umask 077
tofu plan -out=reviewed.tfplan
python3 ../modules/key-reference/check_plan.py reviewed.tfplan
tofu apply reviewed.tfplan
unlink reviewed.tfplan
```
