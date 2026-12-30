# 0444. Project notebooks keep their last edit order

- Status: Accepted
- Date: 2026-12-30
- Builds on [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md)
  and [0363](0363-notebook-search-opens-the-section-at-its-revision.md)

## Context

Writing a draft moves an entry to the top of its project's notebook. A
rename or signature can move it there too. Looking up the last save for
every entry before sorting makes opening the first page cost as much
as reading the whole project's edit history. Even an index that includes
the save time still needs a lookup per entry.

## Decision

Keep one ordering key per entry in `iki_notebook_last_edit`. Take the
later of the record's update time and the save time of its highest edit
sequence. An entry without edits uses the record time. Sequence decides
which save to read even when the clock changes or edits arrive out of
order.

One PostgreSQL trigger function maintains the key in the writer's
transaction. Every subtype creates a base notebook entry row. Inserts
there start the key, appending a save updates it, and changing the
record's time, project or archive state updates its position. The shared
`notebooks.append` writer handles saves, including bulk inserts. Creating
a blank entry, renaming a record and moving it between projects also
affect the list, each without appending a save. The trigger covers all of
these writes and removes an entry's key when it becomes a tombstone.
The history remains the source for reconstructing the keys. Its index
by entity still serves reads of an entry's edits.

Each statement supplies its changed rows in a PostgreSQL transition
table. The trigger plans one upsert for the batch, once the keys are
known. Distinct entry IDs let a batch include several saves of one entry.
This keeps a plan made when the lab had a handful of records from
scanning the growing table for each new entry during a large import.

A full database copy carries the ordering rows along with the records.
The standby publication includes the ordering table, so logical apply
carries the same changes even while subscriber triggers are inactive.
After promotion, new writes maintain the order on the promoted database.
Bundle imports rebuild the order through their entry and edit inserts.

The list seeks by project, archive state, effective time and UUID, using
the same UUID order as [0103](0103-the-grid-answers-a-page-in-the-same-time-at-any-size.md). The cursor carries
the time and original UUID. The list checks the record and entry filters
before taking a page and its look-ahead row. Only those keys need the
details of the last save and revision.

A text search checks the most recent candidates first, including room
for misses. When those matches leave space, the same search checks the
remaining candidates for the rest of the page. Both selections see one
snapshot and use the same document permissions. A sparse search can
still read the project. The API and MCP share the first-page budgets in
[0379](0379-performance-checks-enforce-fixed-budgets.md).
