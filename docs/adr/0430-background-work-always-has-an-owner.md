# 0430. Background work always has an owner

- Status: Accepted
- Date: 2026-12-28

## Context

A runner can stop before or after any commit. In particular, a move commits
a group of projects together and then records its progress. A slow worker
can finish after another worker has taken its lease.

## Decision

Bundle exports, imports, incoming moves and spreadsheet imports record the
task ID in the same transaction that queues the work. A queued retry keeps
that ID. Each attempt has its own lease token. The worker locks the request,
checks its state and checks the task and lease before publishing a result.
Each export attempt writes a separate archive so a late upload leaves the
published bytes intact.

A sweep checks for requests whose tasks have ended or gone. It takes the
request lock and checks again, one request per transaction. It records a
failure with the next step the requester can take. A held archive waits
for the scan decision. Outgoing moves can finish their exports while the
source is read-only.

A move owns its confirmed group imports together. Before retrying, it
settles committed imports under the move lock, including each project's
archive status and the move's completion. A retry starts with the first
unapplied group. If the task ends, the sweep settles committed projects
and reports the remaining interrupted imports. The confirmation continues
to identify who authorised the work.

Bundle writing, planning, applying and move application each allow three
attempts. A spreadsheet read has one three-attempt budget. A preview can
resume at its saved position and passes ownership on with its progress.
Starting the run and recording it on the spreadsheet commit together.

Each retired preview round keeps a cleanup request. Maintenance replaces
an ended cleanup task while the request remains due. The last batch removes
the stored copy and commits the completion flag for the matching retained
round together with deletion of the remaining rows and cleanup request.

## Consequences

Task history can expire independently of the records it describes. The
queue determines when to retry. A long queue or a slow workbook keeps its
owner. A repeated cleanup after a rollback can delete the stored copy again
safely.
