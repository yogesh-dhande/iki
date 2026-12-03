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

[ADR 0344]: 0344-deployment-migrations-start-from-a-verified-recovery-point.md
[ADR 0347]: 0347-recovery-reconciles-outside-effects-before-dispatch.md
