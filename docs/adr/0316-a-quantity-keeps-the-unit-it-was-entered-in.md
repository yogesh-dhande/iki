# 0316. A quantity keeps the unit it was entered in

- Status: Accepted
- Date: 2026-11-28
- Extends: [0007](0007-typed-table-per-type-entity-storage.md) (a quantity is stored in one
  canonical unit: the unit it was entered in is kept beside it, in its own column),
  [0032](0032-plugin-manifest-spec-v1.md) (a quantity's `units`, and `format: ucum` for
  fields whose values are units), [0314](0314-a-capability-makes-the-fields-it-needs.md)
  (the entered unit is a field Iki makes), [0325](0325-a-subtype-adds-cells-to-the-rows-it-inherits.md)
  (a cell a subtype adds keeps its entered unit too)
- Amends: [0138](0138-an-identity-reads-sequences-and-sets-of-parts-as-what-they-are.md)
  (a row's identity doesn't read the unit its values were entered in)
- Follows: [0243](0243-a-stability-protocol-plans-its-own-pulls.md) and
  [0315](0315-a-records-ledger-unit-can-be-its-own.md) (an amount of mixed kinds is a number
  and a field naming its unit)
- Resolves: the core change [0248](0248-a-dose-response-fit-is-a-named-versioned-method.md)
  named (a unit vocabulary for doses), for molar doses

## Context

ADR 0007 stores a quantity in its field's one canonical UCUM unit, so that a search, a sort
and a rule compare like with like. A person can enter `2.5 umol/L` in a field kept in
`mol/L`, but the record then holds `2.5e-6` and nothing else. The unit they entered is
gone, so the record reads back as `0.0000025 mol/L`, or in whatever unit the page picks.
A signed record shows the number but not the unit it was signed in.

Plugins avoided that by keeping a float and an enum of units beside it:

- Plate assays: a plate's assignments, each well's concentration and each fitted result
  keep `concentration` and `concentration_unit` (nM, uM, mM, M). A search for results
  below 1 µM compares `0.5` (µM) with `800` (nM) as numbers and gets them wrong, and
  `qc_release` refuses a result whose unit isn't the one its specification names, even
  when the two values are the same concentration.
