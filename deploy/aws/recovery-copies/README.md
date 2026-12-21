# Locked AWS file copies

Apply this root from the recovery account with state and encryption keys
controlled there. Supply the source deployment name and account, the recovery
account and Region, and the file retention window. Pass `source_configuration`
to the source production root as `recovery_copies`.

The source replication role can write versions into the recovery bucket. The
source's Backup Health role can read the bucket's lock settings through the
observer role. S3 compliance retention protects the versions in the recovery
bucket. Keep its key available throughout the retention window and verify
that versions already in the source bucket were copied.

Use `kms_key_arns.files` for an independently managed key in the recovery
account and Region. Review its policy against the file-key policy in this
root before applying a saved plan.

The recovery-owned database and its locked history are managed in
[`deploy/aws/recovery-standby`](../recovery-standby). Follow the
[standby runbook](../../../docs/recovery-standby.md) to check both forms of
protection and to recover when source credentials are gone.
