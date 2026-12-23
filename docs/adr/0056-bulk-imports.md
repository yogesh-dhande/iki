# 0056. A run's creates can come from a file, checked in resumable chunks and written all at once

- Status: Accepted (duplicates amended by [0115](0115-registries-keep-identities-projects-keep-records.md))
- Date: 2026-11-11
- Refines: [0044](0044-run-results-are-written-all-or-nothing.md), [0052](0052-imports-file-params-and-origins.md)

## Context

A run writes its results from `output.json`, in one transaction, or not at all
(ADR 0044). That holds at most 10,000 creates in 2.5 MB, and each is written as
a person's create is: a handful of queries, and a webhook event. That's right
for a structure prediction's model or a FASTA file of a few hundred
sequences. It isn't for the imports our users run: a vendor's catalogue of
millions of compounds, a sequencing project's assemblies, a panel's worth of
GenBank records. One entity at a time, 10 million entities take most of a day,
and a worker that dies near the end leaves nothing.

Two things don't change at this scale. An import is still all or nothing: a
reviewer in a regulated lab expects an import to be there whole or not at all,
and nobody should act on half of one. And each entity still gets everything a
create gives it: its revision, history, project, provenance (the run that made
it, where it came from) and duplicates found as for any create.

## Decision

**The command names a creates file.** Instead of `creates`, `output.json` may
name `creates_file`: a file in `IKI_OUT_DIR` with one create per line, each as
an item of `creates` is (JSON Lines). The worker uploads it with the run's
other files, through the same multipart uploads, and puts its ID in its place.
The DNA plugin's import switches to one past a thousand records (or a
megabyte of them), reading its file a line at a time, so it imports up to 10
million records in one run.

**Each line holds at most 32 MiB**, measured in bytes before parsing and
excluding the newline. The same reader checks a spreadsheet's intermediate
rows during preview and when writing its creates file. An oversized line
stops the whole import and identifies the line, including at end of file.

This limit assumes the task container's default 1 GiB memory limit. Two
imports with a maximum-size line each, four short uploads and an invitation
command together peaked at 833 MiB with swap off. The 512 MiB Scale check
below covers many smaller lines. Attach large data to the run as a file.

**The job stays `committing` while the task runner imports the file**, in two
phases:

