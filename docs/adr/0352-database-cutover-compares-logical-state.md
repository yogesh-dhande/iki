# 0352. Database cutover compares logical state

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
