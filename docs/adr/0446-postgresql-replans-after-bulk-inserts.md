# 0446. PostgreSQL replans after bulk inserts

- Status: Accepted
- Date: 2026-12-31
- Builds on [0056](0056-bulk-imports.md) and
  [0444](0444-project-notebooks-keep-their-last-edit-order.md)

## Context

PostgreSQL can reuse plans inside foreign key checks and trigger
functions, even when Django sends each statement separately. A scan is
cheap when the referenced table fits on one page. A single import can
grow that table to thousands of pages in the same transaction.

A file import checks its foreign keys at the end of each statement. A
bundle can accumulate many small writes and leave checks until commit.
Both need the planner to see the new table size while the writer still
owns the transaction. The statistics refresh after commit (ADR 0056)
serves other sessions.

## Decision

Iki's Django PostgreSQL backend counts the rows PostgreSQL reports for
successful `INSERT` commands on each physical connection. At 1,000 rows
it issues [`DISCARD PLANS`](https://www.postgresql.org/docs/17/sql-discard.html)
once and starts counting from zero. PostgreSQL plans the next use of each
cached statement afresh. A separate cursor leaves the writer's row count
and `RETURNING` rows available.

The counter follows the session across pool checkouts. The web server,
task runners, imports and migrations all use this backend. A thousand
records occupy about twenty pages of the record table in the test data.
That lets a plan made for one page see real growth while keeping the cost
to one extra command per thousand inserted rows at most. A single insert
of a million rows pays for one command.

The count measures work on the connection. An upsert that updates a row
or a transaction that later rolls back can bring the next refresh forward.
A command that skips conflicting rows counts only the rows it writes.
The refresh applies to subsequent statements and deferred checks.
A trigger's work within one statement still needs a bounded plan of its
own (ADR 0444). The file loader uses `COPY` for staging and `INSERT`
to publish the records.

## Evidence

On PostgreSQL 18, one session checked project links against a table of
15 records on one page. The table then grew to 100,005 records on 2,042
pages with the same statistics. Checking 100,000 links took the following
times on the test VM, medians of three runs after a warm-up.

| Session                                                 |      Time |
| ------------------------------------------------------- | --------: |
| Reuse the plan for one page                             | 265.786 s |
| Plan each check separately (`force_custom_plan`)        |   3.288 s |
| Discard plans once before checking                      |   0.489 s |
| Start on a fresh connection, excluding connection setup |   0.480 s |

A pool lifetime takes effect when a connection returns to the pool.
A writer can grow a table and check all its links in one checkout.
Forcing a custom plan for every check spent 2.48 seconds on planning
alone. For a 100,000-protein file import, we rotated the three planning
methods and measured the write stage three times each after a warm-up.
The medians were 37.15 seconds with automatic planning on a healthy session,
36.37 seconds with the insert counter and 98.40 seconds forcing custom plans.

For ordinary requests we alternated five rounds of 15 reads of one
notebook entry and 15 creations after warm-up. Median request times
on the same VM appear below in milliseconds.

| Session                            |  Read | Create |
| ---------------------------------- | ----: | -----: |
| Automatic planning                 |  83.2 |  127.0 |
| Count inserts                      |  79.7 |  127.4 |
| Force custom plans                 |  79.8 |  128.6 |
| Discard plans before every request |  83.1 |  128.9 |
| Reconnect on every request         | 110.7 |  165.0 |

The reconnect row measures a request that pays for a new connection.
A pool spreads those costs across the lifetime of each connection.
The differences among the other read times fall within run-to-run variation.

## Checks

`make check-scale-publish-search` checks the actual project-link foreign
key on PostgreSQL 17 and 18. A session learns the plan on 15 records and
then inserts 100,000 more before linking them. The budget requires at least
one indexed lookup per link and allows at most one sequential visit per
record in total. The ordinary suite exercises immediate and deferred
checks at 5,000 rows and counts refreshes across requests in a one-slot pool.