- Stability pulls and studies plan an amount in uL, mL, ug or mg (ADR 0243). Reagent stock
  items and lots, and generic lots, keep their stock in mg, mL or a count (ADR 0315).
  These units are of different kinds: a volume or a mass. They can't have one canonical
  unit, and that's right: a number with a field naming its unit is the honest shape.
  But the field's values are names to the validator, so nothing checks they are units.
  Enum values can't contain `/`, so `ug/mL` can't be one (ADR 0248's point).

Benchling's unit-aware fields and LabWare's result units do the same: the value is kept
in a canonical unit for comparison, and the unit it was reported in is kept as entered.

## Decision

**A quantity can list the units it's entered in.**

```yaml
concentration:
  type: quantity
  unit: mol/L # stored, searched, sorted and checked in it
  units: [nmol/L, umol/L, mmol/L, mol/L]
```

- Each of `units` measures what `unit` does (`quantity-units`), and `units` lists `unit`
  itself, since a value given as a bare number is in it.
- A value is given as `{"value": 2.5, "unit": "umol/L"}`, in one of `units`, or as a bare
  number in `unit`. Another unit, even one of the same kind, is refused, saying which
  units it takes.
- The number is stored in `unit`, as before. A search, a sort, a rule, CEL and an action
  read it there, so `concentration < 1e-6` finds every result below 1 µM, whatever it was
  entered in.
- A list's items can't have `units`: a list of rows keeps each row's unit. Neither can a
  quantity worked out by an expression (it has no entered unit), nor one with
  `display_unit` (each value is shown in the unit it was entered in).

**Iki adds the field that keeps the entered unit** (ADR 0314's pattern): `<field>_unit`,
such as `concentration_unit`. It's an enum of the quantity's `units`, with
`format: ucum`, `made_by: quantity.units`, computed, and as immutable as its quantity.
Because it's an ordinary column of the type's table, or of the row, everything that reads
values reads it. That covers history, revisions, pages of records, sheets, exports,
bundles, preflight and signatures. A display title and a notification that name the quantity say it in
the unit it was entered in, and the type's JSON schema lists `x-iki-units` and the field
that keeps the entered unit.

- The server sets it from the value given, at create, at an edit, in a bulk import, on a
  registry fact and on a list option. It's never given on its own; given so, it's refused
  with a message to give the quantity as `{"value": …, "unit": …}`.
- When adding to a list, a client or action may return each saved row as read,
  including the canonical number and its entered-unit cell. Iki checks the complete
  row against the stored cells under lock, once per copy. A new or changed row
  supplies the unit with its quantity.
- Entering the same concentration in another unit is a change: once someone enters
  `2500 nmol/L` where it said `2.5 umol/L`, the record says `2500 nmol/L`.
- A row's quantity with `units` gets its cell the same way, in the rows a type declares
  and in the cells a subtype adds to the rows it inherits (ADR 0325). A subtype can't
  narrow an inherited entered-unit cell (`refines-made-cell`): it takes its quantity's
  `units`.
- An entered unit isn't part of what a row is. A row's identity that doesn't name its
  cells reads every cell but these, and one that names one is refused
  (`identity-entered-unit`): `1 mL` and `1000 uL` are the same row.
- A type that declares a field of that name is refused (`made-field-declared`). A declared
  name can't contain `__`, which is Django's lookup separator, so the field Iki adds is
  named with one underscore, like every other field.
- The API returns the quantity's number in `unit`, as before, and the field beside it. The
  web shows the value in its entered unit (`2.5 µmol/L`) and offers `units` when it's
  entered. A spreadsheet's column for the quantity takes any of them, and an export has
  both columns.
- Narrowing `units` in an upgrade narrows the enum, so preflight reports each record that
  holds a unit no longer listed, as it does for any enum.

**A signature covers the entered unit.** A signature's content (`proof.content`) is every
field the record has, computed ones included, from its history, with each quantity's
canonical unit. The entered unit is one of those fields, so a signed revision reads back
`2.5 umol/L`, and changing only the unit changes the digest. No change to the content
format was needed.

**A field whose values are units says so: `format: ucum`.**

- On an enum, each value is a UCUM code, checked against UCUM's table, and may contain `/`,
  `.`, brackets and annotations (`ug/mL`, `[IU]/mL`, `{vial}`). On a string, any UCUM unit.
- A ledger kept in a unit the record fixes (`amount.unit: { field }`, ADR 0315), a draw
  target's planned-amount unit (ADR 0243) and a stock catalogue's stock unit name an enum
  with `format: ucum`. An enum without it is refused there.
- The web shows such a field's values as units (`µL`, `µg/mL`).

**Plugins.**

- `iki/plate_assays`: a plate's assignment concentration, each well's concentration and a
  result's endpoint and confidence limits are quantities in `mol/L`, entered in nmol/L,
  umol/L, mmol/L or mol/L. The made fields are `concentration_unit` (on the plate rows and
  wells, the same name as before) and `endpoint_value_unit`, `ci_low_unit` and
  `ci_high_unit` on a result. The dilution action's unit parameter names those UCUM codes.
  The fit converts every dose to the unit the series' first well was entered in, so a
  series entered in mixed units fits as one, and its endpoint is shown in that unit.
- `iki/qc_release` matches a result's endpoint with its specification by concentration in
  mol/L, so a result entered in nmol/L meets a limit written in µmol/L.
- `iki/stability`, `iki/reagents` and `iki/lots` mark their unit enums `format: ucum`. A
  planned amount in uL or ug, or stock in mg, mL or a count, stays a number and a unit
  field, because the units are of different kinds.

**What stays out.**

- **Doses in mass concentration** (ng/mL, µg/mL) aren't fitted. A dose-response fit
  needs every dose of a series in one kind of concentration, and a plate's doses are molar.
  The later path is for a plate type to choose its kind of concentration with a unit field
  (`format: ucum`) fixed when the plate is made, molar or mass. The plate's quantities
  would then be kept in that kind's unit, and the fit would record which kind its endpoint
  is in. That needs a quantity whose canonical unit is the record's own, as ADR 0315 gave
  a ledger. It's a plate-assays change on top of this one, not a core change.
- **A QC test's reporting unit** (`iki/qc`'s `unit`, such as `% NaCl, dried basis`) stays
  text. It's how a specification states a result, basis included, and isn't always a
  UCUM unit. Acceptance limits are compared with results as written in that unit.

## Consequences

- A quantity entered in a unit of the lab's choosing reads back in that unit, in its page,
  its history and what was signed, and is still compared, searched and sorted as one kind
  of value.
- Plugins drop float-and-enum pairs where the units are of one kind. Where they're of
  different kinds, the unit field is checked as units.
- The name `<quantity>_unit` is taken for each quantity with `units`.
