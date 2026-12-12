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
the word index to sync, including when a
field starts or stops being searchable. Trigram indexes and constraints
continue through the existing migration mechanism.

Sync compares the expected word indexes with the PostgreSQL catalog. It
recognizes exact legacy identities and marks the indexes it takes over.
It creates missing indexes, replaces managed indexes whose physical
definitions differ, and removes managed indexes for fields the release no
longer indexes. A conflicting index outside those recognized identities
stops the deploy. A matching owned index takes no DDL on the next sync.

An index change runs in the transaction that applies the plugin migrations,
as in [ADR 0134](0134-a-deploys-migrations-and-their-guards-are-one-transaction.md).
Creating or rebuilding a word index uses ordinary PostgreSQL DDL. Creation
can block writes, and removal or replacement can block reads and writes.
Locks can last until the transaction commits. The index statements use a
five-second lock wait budget and a 60-second statement budget, bounded
further by any lower limit already in force. A failed statement aborts the
transaction. The release checks time actual builds on the shared large seed
and give the elapsed time and lock mode in the result. The seed budget is
five seconds each for creation and replacement of the request instructions
index, on at least 5,000 populated request rows. Preflight lists work against
the source schema. The applied plan is recomputed after logical migrations,
which can remove or rename the tables and columns involved.

Deployment preflight lists the physical plan alongside the logical migration
graph. The plan is part of the approval recheck, and a same-build redeploy
with work left in the physical plan needs the ordinary recovery gate. Upgrade
evidence records the planned operations and the applied operations with their
durations. Recovery markers record the source inventory. Rollback evidence
shows the attempted plan and checks the restored inventory against the
source, when the source recorded one. Plugin upgrade rehearsals run the same
sync going forward and back.

## Consequences

Updating the materialization of word search ships with an Iki release. A lab
can keep its pinned plugin while Iki changes that recipe. Operators can see
which tables need index work before approving an upgrade, and can allow for
its lock duration. An online build would need a separate lifecycle for
concurrent DDL and its partial results. This decision uses the existing
transactional deployment lifecycle.
