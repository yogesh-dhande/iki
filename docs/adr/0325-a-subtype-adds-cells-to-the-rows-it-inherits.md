# 0325. A subtype adds cells to the rows it inherits

- Status: Accepted
- Date: 2026-11-28
- Extends: [0283](0283-a-subtype-narrows-what-it-inherits.md)
- Amends: [0164](0164-a-subtype-says-which-roles-its-rows-take.md) (a refinement can't
  add cells to a row), [0138](0138-an-identity-reads-sequences-and-sets-of-parts-as-what-they-are.md)
  (whose rows an identity reads)
- Extended by [0316](0316-a-quantity-keeps-the-unit-it-was-entered-in.md): a quantity cell it adds with `units` keeps its entered unit beside it
- Refines: [0007](0007-typed-table-per-type-entity-storage.md),
  [0137](0137-a-list-can-hold-rows-of-typed-fields.md),
  [0181](0181-check-a-proposed-plugin-against-existing-records.md),
  [0284](0284-run-inputs-say-what-each-record-is.md)

## Context

A complex's parts are one list of rows, declared once on `iki/core.Complex`
(ADR 0161), so a search for the complexes a molecule is part of reads one
table for every kind of complex. Two molecules that are complexes couldn't
use it:

- A conjugate needs, for each attachment, the site it's at and the atoms lost
  as it's joined (ADR 0182). A refinement could say which roles a row takes,
  but not add a cell to it (ADR 0164).
- A duplex is its sense and antisense strands, and the same two strands with
  their roles swapped is another duplex (ADR 0144): which strand guides the
  silencing is part of its design. A complex's rows are told apart by their
  part and copies only, not their role.

So both kept their parts in lists of their own (`carrier`, `attachments`,
`strands`), and "complexes containing this oligonucleotide" missed them.

Schema languages that let a subclass extend an inherited structure add slots
to it without changing the parent's: LinkML's `slot_usage` narrows a slot and
`attributes` add new ones to a class; XML Schema's complex types extend a base
type's content by adding elements after it. A subtype's records stay its
parent's.

## Decision

**A refinement of a list of rows takes three more parts**, beside `roles`
(ADR 0164) and the field-level ones (ADR 0283):

```yaml
extends: iki/core.Complex
refines:
  components:
    roles:
      carrier: { min: 1, max: 1, to: { part: [iki/antibody.Antibody, iki/protein.Protein] } }
      attachment: { min: 1, max: 64, to: { part: iki/small_molecule.Compound } }
    # Cells its rows add, declared as a row's are (ADR 0137).
    fields:
      site: { type: string, max_length: 200 }
      loss_formula: { type: string, format: atom_loss_formula, max_length: 200 }
    # Cells its rows' identity reads besides its parent's: an inherited one or an added one.
    identity: [role, site, loss_formula]
    # An inherited cell, narrowed as `refines` narrows a field.
    cells:
      copies: { default: null }
```

- `fields` declares cells its rows have and its parent's don't. A name its
  parent's rows have is refused (`refines-cell-redeclared`). An added cell holds a
  value, never a reference, a file or a person (`refines-cell-reference`): what a row
  refers to is in its declaring type's table, which Iki's graph, access checks,
  "used by" and searches by reference read for every subtype at once. A subtype
  narrows those with `cells` or a role's `to` instead.
- `identity` names cells its rows' identity reads as well as its parent's.
  Rows told apart by more cells are never fewer entries than before, so it
  only ever narrows: it can't drop a cell its parent's reads, and naming one
  again is refused (`refines-identity-repeated`). Only a list in an identity,
  its type's or an ancestor's, has one to add to
  (`refines-identity-not-identity`).
- `cells` narrows an inherited cell: `required`, `values`, `min`, `max`,
  `default` and `to`, each held to its parent's as a field's is. `default: null`
  gives its rows no default.

A subtype of a subtype refines again, and has every cell and identity cell its
parent's rows have.

**An added cell is in the subtype's own table.** ADR 0007 keeps each type's
fields in its own table, under its parent's. A subtype's added cells are in a
table of its own for the list, `<its table>__<list>` (or its entries' table,
for a registry list), with a row for each of its rows, keyed by the record
and position, beside the declaring type's rows. So:

- The inherited cells, the part among them, stay in the declaring type's
  table. "Complexes containing this molecule" is one query over that table
  for every type, whatever cells each adds.
- A record's rows are read and written whole: every cell, whichever table it's
  in, in one transaction.
- A record's history keeps its rows as objects of every cell (ADR 0137), in
  the declaring type's history, and exports, the API and run inputs give
  every cell. One record's rows read the same wherever they're read.
- The database holds an added cell's own checks in the subtype's table. A
  narrowed cell is held by the trigger ADR 0283 puts on the declaring table.

**An identity reads its record's type's rows.** The identity's hash is still
named for the type declaring it, so its subtypes share one namespace: a
protein complex and an antibody of the same chains are one entry (ADR 0161).
Its rows' cells are those of the record's own type: a subtype that adds none
has its parent's, and is found by them; one that adds cells has rows told
apart by more, so its entries are its own. A row is its part with every other
cell of its identity, so a part may be in two rows that differ in another of
them, such as one strand as both a duplex's sense and antisense. Rows equal
in every identity cell are still refused.

**An identity change is refused on a type that has entries, unless it's
migrated deliberately.** Before a deploy migrates anything, it compares each
type's effective identity, its fields and every rows' identity cells, with the
one its baseline recorded (ADR 0181). A type whose identity changed, and that
has registry entries, stops the deploy, naming the type, what changed and how
many entries: their hashes would no longer find them. A plugin migrates them
with `iki.RecomputeIdentities("<type>")` in one of its migrations, which
recomputes each entry's hash by the new identity in the migration's
transaction. If two entries would become one, it fails, naming both, for a
registrar to reconcile (ADR 0165), and the deploy changes nothing.

**What reads rows by role reads cells by role too.** A type's `roles`
(ADR 0284) may name a row cell as `<list>.<cell>`. Iki's composition reads a
complex's `atom_loss` role, the cell giving the atoms each copy of a part
loses as it's joined, by it.

## Consequences

- A conjugate's attachments and a duplex's strands are a complex's parts:
  one search, one graph edge and one composition for every complex (ADR 0326).
- A lab's type adds what it needs about each part, such as a bispecific's arm,
  without a list beside its parts.
- A row's cells are in up to one table for each type in its lineage that
  adds some. Reading a record's rows joins them, by record and position.
- A subtype that adds identity cells registers entries that its parent's
  other subtypes don't find. A protein complex of an siRNA's two strands
  isn't the duplex they make, since the duplex says which strand guides.
- An identity change on a deployment with entries needs a migration that
  says so, rather than happening as a side effect of an upgrade.

## Alternatives considered

- **Columns on the declaring type's row table.** One table, no join, but the
  declaring type's plugin (here, Iki core) would hold columns every other
  plugin declares, and a plugin can't migrate another's tables.
- **A list beside the parts for what a subtype adds.** That's what conjugates
  and duplexes had: "complexes containing X" missed them, and the two lists
  had to be kept in step.
- **Recompute changed identities on every deploy.** An upgrade could then merge
  or split a lab's entries without anyone deciding to.
