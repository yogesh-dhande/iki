# 0401. Writing, checking and planning a bundle hold a bounded amount

- Status: Accepted (a row's children written, planned and applied a batch
  at a time by [0416](0416-a-rows-children-are-a-line-each.md); the task
  runner's scratch volume holds them, and the chart's bundle limit is what it
  holds, by [0431](0431-the-task-runner-has-scratch-space-for-its-largest-work.md))
- Date: 2026-12-25
- Builds on [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md),
  [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md) and
  [0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)

## Context

`bundle/v2` has no part that grows with the project, and its reader holds
the manifest, one line and one chunk at a time
([ADR 0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)).
A project of any size can move within `IKI_BUNDLE_MAX_BYTES`, 100 GiB by
default, only if the code on either side of the format is bounded too:

- the exporter, which reads what goes from the database and writes it;
- `iki bundle verify` and `iki-server verify_bundle`, which check a bundle's
  signatures against its own history, offline
  ([ADR 0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md));
- an import's plan, which works out what each record becomes here before
  anything changes ([ADR 0096](0096-bundles-carry-entities-between-deployments-with-their-history.md)).

Each of these checks something about one record against another one read
earlier or later: a signature against its record's history, an amendment
against its source notebook, a record's unique value against the project's
other records. Holding every record to make those checks would make memory,
not the format, the limit on how large a project may be.

## Decision

**Each of the three holds one record's history at a time, and a fixed
number of rows besides.** What a later check needs of every record is at
most its IDs, a digest or a short summary, never its history's values. The
verifier and the planner keep those on disk. The exporter keeps the IDs of
what goes in memory, about a kilobyte a record.

**The exporter reads the project twice, at its one moment.** Inside the
export's single read-only snapshot, the first pass finds what goes, a few
hundred records at a time. Of each record it keeps its ID, its type and who
made it. It reads each record's history a record at a time, keeps what the
history names (records, files and people, by ID), and lets the rows go. The second
pass writes each member's lines as it reads them, in their order. A record
comes with its revisions and its tables' history rows, merged from cursors
over a few hundred records at a time, each cursor holding a fixed number
of rows. Runs are written a hundred at a time, and signatures as they're
read. Who the lines name is gathered as they go, so `people.ndjson` and
`agents.ndjson` follow from them. Every cursor closes when its reader is
done, even on an error. The bytes it writes are the bytes it wrote when it
held everything: the same lines, in the same order. The records are read
again for their lines, a few hundred at a time, from the same snapshot.

**The verifier reads the bundle in the format's order, and keeps what
later checks need on disk.** First it notes each signature by its record.
Then it notes each file's SHA-256, and each registry entry's history that
the bundle carries, once that history checks out. Then it reads each
record with its history, checks the record's amendment link, and checks
that record's signatures against it: content, history, carried change and
review, all of which need only that record. Each notebook's amendment
summary is kept: its type, source, stated chain, latest revision, and each
revision that set a state. The chains are checked from those summaries once
every record is read. A signature whose record isn't in the bundle fails
its record check.

What it keeps goes to a SQLite file in a temporary folder of its own,
deleted when the check is done, or when its result is let go. SQLite's
page cache is fixed, so memory stays bounded however much is kept. The
results are kept there too, and read back a signature at a time. The text
report and the `--json` report are both written that way. SQLite is part
of Python's standard library, so the check still needs only `iki` and
runs offline.

**An import's plan keeps its records' IDs on disk the same way.** The
bundle's record IDs, and each record's row in the plan this one replaces,
go to the planner's own SQLite file. Records are planned in batches of 500,
or of as many as hold 50,000 revisions if that's fewer, so long-lived
records plan in what new ones do. A batch's records are held without their
history's values: each revision's ID, the values now, and which revisions'
notebook bodies need their numbered edits. A registry entry is held with
its revision count. Each batch looks up the holders of unique values once
per field. A project value held by another record is a conflict unless
that record belongs to the bundle. The planner checks the whole bundle's
IDs, including later batches. For a registry value it reports only that
the value is taken. Conflicts follow field declaration order.

**The same everywhere.** The spool is a file in the process's temporary
folder, so it works the same on a laptop, on either cloud and on a standby.
It needs no database writes, so an export still reads from a read-only
snapshot.

## Consequences

- A project's history can grow without raising what exporting it,
  verifying it or planning its import holds. Measured by
  `make check-scale-bundles` on the test runner, each step's peak memory
  above what its process held as it began:

  | Project                         | Export    | Verify  | Plan     |
  | ------------------------------- | --------- | ------- | -------- |
  | 10,000 records of 100 revisions | 6.1 MiB   | 1.8 MiB | 8.9 MiB  |
  | 100,000 records of 10 revisions | 104.9 MiB | 1.8 MiB | 25.9 MiB |

  Steps that hold the project whole take 2,828 MiB to export the first,
  2,459 MiB to verify it and 227 MiB to plan it.

- What still grows with a project is its records' IDs: about a kilobyte a
  record in the exporter, which is the set of what goes and what it refers
  to. An export saves that set as its references (ADR 0096), to check at
  every download. A plan holds a few hundred bytes a record: its decisions
  about files, runs and outside references, saved with the plan to compare
  when it's applied. A record's history, kilobytes a revision, is never held
  whole.
- `iki bundle verify` uses temporary disk up to about the size of the
  bundle's signatures, files' lines and registry entries' histories.
- Reading a bundle in the format's order makes one more pass over the
  archive, for its signatures. Each pass reads forward once.
- Each week Scale runs `make check-scale-bundles` and reports the time and
  peak memory of export, offline verification and import planning. For
  100,000 tubes with ten revisions each, every step stays within 256 MiB of
  its starting memory and planning has 1,000 seconds. Planning 1,000 tubes
  takes at most 100 SQL statements and at most 20 more than planning 100.
  `test_bundle_memory` checks on every run that ten times the
  revisions leave each step's peak where it was, and that ten times the
  records raise it by no more than their IDs.
