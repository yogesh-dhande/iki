# 0443. Notebook backlinks read indexes written with each save

- Status: Accepted
- Date: 2026-12-30
- Refines: [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md)

## Context

Every save of a notebook entry keeps the whole document as it stood: each
autosave while someone types, and each numbered checkpoint (ADR 0335). That
history is evidence. It shows who wrote what and when, a replaced
attachment's earlier file, and what a signature signed. It stays as it is.

A record imported from a file links back to the notebook file blocks that
held that file, including a block whose file was later replaced. Each link
names the latest numbered revision that held the file, or for readers of the
entry's project, the latest draft edit when no revision did. Matching the
file's ID against every stored edit of every entry the reader can read finds
them, but its work grows with every autosave in the deployment, not with the
links found.

Entries that name a record are found from the latest revision's blocks,
which are stored apart from the edits. Mentions in text and record blocks
have indexes. A working table names records in its cells, deep in each
table's rows.

The performance seed has a notebook written as a lab writes one: 240
entries, from quick notes to long write-ups, with 6,520 autosaves and 853
numbered edits (48.4 MiB of stored documents; the median document is 17.0
KiB and the largest 104.9 KiB). There, matching the stored edits for a
record's notebook sources takes about 210 ms of SQL and reads all 20,388
stored edits, and finding the entries whose working tables name ten records
by reading the tables reads all 84,136 stored blocks.

## Decision

**Each edit records where its file blocks hold their files as it is
written.** `iki_notebook_file_block` has one row for each entry, block and
file a block has held, with the latest numbered revision and its edit that
held it there, and the latest autosave that did. Writing an edit and its
rows is one step (`notebooks.append`), used by autosaves, checkpoints and
bundle imports alike, in the edit's transaction under the entry's lock. A
save adds or updates the rows of the file blocks it holds, in one statement,
and nothing for a document without file blocks.

A containment index of the stored edits would answer the same question, but
it indexes every value of every document at every autosave, to find the few
values that name a file. The rows hold only those.

**Backlinks read those rows by the file's ID.** They keep the same access
checks: only entries the reader can read, and a draft-only link only for
readers of the entry's project. They name the same revision or edit the
edits themselves would.

Edits are stored as before, each with the whole document. The history, its
audit events and signatures don't change, and a bundle carries the edits,
from which an import records the rows again. A migration records the rows of
the edits already written.

**A working table's records are found through an index.** A GIN index of
the record IDs its cells name, kept by PostgreSQL as the latest revision's
blocks are written, answers which entries' working tables name a record, as
the text and record block indexes already do for mentions and record blocks.

**Both GIN indexes take each save's entries as it is written.** The index
of mentions in text and the index of working tables' records are set with
`fastupdate = off`. With PostgreSQL's default, a GIN index queues new
entries in a pending list until a vacuum moves them into the index, and
every lookup reads the whole list, once for each record it looks for. On the
seed, before autovacuum reached the blocks, the list held all 47,667 entries
of the mentions index: finding the blocks that mention ten records or show
them as record blocks took 36 ms through the index, more than reading all
84,136 blocks, so PostgreSQL read them all. With entries written into the
index as each save is, that lookup reads the index in 4 ms whether or not a
vacuum has run, with the blocks as written or grown to 497,281. Loading the
seed takes about as long (a median of 151.6 s against 150.5 s), and the
mentions index is smaller: 440 KiB in place of 2.0 MiB.

## Consequences

- A record's notebook sources are found in time that grows with the links
  found, however much the lab has written: about 29 ms of SQL on the seed,
  in the same 9 statements.
- A save that holds file blocks writes their rows too: one more statement.
  Saving a 40-block entry with file blocks went from 39 to 40 statements and
  from about 68 to 70 ms of SQL.
- `make check-performance` loads a notebook project written as a lab writes
  one: notes, bench logs and long write-ups that mention records, show them
  as record blocks and in working tables, and attach instrument files, each
  saved many times between checkpoints. It holds a record's notebook sources
  and the lookup of the entries that name records there to budgets, with no
  sequential scan of a large table. Finding the entries that name ten of its
  most used records takes about 24 ms of SQL, against 30 ms reading every
  working table, and stays with the tables that name them as the lab writes
  more.
- Loading the performance seed takes about 95 seconds longer, for the
  notebook's 613 checkpoints.
