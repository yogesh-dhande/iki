# 0354. Database cutover compares logical state

Date: 2026-12-03

## Status

Accepted

## Context

A provider-managed copy can change physical page layout and tuple identifiers. A
count-only or sampled check can miss a modified row or a sequence that would reuse
an existing identifier.

## Decision

Compare the durable Iki and plugin data in one repeatable-read transaction on each
endpoint, on the same PostgreSQL major version. Compare exact counts and SHA-256
checksums of canonically ordered, length-framed PostgreSQL row representations.
Compare table definitions, functions, Iki views, and sequence definitions, values and
call flags. Keep the audit, recovery and usage journal tables in the comparison.

Exclude physical layout, statistics, connection state and the unlogged
rate-limit counters. Verify the schema, decryption and each referenced object
version with the restore checks. Replay the first and last published usage pages
and prove the saved final cursor resumes. Refuse unsupported public data relations
until they can be compared. Report audit rows written after the sealed marker
alongside differences, including reconciliation writes.

## Amendment. PostgreSQL 18 dump and restore

PostgreSQL 18.6 can deparse a CHECK, partial-index predicate or trigger condition with a cast
from a literal `varchar[]` to `text[]`, then rebuild the same predicate with
the cast applied to each element. For a flat array of explicitly typed string
literals, these expressions produce the same `text[]` when PostgreSQL records
the built-in `varchar` to `text` cast as binary. PostgreSQL can use the string
bytes as-is, with the same order, array bounds and collation behavior.

During the read-only capture, parse just this literal array form from the
PostgreSQL-deparsed predicate and use the per-element spelling. Compare the
remaining definition verbatim and retain the constraint validation and index
validity flags. The comparison still distinguishes literal values, NULLs, type
modifiers, collations, operators and the rest of the predicate. The typed rewrite
keeps the capture inside its existing snapshots and avoids a scratch database
with a separate copy of the source schema. The seal and approval remain bound
to the exact deployment build and endpoints.

See [PostgreSQL 18's cast catalog](https://www.postgresql.org/docs/18/catalog-pg-cast.html).
