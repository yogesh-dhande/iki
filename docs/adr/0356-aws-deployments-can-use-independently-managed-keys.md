# 0356. AWS deployments can use independently managed keys

- Status: Accepted
- Date: 2026-12-03

## Context

An AWS deployment can use keys administered by another team or account.
The administrators may need to keep those keys and their aliases across
changes to Iki. Each service and Region has its own permissions and
recovery dependencies. AWS restores encrypted RDS automated backups
using the key that encrypted the selected backup. S3 likewise needs the
key that encrypted each version, even when the bucket's default key has
changed.

## Decision

Allow exact KMS key ARNs per role and Region. With no ARN for a role,
continue to use the existing module-created key. Moved declarations
carry singleton key and alias addresses into indexed state entries
without changing the AWS resources. With a supplied ARN, OpenTofu reads
key metadata and leaves key, policy, and alias lifecycle with the owner.
For independent recovery copies, the recovery account can supply both
its vault key and its S3 key through the same pattern. There's no role
for the database's master password: no password of the master is kept
([ADR 0371](0371-the-aws-database-master-signs-in-with-iam-tokens-alone.md)).

Use a saved OpenTofu plan for changes. Check the deployment identity's
access to describe each supplied key before applying the plan. Inspect
the plan for key or alias management against supplied keys, and refuse
implicit rekeying or replacement of existing databases and buckets.
Installation and teardown keep the external keys and aliases intact.

Teardown checks its plans too. Its first plan only turns off the
databases' deletion protection, and the check refuses anything else,
with one exception: an in-place update to the parameter group a
database uses, named exactly by the group the database has in state.
Targeting a database brings its parameter group into the plan, and RDS
can read a group back differently from how it was set, so without the
exception a deployment could refuse to be torn down. The databases are
destroyed straight after, and a parameter group holds no data. Making,
replacing, deleting or renaming a group, any other group, and any other
resource are still refused, and only this check makes the exception.
Teardown's destroy plan may only delete.

For regional recovery, record the exact RDS backup ARN and its KMS key,
the replica bucket's default SSE-KMS key, and the keys for the exact file
versions being restored. Resolve these in the destination Region. Keep
old keys available and give recovery readers scoped decrypt permissions.
An account-loss recovery uses the independently administered snapshot and
file keys described in [ADR 0349](0349-recovery-copies-have-independent-administrators.md).

## Consequences

Key administrators prepare policy and any service grants before
deployment and retain responsibility for key rotation, disabling,
deletion, and recovery. The readiness check validates key metadata and
the operator's access. Service-use and restore permissions can be
verified end to end in an opt-in AWS drill. For the roles and recovery
steps, see the [AWS deployment guide](../../deploy/aws/production/README.md)
and [disaster recovery](../disaster-recovery.md).
