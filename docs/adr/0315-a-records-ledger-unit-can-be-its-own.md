# 0315. A record's ledger unit can be its own

- Status: Accepted
- Date: 2026-11-28
- Reverses in part: [0139](0139-a-records-amount-is-a-ledger-of-what-moved.md) (one unit
  per type: a type may keep each record's ledger in a unit the record fixes),
  [0242](0242-a-lot-is-made-available-without-qa-release-where-the-lab-has-none.md)
  (separate generic lots by mass, volume and count)
- Amends: [0190](0190-receive-packs-into-storage-and-count-what-remains.md) (one reagent
  stock lot type, in its item's stock unit)
- Follows: [0243](0243-a-stability-protocol-plans-its-own-pulls.md) (a planned draw's unit
  held in a field)

## Context

ADR 0139 gave each type one ledger unit, so that every record of the type adds up in the
same unit. ADR 0139 needed one unit for each ledger, and each record has its own ledger.
Tying the unit to the type instead made types out of units:

- `iki/lots` has GenericLot (mg), GenericVolumeLot (mL) and GenericCountLot (whole items).
  Apart from their names, prefixes and one field, they're the same type (ADR 0242).
- `iki/reagents` has MassStockLot, VolumeStockLot and CountStockLot. They're the same file
  apart from the unit and a rule that the unit matches the catalogue item's
  `stock_unit`. Receiving a delivery picks the type by looking up the unit
  (`LOT_TYPES`), and both receiving actions declare all three types as creates.

A lab that buys a reagent by the vial and another by the millilitre has one kind of
thing, a lot of a catalogue item. A search for "lots of this item" or a report on stock
shouldn't have to know there are three types. The ledger tables already keep the unit on
each balance and each movement. Only the declaration and the code that reads it assume
one unit per type.

ADR 0243 is the precedent: a stability pull's planned amount is a float whose UCUM unit
another field names. LabWare and Benchling's inventory follow the same pattern, with a
container's unit chosen as it is registered and kept from then on.

## Decision

**`amount.unit` is a UCUM unit, or `{ field: name }`.** With a field, each record's ledger
is kept in the unit that field gives it:

```yaml
amount:
  unit: { field: unit } # each lot's own: mg, mL or a count
  concentration: concentration
  material: of
fields:
  unit: { type: enum, values: [mg, mL, "1"], required: true, immutable: true }
```

- The field is a required, immutable enum of the type's own lineage. Each value is a UCUM
  unit that adds up (a volume, a mass, an amount of substance or a count), and each is
  checked as a fixed `unit` is (`amount-unit-field`, `amount-unit`). Because it's
  immutable, a record's ledger never changes unit. Its movements and balance are in the
  unit it was created with. Enum values are plain codes (mg, mL, uL, nmol, 1), so a unit
  with an annotation or a slash can't be one yet; a field that holds any UCUM unit is
  for ADR 0316.
- **A count is whole.** A ledger kept in a count (`"1"`, `{vial}`, `10*3`) takes only
  whole numbers, whatever unit a quantity is asked in. That's all `whole_units` ever said,
  so `whole_units` is gone. UCUM also makes the mole a plain number (6.02214076×10²³), so a
  count is a plain number whose factor is a power of ten: `nmol` is never whole.
- `concentration` must convert for each mass or volume among the values. A count it
  doesn't convert, such as whole vials at a concentration in mg/mL, is drawn in its own
  unit. `display_unit` needs one fixed unit, so it isn't allowed with a field
  (`amount-unit`).
- An aliquot type's unit measures what each of its source's units measures, as before
  (`amount-aliquots`).
- A stock catalogue's lot keeps its ledger in its item's stock unit. The lot type's unit
  values are some of the item's (`stock-catalogue-lot`), and each lot's unit is its
  item's, checked as it's received.

The server takes a record's unit from its values when its type names a field. The API
describes the type's amount with either `unit` or `unit_field`, and the web takes a
record's unit from its own balance.

**The six lot types are two.**

- GenericLot keeps any of mg, mL and whole items, under its prefix `GLOT`. A count lot's
  "each is a" (`item`) is one of its optional fields.
- The reagents plugin's StockLot is now concrete, with the prefix `RSL`. Its unit is its
  item's stock unit, and it's received as one type.
- GenericVolumeLot, GenericCountLot, MassStockLot, VolumeStockLot and CountStockLot are
  gone, and so are the prefixes `GVLOT`, `GCLOT`, `RMG`, `RML` and `RUC`. Before M1 no
  deployment has records under them, so there is nothing to reserve them for.

## Consequences

- A lot of a catalogue item is one type, whatever it's counted in. Stock, search,
  receiving and the request and stability plugins that draw from lots name one type.
- Labs get the unit they buy in without a plugin author adding a type for it.
- Records of one type can't be summed across units. This was already so across a lot's
  subtypes (ADR 0162). A type's stock is reported per unit, as the reagents plugin's
  stock view already does.

## Alternatives considered

- **Keep a type per unit.** Every new unit, such as a box or a kit, would be another type,
  prefix, table and create in each action.
- **A free-text unit field.** An enum makes the plugin author choose the units its ledger
  adds up in, and lets the validator check each one. A string field would admit units the
  lab can't convert between.
- **Convert every record to one canonical unit of the type.** A count and a mass don't
  convert, and a lab reads its ledger in the unit it bought in.