1. **Checking**, a chunk of 10,000 lines (or 32 MiB) per transaction. Each
   line is checked as an item of `creates` is: against the action as
   launched, then against its type's fields and rules as the launcher, with
   the same code as a create (`entities.prepare`). A line's problems point at
   `#/creates_file/<line>`. As the runner checks the JSON, it keeps the
   original lines and collects all the reference IDs for one lookup across
   the chunk. It decodes up to 512 lines or 512 KiB at a time for field
   checks, rules and COPY into `iki_import_line`. A larger line forms a batch
   of its own. This bounds how many expanded notebook bodies and staging
   rows are in memory together. A problem in a later batch rolls back the
   chunk's earlier copies. Problems keep their order by stage and line.
   Each chunk commits with how far it got (the byte
   offset and line count). A task works for 30 seconds, then enqueues the next,
   so a long import doesn't hold a runner while it's checked. An import interrupted for any reason
   (its runner's pod evicted, the database restarted) goes on from its last
   chunk, and a big file is never checked twice. After 100 problems it stops
   looking, and the run fails with them.
2. **Writing**, once every line is checked and none has problems: everything
   in one transaction, with `INSERT … SELECT` from the staged lines. That
   covers entities, their tables, history and list items, revisions, project
   links, the run's effects, external origins and lineage. It also includes
   the rest of the output (`updates`), re-checked against the launcher's access
   as any result is. For a new notebook with content, the ordinary checkpoint
   writer records its first edit and search document in that transaction. The
   edit carries the revision's person, client and agent. Its run effect links
   the entry to the run and the job that wrote the file. The writer publishes from the
   latest numbered edit of each entry in the batch. It checks the keys
   returned by the document write against the expected entries, sequences
   and revision numbers before committing, and extracts passages by those
   edit keys. Reading the documents back can scan the whole import for each
   entry if another connection's ANALYZE sees only a handful of committed
   documents.

The checks for holds and standing guards use the same resolved lines as
the insert. Each newly created record appears once, along with any created
inline. Only types with checks need another read. The runner streams the IDs
and reads at most 500 records at a time, each by primary key. A limit on
the correlated lookup keeps PostgreSQL from turning it back into a join.
Autoanalyze during the write can see the new pages while it can still
count only the old records. With four records counted during a 100,000-line
import, joining the new effects back to the records for their types read
five billion index entries.

Likewise, the statement that records how each source made its records
uses the origins returned by the insert itself (ADR 0106). Inline creates
and matched lines already recorded theirs. Checking all the origins
against all the new software records can repeat the same scan for every
line.

Duplicates are resolved in SQL as a run's creates resolve them. For types
that reuse duplicates, an entity the launcher can read with the same identity
is reused and linked into the run's project, and so is an earlier line's. While
it writes, the import holds an exclusive advisory lock per identity type. Every
create holds that lock shared, so none can slip a duplicate in meanwhile. HRIDs
come from each type's sequence in line order.

An import of a large file is a long task (ADR 0030), so writing it, which one
task does in one go, leaves the runner's other threads to short tasks.

If a plugin changes after checking began, the lines may no longer fit, so the
import checks them all again. It records a hash of the installed plugins and
starts a new round when they differ. Cancelling stops it at its next chunk,
writing nothing.

**Three starts without progress stop the import.** A worker commits the
start before checking a chunk or writing the records. Committing progress
resets the count in the same transaction as that progress. A lost worker
leaves its start counted. Neither waiting for a file scan nor requesting
cancellation charges a start.

An expired lease and housekeeping can both schedule the next step. Only the
worker holding the import's session lock (ADR 0393) can start work. After
three lost attempts the next worker records the count in the run's history
and ends the run with `import_failed` before trying the work again. A worker
that catches an exception on the last attempt can report the reason itself.
Staged lines are deleted 50,000 at a time once an import ends.

An import's errors never copy record content into logs or history. When
PostgreSQL identifies a row it cannot store, Iki reports the original file
line and a fixed explanation. Plugin rule failures keep their rule labels.

**Staging is one table, made by a migration.** The app's database role can't
create tables, and shouldn't be able to. `iki_import_line` is keyed by
import, round and line, without foreign keys, so millions of rows don't each
check one.

**Two differences from `creates`, documented in the spec.** Webhooks get one
`entity.imported` event for the run (with counts) instead of `entity.created`
for each entity: a receiver can't usefully take ten million events, and the
run's effects list every entity. And lines can't attach files: each would be
its own upload, and imports of that kind come in `creates`.

**Reading results scales too.** A run's answer lists its first 100 effects,
counts all of them by kind (the import's counts, not a count of millions of
rows on every read), and gives the cursor for `GET /runs/{ref}/effects` to go
on. A new index on `(run, id)` keeps that a range scan. The run page shows the
counts and pages with Show more. An attempt shows how far its import has got.

**Refresh statistics after a large import commits.** Following
[PostgreSQL's bulk loading guidance](https://www.postgresql.org/docs/17/populate.html#POPULATE-ANALYZE),
a file import (including a spreadsheet) or a group of bundles uses the
transaction's net inserts per table and the
[default automatic analysis threshold](https://www.postgresql.org/docs/17/runtime-config-autovacuum.html#GUC-AUTOVACUUM-ANALYZE-THRESHOLD)
of 50 plus 10% of the previous row estimate. Above it, the task runs
`ANALYZE` once per qualifying table after commit and records the elapsed
milliseconds and counts in the import's activity. It respects recovery,
read-only and drain fences. Failures are logged and leave the import
committed. Analysis keeps a reader from sorting an entire ID range while
the planner still expects four rows. Key lookups keep that work linear
even before analysis finishes (ADR 0103).

## Consequences

- An import is still all or nothing. Its write is one long transaction:
  about 20 minutes for 10 million proteins on a laptop's database (25 for the
  whole import), most of it maintaining the trigram and full-text indexes
  every create pays for too.
  Foreign keys are checked after each statement, not all at commit, so their
  checks don't queue in memory.
- `make check-scale` imports 10 million proteins, interrupted halfway, and
  checks every one was written once. It also runs a 100 MiB notebook
  import in a task container capped at 512 MiB with swap off and records
  its peak memory usage. CI runs both checks nightly and on demand.
- Checking is one task at a time per import, about 28,000 lines a second. If
  imports need to go faster, the file's byte ranges could be checked by
  several runners at once, since each chunk is already independent.
