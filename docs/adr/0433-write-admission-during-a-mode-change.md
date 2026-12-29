# 0433. Write admission during a mode change

- Status: Accepted
- Date: 2026-12-28

## Context

A deployment move must include every eligible project committed before the
source becomes read-only. Admitted work can span several transactions. While
it finishes, people still need connections to read records and check status.

## Decision

A write tries once for shared admission on the read-only advisory lock. A
single transaction holds it to commit. A request or job spanning transactions
holds it on its database session through the last effect. When several locks
are needed the order is recovery, read-only, then standby. Session locks
release in reverse order.

A switch queues once for the exclusive lock. PostgreSQL lets existing holders
finish, including nested operations on the same session. While the switch is
waiting or holds the lock, new writers receive HTTP 503 with `Retry-After`
and background writers defer. After acquiring admission, a writer reads the
committed mode in a new statement. An active read-only mode still returns
HTTP 409 with the operator's reason.

The operator command reports elapsed time every five seconds. The switch
waits for admission for up to one minute, honouring any shorter database
lock timeout. A timeout rolls the change back and releases the queue. A
single continuous wait gives the switch its place ahead of later writers.

Starting a move checks for a replay of an existing receipt and releases
shared admission before the move takes the exclusive lock. The move then
refreshes the caller's roles and lists projects under that lock. The freeze,
the inventory (including skipped samples), the exports and the move commit
together. Ending and abandoning a move also take the fence exclusively.

## Consequences

A project accepted while the switch waits participates in the move. If the
caller lacks a required role at the freeze, the entire start rolls back.
Competing moves serialize and only one can start. Reads and searches can
continue while an operator waits for admitted work or retries a switch.
