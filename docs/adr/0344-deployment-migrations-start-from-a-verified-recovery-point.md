# 0344. Deployment migrations start from a verified recovery point

- Status: Accepted
- Date: 2026-12-02
- Refines: [0034](0034-deployment-lockfile-and-plugin-builds.md),
  [0099](0099-restores-are-checked-and-tested-automatically.md) and
  [0134](0134-a-deploys-migrations-and-their-guards-are-one-transaction.md)

## Context

Core migrations can commit before a plugin migration fails. Rolling the
image back may leave it unable to read the resulting schema. Database
backup schedules say nothing about whether a particular restore contains
the corresponding bytes in object storage.

## Decision

The operator writes a marker on the source database using the current
image and restores to a time after the marker. A read-only check on an
isolated copy uses that same image, lockfile and key versions. It checks
the schema and encrypted values, hashes each referenced file at its
exact version and signs the resulting evidence with a domain-separated
HMAC using the source encryption key. The operator keeps the file
manifest, evidence and tested recovery artifact under their backup
retention policy. The Helm migration Job receives the evidence through a
pre-created Secret.

The migrator serializes deployment attempts with a Postgres session
advisory lock. It checks the source database and applied migration set,
validates the signature and refuses stale or previously consumed evidence.
Before running any core or plugin migrations, it writes an append-only
audit event with the verified point, source and candidate image digests,
plugin lockfiles and key versions. An emergency attempt names its
operator and reason in its own append-only event. These events also go
to the external audit stream.

Provider telemetry is independent. A dedicated workload reads database
PITR, reported backup failures and file replication lag. Iki publishes
the freshness of those observations and the age of a verified restore
drill to organization administrators. It exports the same alert
conditions to Prometheus. Unreadable protection and explicitly disabled
PITR have distinct states.

## Consequences

An upgrade requires a restored copy and time to read its files. The
verified file list comes from that copy, so newer writes on the live
database cannot conceal missing files from the selected time. The
operator keeps cleanup fenced and retains the referenced versions
through the rollback window. The database migration record and external
audit stream identify the exact starting point if a migration fails. An unreleased anchor can gain core prerequisites after an
earlier development deployment applied it. The migrator reads the prior
schema, then applies the new prerequisites from the full migration graph.

See the [disaster recovery runbook](../disaster-recovery.md) for the
upgrade, override and rollback procedures.
