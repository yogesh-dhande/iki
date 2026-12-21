# 0371. The AWS database's master user signs in with IAM tokens alone

- Status: Accepted
- Date: 2026-12-05
- Refines: [0097](0097-reference-aws-infrastructure-in-opentofu.md), [0025](0025-append-only-audit-log-and-database-roles.md) and [0356](0356-aws-deployments-can-use-independently-managed-keys.md); made necessary by [0368](0368-aws-can-keep-a-read-replica-in-its-other-region.md)

The IAM-only administrator still applies to RDS bootstrap and restore. [ADR 0377](0377-recovery-administrators-own-the-database-standby.md) replaces the physical read-replica procedure.

## Context

RDS needs a master user to make a database. Iki uses it once: to create its two
roles, `iki` and `iki_app` (ADR 0025). Iki itself signs in as those roles, with
passwords put in Secrets Manager.

ADR 0097 had RDS manage the master's password in Secrets Manager
(`manage_master_user_password`), where RDS rotates it. That kept the password out
of OpenTofu's state, but it was still a standing credential: kept, rotated,
readable by whoever could read the secret, and needing a key of its own
(`database_master_secret`, ADR 0356).

The regional recovery tier (ADR 0368) makes a cross-Region read replica of the
database. RDS refuses to do that for a source whose master password it manages:
"Creating a read replica when the source DB or DB cluster manages credentials
with Secrets Manager" isn't supported, for every engine but SQL Server and Db2
([Limitations for Secrets Manager integration with Amazon RDS](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/rds-secrets-manager.html#rds-secrets-manager-limitations)).
A live run found it: turning the tier on failed with "Creating read replicas for
source instance with engine postgres where ManageMasterUserPassword is enabled
is not supported". No plan or mocked test could have shown it.

RDS for PostgreSQL also signs users in with IAM tokens. A user granted
`rds_iam` must sign in with one, "including the RDS master user": IAM
authentication takes precedence over its password
([Limitations for IAM database authentication](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/UsingWithRDS.IAMDBAuth.html#UsingWithRDS.IAMDBAuth.Limitations)).
A token is signed by the caller's IAM credentials and lasts 15 minutes.

## Decision

**No password of the master is kept anywhere.** The database module sets none
that anyone knows. RDS makes the database with a random password from an
ephemeral value, written once through the provider's write-only `password_wo`
and never stored in state or a plan. RDS manages none in Secrets Manager. A
restored database keeps its source's master and sets no password. A later apply
never sets one either: OpenTofu ignores changes to the password's version.

**The master signs in with IAM tokens alone.** IAM authentication is on for the
database and its read replica. The first time it runs,
`deploy/aws/scripts/create-database-roles.sh` makes this so:

1. It sets a one-time password with `modify-db-instance`. The password is held
   only in the script's memory and passed from a file only the operator can
   read, deleted at once, never on a command line. CloudTrail records the
   change.
2. It signs in with that password once, and grants the master `rds_iam`.
3. It signs in with the same password again and requires the refusal RDS gives
   a member of `rds_iam`. If the password still signs in, the script stops.
4. Everything else, including creating the roles, runs with an IAM token. The
   operator's identity needs `rds-db:connect` on the master
   (`database_master_user_arn`).

If a token is refused because the master is already a member of `rds_iam`, the
script stops and names the permission. It never answers a refused token with a
password. Run again, the script needs no password at all.

**A replica and a restore inherit the grant.** Role membership is in the
database's catalogs, so a physical replica replays it and a restore copies it.
The replica admits no connection until it's promoted (ADR 0368), so the live
suite proves the grant reached it from the source: the master is a member of
`rds_iam`, and the replica has replayed past that point (`pg_stat_replication`).

**Break-glass is a recorded password reset.** An operator with AWS rights
regains the master by first allowing their identity `rds-db:connect`. If the
master has lost `rds_iam`, setting a new master password restores its
privileges. The script then grants `rds_iam` again and shows the password
spent. Each step is an IAM or RDS API call that CloudTrail records. The
procedure is in
[disaster recovery](../disaster-recovery.md#signing-in-as-the-databases-master-user).

**`database_master_secret` is no longer an input.** There's no secret to
encrypt. Before M1 there's nothing to migrate, so the input, its key and the
`database_master_secret_arn` output are removed, not kept beside the new path.

## Consequences

- Positive: no standing credential for the most privileged database user. Access
  is IAM policy, granted and revoked centrally, and recorded when it changes.
- Positive: the regional recovery tier works. A promoted replica and a database
  restored from it, or from backups, sign the master in the same way, with
  nothing to copy, rotate or recover.
- Positive: one key fewer for key administrators to prepare.
- Negative: the operator who creates the roles needs `rds-db:connect` on the
  master and must run from where the database is reachable (inside the cluster,
  as before).
- Negative: CloudTrail doesn't record IAM sign-ins to the database; the
  database's own connection log does. CloudTrail records the policy changes
  that allow them.
- Negative: IAM authentication uses some of the database's memory; RDS asks for
  300 to 1000 MiB spare. Iki already had it on.

## Alternatives considered

- **Iki manages the master password in a secret of its own,** replicated to the
  DR region. It works with replicas, but keeps a standing credential. Without a
  rotation Lambda it never rotates, which is weaker than ADR 0097's.
- **RDS manages it until the tier is turned on.** Two credential models, and
  turning the tier on would change how the master signs in.
- **A password OpenTofu generates and stores.** It would land in state, which
  ADR 0097 rules out.
