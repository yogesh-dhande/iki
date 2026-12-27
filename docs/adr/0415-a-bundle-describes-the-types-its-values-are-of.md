# 0415. A bundle describes the types its values are of

- Status: Accepted
- Date: 2026-12-26
- Amends: [0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)
  (a member describing the bundle's types, and a step reading values by it
  in checking a bundle without Iki),
  [0148](0148-a-signature-reads-its-record-through-what-migrations-did-since.md)
  (a signature's content names each unit by its path) and
  [0378](0378-a-whole-project-moves-in-its-bundle-with-its-history.md)
  (`procedures.ndjson` carries a plugin's definitions to be read)
- Builds on [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md),
  [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md),
  [0137](0137-a-list-can-hold-rows-of-typed-fields.md) and
  [0316](0316-a-quantity-keeps-the-unit-it-was-entered-in.md)

## Context

A bundle is a record kept for years. An auditor may read one long after the
deployment that wrote it, and the plugin repository its types came from,
are gone (ADR 0397). Its history keeps each value as the database does: a
quantity as a number in its canonical unit, an enum or a state by its code,
a reference or a file by its ID. Those read as what they mean only beside
the declarations that gave them meaning.

A quantity can sit in a list of rows (ADR 0137), as a plate's well
assignments keep each well's concentration in mol/L and a structure keeps
each method's resolution in ångström. A unit has to be named wherever a
measured value is, at any depth, and the same way in each place that names
one: the bundle, the signed content and the import's comparison.

A plugin's compiled `manifest.json` describes everything, but it isn't
bounded by what a bundle holds: the core plugin's alone is close to 1 MB,
and much of it is about actions, components and setup, not values.

## Decision

**A quantity's unit is named by its path.** A field's path is its name,
then `[]` for a list's items, then `.` and a cell's name for a list of rows'
cell: `concentration`, `masses[]`, `assignments[].concentration`. One
traversal of a type's declarations (`iki_spec.model.field_paths`) gives each
path, and every quantity's unit by its path (`quantity_units`). Each place
that names a unit uses it:

- each plugin's `types` and `extensions` in `bundle.json`;
- a signature's content, `iki/signed-content/v3`, whose `units` keep each
  measured path whose field holds a value. A migration's conversion of a
  list of quantities converts its `name[]`, and a rename renames every
  path in the field;
- an import, which compares the bundle's units with its own path by path,
  both ways, and refuses a difference: the values would be read wrong;
- the inspection copy, which shows a row's quantity with its unit.

`iki/signed-content/v3` and `bundle/v2` change in place: neither has been
released.

**A bundle describes its types.** `types.ndjson` follows `bundle.json.sig`,
first among the members every bundle has, an inspection pack's included. It
has one line for each type the bundle's records and registry entries are
of, from the exporting deployment's compiled declarations of that type:

- each table its records' history names (`table` in the history lines),
  with every field the table has had, removed ones included;
- for each field, by its path: its kind and label; a quantity's unit, the
  units it may be entered in and its display unit; a reference's targets; a
  file's media types; an enum's codes, each with its label; a state field's
  initial state and its states, each with who may set it, the signatures and
  reason it needs, whether it locks the record, and where an edit or a
  correction returns a record; a `json` field's JSON Schema; and a computed
  field's expression.

What's at its default is left out, as in every stored declaration
(ADR 0413). A line holds one type's fields, so it's bounded by the type, not
by its plugin, and well within the reader's 64 MiB line limit. The member's
name, and `bundle.json`'s entry for it, are fixed.

These declarations describe every revision a bundle holds: plugins'
migrations rewrite kept history into a type's current names and units
(ADR 0148), and a removed field stays declared, with its history. So a
bundle needs one description per type, not one per revision.

**Review procedures go with their definitions.** Each line of
`procedures.ndjson` carries the version's definition, whose SHA-256 is its
`digest`, a plugin's as well as one composed in the app. A plugin's is there
to be read: an import checks it matches its digest, and installs only
app-composed versions. A plugin installs its own, as it installs its types,
and no plugin logic comes from a bundle.

**An import needs each type at its own schema version.** A bundle stays
readable and verifiable for as long as it's kept; importing it needs each
of its types at the same schema version where it's imported. Importing runs
no plugin migrations. Where the target's version is later, the import says
to upgrade the deployment the bundle is from to the target's release of the
plugin, then export the bundle again. Where it's earlier, it says to deploy
the bundle's release first.

**Checking a bundle without Iki** gains a step, after those ADR 0397 lists:

5. Read a record's values by its type's line in `types.ndjson`. Find each
   value's field by its table and its name; a list's items by `name[]`; a
   row's cell by `name[].cell`. Its `label` names it, its `unit` says what a
   number is in, and an enum's or a state's code reads as its `label`.

`declarations.shown` in Iki's server does that step, with no Django, so
`iki` and an auditor's own script read a record the same way.

## Consequences

- A bundle reads as what it means from its own bytes: field labels, units at
  every depth, codes and states, without the plugin that declared them.
- The signature still covers every byte: `types.ndjson` is listed in
  `bundle.json` with its SHA-256 and size, as every NDJSON member is.
- A signed row's units are signed. A quantity moved into or out of a list of
  rows, or given another unit, changes the signed content's `units`, which
  its record check reports.
- A bundle grows by a line per type, a few kilobytes each, and its plugin
  procedures' definitions, a few kilobytes each.
- An auditor needs no plugin source, but a plugin's behaviour, such as what
  its actions compute, stays with its release. The bundle says what values
  are, not how a plugin would act on them.
- Bundles written before this change don't read: pre-release formats change
  in place, with no reader kept for an earlier form (ADR 0096).

## Alternatives considered

- **Carry each plugin's compiled `manifest.json`.** It describes everything,
  but it's a plugin's whole declaration, near 1 MB for the core, mostly
  about what isn't a value. It isn't bounded by what the bundle holds.
- **A description per revision, by deploy epoch.** Migrations rewrite kept
  history into the current declarations, so one description per type
  describes every revision.
- **Importing an older schema version by running the plugin's migrations
  over the bundle.** A second path for migrations to keep working, tested
  and documented, for a case the source's own upgrade already covers.
- **Key a list of quantities by its field's name.** It reads shorter, but
  then a list's unit and a row's cell's are named two ways. One path syntax
  covers every depth.
