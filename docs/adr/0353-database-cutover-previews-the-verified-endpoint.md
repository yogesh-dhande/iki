# 0353. Database cutover previews the verified endpoint

Date: 2026-12-03

## Status

Accepted

## Context

A successful comparison in an operator Job does not establish that web pods have
reconnected to the correct server. A writer enabled too early can invalidate the
copy and make a return to the source lose changes.

## Decision

A signed destination verification can be mounted in web pods during recovery
verification. Start fresh web pods alone and give them a separate read-only
PostgreSQL credential. Readiness checks the live endpoint and build identity,
the copied marker, the recovery pause, and the PostgreSQL fence. Confirm the
logical state once more under those credentials. Keep public ingress and external
writers fenced for the preview.

Use the existing recovery mode and external-effect reconciliation when a move
needs reconciliation. Run it after an exact comparison and an explicit decision
to release, and retain the audit events alongside the verification. The first
destination application write ends the source rollback window. A reverse move
after that point requires verified reverse synchronization or a new recovery plan.
