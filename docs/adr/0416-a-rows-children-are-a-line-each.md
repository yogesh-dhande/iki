# 0416. A row's children in a bundle are a line each

- Status: Accepted
- Date: 2026-12-27
- Amends: [0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)
  (a trigger's firings and a folder's records are lines of members of their
  own) and
  [0401](0401-writing-checking-and-planning-a-bundle-hold-a-bounded-amount.md)
  (those members are written, planned and applied a batch at a time)

## Context

`bundle/v2` has no part that grows with the project
([ADR 0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)):
each NDJSON line is one thing, and its reader takes a line of up to 64 MiB.
The writer refuses a longer line, so a part that grows inside one line
limits how long a project can live and still move.

Two optional members
([ADR 0378](0378-a-whole-project-moves-in-its-bundle-with-its-history.md))
held a list without a limit in one line:

- `triggers.ndjson`: a trigger's settled firings. A schedule may run every
  five minutes ([ADR 0081](0081-scheduled-triggers-run-as-a-service-account.md)), which settles 288
  firings a day at about 450 bytes each. One trigger's line would pass
  64 MiB in about 1.4 years.
- `folders.ndjson`: the records placed in a folder, about 39 bytes each. A
  folder holding 1.7 million records would pass it.

The exporter and the import's plan also held each such list whole, where
[ADR 0401](0401-writing-checking-and-planning-a-bundle-hold-a-bounded-amount.md)
bounds what they hold.

## Decision

**A row's children are a line each, in a member of their own.** The child
member is named for its parent and comes right after it:

- `trigger-firings.ndjson` follows `triggers.ndjson`. Each line is one
  settled firing: its trigger's `id` as `trigger`, its `ordinal` among the
  trigger's firings, oldest first, and the firing as before. Its
  `elsewhere` names the other projects' records it names, which the
  trigger's line held for all its firings before.
- `folder-placements.ndjson` follows `folders.ndjson`. Each line is one
  record placed in a folder: the folder's `id` as `folder`, its `ordinal`,
  and the entity as `record`.

A parent's children are consecutive lines, numbered from 1 without a gap,
and the parents come in the order their member lists them. A parent with no
children has no lines. `triggers.ndjson` and `folders.ndjson` keep each
parent's own fields. `bundle.json` counts each child member under its name,
and `bundle/v2`'s `$defs` describe its lines (`triggerFiring`,
`folderPlacement`). This is the shape a record's revisions already have
(ADR 0397). A tool reading a bundle without Iki rebuilds a trigger's firings
or a folder's records the same way: group the child lines by their parent's
ID, in order.

**The reader checks the grouping as it reads.** It holds the parents' IDs,
and one child line at a time. It refuses a bundle whose child lines name a
parent its member hasn't, aren't together in the parents' order, or skip
an ordinal.

**Each side holds a batch of children.** As ADR 0401 bounds the rest:

- The exporter reads a trigger's firings through a cursor, 500 at a time,
  oldest first, and a folder's records, 500 folders at a time, in the
  folders' order.
- The plan reads 500 children at a time. Of each parent it keeps how many
  children come and how many are here already. It keeps a decision for
  each child that waits for another project (ADR 0378), as other members'
  rows do.
- Applying reads them again 500 at a time and writes what the plan
  decided. The plan is made again under the import's locks and compared
  with the one reviewed, so the two agree.

A firing or placement's size doesn't depend on how many its parent has. A
schedule every five minutes for 25 years, 2.6 million firings, writes 2.6
million lines of about 450 bytes. The format and the code are the same on
every deployment and every cloud.

**The ledgers stay a line per entity.** `amounts.ndjson` and
`storage.ndjson` write each entity's ledger with its line, as before. A
ledger is one sample's: a row for each draw, transfer or move of that tube
or box. Its plan compares the bundle's ledger with the target's as one
sequence, to append only what the target lacks (ADR 0378). A line holds
about 150,000 movements, more than a physical sample sees in its life.
A ledger can become child lines in the same way if a kind of record needs
more.

## Consequences

- A project's triggers and folders can grow for as long as the project
  lives and still move within `IKI_BUNDLE_MAX_BYTES`.
- `make check-scale-bundles` and `test_bundle_memory` give every record of
  the measured project a place in one folder, and a schedule fires twice
  for each record. At the scale check's 100,000 records, that's 200,000
  firings, about 89 MiB, which one line couldn't hold. Each step must
  still stay within its bound.
- A bundle has two more members. A bundle made before this change isn't
  read: export it again, as for any change of `bundle/v2` before the first
  release (ADR 0397).
- The plan's waiting rows name the `trigger-firings` member, where they
  named `triggers`.
