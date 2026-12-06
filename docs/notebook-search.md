# Build and rebuild notebook search

Notebook search finds phrases in an entry's sections and values captured in
its result tables
([ADR 0363](adr/0363-notebook-search-opens-the-section-at-its-revision.md)).
It also finds what the entry says beside its document: what was done in place
of a protocol step and why, why a step was skipped, why the entry amends a
released one, and why a review returned it for correction. It reads a
projection of each entry's latest numbered snapshot, with those notes as the
entry says them now. A checkpoint writes the projection in its own
transaction, and so does a capture into a snapshot that is already numbered.
Recording a step's outcome, starting an amendment and returning an entry for
correction update its notes in their own transactions too. The projection is derived data. Iki can
discard it and rebuild it from the entry's history and capture pins without
changing either.

An operator with access to the deployment runs `iki-server index_notebook_search`
inside it:

```sh
kubectl -n iki exec deploy/iki-web -c web -- iki-server index_notebook_search
kubectl -n iki exec deploy/iki-web -c web -- iki-server index_notebook_search --verify
kubectl -n iki exec deploy/iki-web -c web -- iki-server index_notebook_search --all
```

## When to run it

- **After upgrading to a release that adds notebook search to existing
  entries.** Until a run finishes, searches read entries that have no
  projection through a slower fallback over their snapshots. The fallback
  finds sections but not captured values. Run the command soon after the
  upgrade. On a new deployment there is nothing to backfill.
- **After a release changes what the projection holds.** The release notes
  say so. Projections built by the older layout still answer searches until
  they are rebuilt. Layout 3 adds the notes above: until a plain run rebuilds
  an entry built by an earlier layout, its deviations and reasons aren't found.
- **After an import or repair that wrote notebook history directly**, without
  Iki's ordinary writer. Use `--all`.

A database restore brings back the projection with the rest of the
database, so a restore doesn't need a rebuild.

## What it does

Without options, the command builds only the projections that are missing,
behind their entry's latest numbered snapshot, or built by an older layout.
`--all` rebuilds every entry's projection.

It works through entries in ID order, 200 at a time (`--batch-size`). For each
entry, it first reads the pinned result values without holding the entry's
write lock. Then it takes the lock and checks the snapshot again. If a
checkpoint numbered a later snapshot in the meantime, that checkpoint has
already indexed it, so the command keeps the newer projection. People can keep
editing while the command runs.

You can stop the command and run it again at any time:

- A plain run skips entries that are already built.
- An unfinished `--all` run records the last entry it reached and resumes
  after it. Add `--restart` to start from the first entry.

The command pauses while Iki is in recovery mode. It runs in read-only mode
because the projection isn't lab data. Purged entries have nothing to index.

`--verify` changes nothing. It compares each projection, notes included,
with what a rebuild would read now. It lists the entries that differ, and you can rebuild them
with `--all`.

## Output

Progress lines give the batch, the last entry ID reached, counts by outcome
and the rate:

```text
Batch 12 through entry 0193a6c1-…: 1800 current, 600 indexed (310 entries a second).
Notebook search is built: 1800 current, 789 indexed.
```

Outcomes:

| Outcome      | Meaning                                                 |
| ------------ | ------------------------------------------------------- |
| `current`    | Already built from the latest snapshot. Left unchanged. |
| `indexed`    | Built now.                                              |
| `superseded` | A checkpoint during the run indexed a newer snapshot.   |
| `gone`       | Purged, or never numbered. There is nothing to search.  |

A failure is reported by entry ID and error class, never with document text.
Logs may be shared with people who can't read the entries. The run continues
with the next entry and exits with an error at the end. Run the command again
to retry the failed entries. The fallback stays on until a run finishes
without failures.
