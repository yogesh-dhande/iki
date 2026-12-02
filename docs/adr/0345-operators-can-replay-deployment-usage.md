# 0345. Operators can replay deployment usage

- Status: Accepted
- Date: 2026-12-02
- Related: [0028](0028-oauth-authorization-server.md), [0133](0133-a-slurm-cluster-runs-container-tier-jobs-its-templates-place.md)
  and [0344](0344-deployment-migrations-start-from-a-verified-recovery-point.md)

## Context

An operator needs to see what resources a deployment uses, compare its
worker pools and explain a changed total after a correction or a restore.
A run's logs, inputs and outputs have no place in that report.

## Decision

Keep a deployment-wide journal in Postgres. The journal's opaque deployment
ID, page boundaries, continuation tokens and numbered fact revisions are
part of the database that [0344](0344-deployment-migrations-start-from-a-verified-recovery-point.md)
backs up and verifies. Writers serialize page publication. A read only sees
committed pages. Once an input cursor has a page of records, another read
at that cursor returns that same page. An empty page means caught up.
Corrections and retractions append entries and leave earlier pages intact.
A lost cursor is reported explicitly.

Give the export its own `usage:read` OAuth scope and require a deployment-wide
operator role. Use the same reader for REST, the Python SDK, MCP and the
operator command. Return only opaque IDs, bounded resource quantities,
timestamps, outcomes and reason codes.

Record an independently allocated attempt once. A worker reports when the
process starts and ends. Slurm reports the allocation and its interval.
An Iki-started machine records its allocation when the provisioner selects
it. The journal excludes packed followers. Weak or missing evidence stays
visible as an unresolved attempt and may later be reconciled with an audited
revision. Use stable reason codes, with `unknown` when the source cannot
distinguish the cause.

Sample durable bucket payload and database bytes at each UTC day's opening.
Publish when that day completes. Keep zero distinct from an unavailable
measurement and record the result for each component.

## Consequences

- An operator can build and verify the same report after later observations arrive.
- A deployment keeps the journal alongside its run history. Restoring a point recovers the pages committed at that point.
- Actual process intervals and allocations take evidence. An older attempt or a lost worker can leave a gap that needs reconciliation.

See [Export deployment usage](../usage-export.md) for the contract and operating procedure.
