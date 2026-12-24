# 0353. Database cutover seals one source position

Date: 2026-12-03

## Status

Accepted

## Context

A copy can contain the right migrations and still lag behind the last committed write. The
maintenance switch leaves some paths able to write. The deployment needs a boundary that
covers those paths and that an operator can prove a copy reached.

## Decision

Keep the verified recovery point required by [ADR 0344]. Use the audited read-only switch
and the recovery pause in [ADR 0347], then isolate both database and storage from writers.
Require a database-scoped read-only default, a drained source with no other client sessions
or prepared transactions, and a direct connection to the primary. The operator enforces
access restrictions on the network, roles and storage.

Only the source seal transaction may explicitly use read-write mode under this fence.
It records the committed cutover marker and captures the state under the migration lock.
The seal names the source WAL position after that commit and binds it to the source
endpoint, verified recovery evidence, deployment record, exact running build, migration
revision and key versions. A destination check needs a copy reference and proof of a
position in the source's WAL stream. The source marker must be present independently of
that operator-supplied position.

## Who is still connected

On CloudNativePG, Cloud SQL, RDS and the single-machine installer, the seal checks
only its own database on a primary. PostgreSQL can hide another session's
`backend_type` from the database owner. It still publishes the login OID in
`pg_stat_activity.usesysid` for a client, a WAL sender or a database-connected
background worker, including workers registered by extensions. A hidden type with
a login OID still blocks the seal. The verifier needs no grant to see other
sessions' queries.

In PostgreSQL [17][status17] and [18][status18], these are the process kinds
that can have a database ID without a session user:

- An autovacuum worker maintains storage and planner statistics. It leaves the
  logical rows and schema compared by the seal unchanged. The drain allows a
  visible autovacuum worker or a row with both a hidden type and no session user.
- A [slot synchronization worker][slots] connects on a standby. The seal refuses
  a standby, and promotion stops slot synchronization.
- A standalone backend runs in single-user mode. It cannot coexist with the
  server connection used to seal.

The launcher and auxiliary processes have no matching database. A visible
unexpected type still blocks the seal. Recheck this list when qualifying a new
PostgreSQL major under [ADR 0359](0359-support-two-postgresql-majors.md).

[status17]: https://github.com/postgres/postgres/blob/REL_17_STABLE/src/backend/utils/activity/backend_status.c#L297-L304
[status18]: https://github.com/postgres/postgres/blob/REL_18_STABLE/src/backend/utils/activity/backend_status.c#L438-L456
[slots]: https://github.com/postgres/postgres/blob/REL_18_STABLE/src/backend/replication/logical/slotsync.c#L1216
[ADR 0344]: 0344-deployment-migrations-start-from-a-verified-recovery-point.md
[ADR 0347]: 0347-recovery-reconciles-outside-effects-before-dispatch.md
