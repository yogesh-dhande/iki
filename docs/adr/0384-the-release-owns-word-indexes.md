# 0384. The release owns word indexes

- Status: Accepted
- Date: 2026-12-11

## Context

Iki's plugin builder checks each committed migration graph against the models
it generates. A change to the expression in a full-text GIN index used to fail
that check even when the plugin, its fields, and all its migration bytes were
identical. Labs would have to release a new plugin to pick up an Iki storage
fix. The plugin API audit reproduced this by changing only the indexed prefix
from 100,000 to 99,999 characters.

## Decision

The plugin's logical migration graph describes the data it owns. It keeps
tables, columns, author-declared constraints, history, and explicit data
operations. The release owns the physical recipe for indexing searchable
text. The declaration `searchable` still says whether a field accepts word
search, and the public prefix limit in [ADR 0233](0233-a-text-fields-word-index-never-fails-its-save.md)
stays at 100,000 characters. The search and the index derive their expressions
from the same release recipe.

Generated models omit the release's word indexes. The migration comparison
projects out only recognized historical Iki word indexes on plugin tables.
Historical migrations and their archived hashes are preserved. The deployment
schema editor preserves their Django state while leaving recognized word-index
DDL to sync, including on a fresh install and on reversal. Sync adopts matching
legacy indexes already present in a database. Future generated migrations leave
the word index to sync, including when a field starts or stops being searchable. Trigram
indexes and constraints continue through the existing migration mechanism.

Sync compares the expected word indexes with the PostgreSQL catalog. It
recognizes exact legacy identities and marks the indexes it takes over.
It creates missing indexes, replaces managed indexes whose physical
definitions differ, and removes managed indexes for fields the release no
longer indexes. A conflicting index outside those recognized identities
stops the deploy. A matching owned index takes no DDL on the next sync.

On committed text columns, the deploy prepares each missing or changed index
with `CREATE INDEX CONCURRENTLY` under the deployment advisory lock before
opening the guarded transaction. Readers and writers can keep using the table.
Before activation, sync rechecks the staged index's table, column, recipe,
readiness and validity. It uses index renames inside the guard transaction
to activate it. The renames take `ShareUpdateExclusiveLock` on the indexes
and do not block table reads or writes. A previous index remains valid for
old pods and a reverse hop. Iki keeps one side index per field. A later
replacement reuses it if its recipe matches, or drops it concurrently before
building another. A build timeout leaves the active index in place. A retry
reuses a valid staged index or drops an invalid one concurrently and rebuilds it.

Plugin migrations, triggers, views and grants still commit together under
[ADR 0134](0134-a-deploys-migrations-and-their-guards-are-one-transaction.md).
A failed guard transaction rolls back activation, including its renames and
ownership marks. An auxiliary index prepared before the transaction can remain
to be reused on the next attempt. It has no constraint or guard and can be
rebuilt, so recovery inventory checks compare the active indexes. Indexes
whose table or text column is made by the migrations are created in the
guarded transaction. PostgreSQL also requires ordinary index creation on a
partitioned parent. Ordinary creation can block writes, and ordinary
removal or replacement can block reads and writes until commit.

Index DDL has a five-second lock wait budget and a 60-second statement
budget, bounded further by any lower configured limit. Preflight warns
that a build can exceed the statement limit and stop the upgrade. A lab
can keep serving with the previous index if a build is cancelled. The
release checks actual builds on the shared seed, with a five-second budget
each for creation and replacement on at least 5,000 populated request rows.
The applied plan is recomputed after logical migrations, which can remove
or rename tables and columns.

Deployment preflight lists the physical plan alongside the logical migration
graph. The plan is part of the approval recheck, and a same-build redeploy
with work left in the physical plan needs the ordinary recovery gate. Upgrade
evidence records the planned operations and the applied operations with their
durations. Recovery markers record the source inventory. Rollback evidence
shows the attempted plan and checks the restored inventory against the
source, when the source recorded one. Plugin upgrade rehearsals run the same
sync going forward and back.

## Consequences

Updating the materialization of word search ships with an Iki release.
A lab can keep its pinned plugin while Iki changes that recipe, as required
by [ADR 0383](0383-plugin-contracts-keep-their-meaning-across-releases.md).
A concurrent build can take longer and keep two GIN indexes on a field
after a recipe change. It avoids holding a table lock for the time it
takes to scan and index that field. The previous index still has a use
while old pods serve and when a deployment reverses the recipe change.
