# 0317. Each kind of lot is its material's plugin's

- Status: Accepted
- Date: 2026-11-29
- Reverses: the dependency direction of [0162](0162-a-lot-is-a-projects-record-of-an-entrys-material.md)
  ("Lots depend on their material types"); the rest of 0162 holds
- Amends: [0221](0221-strain-isolates-and-their-glycerol-stocks.md) (isolates and
  glycerol stocks are `iki/strains`'), [0240](0240-a-project-chooses-its-release-stability-and-verification-review.md)
  (the plasmid prep verification starter is `iki/plasmid`'s)

## Context

ADR 0162 made one abstract `Lot`, so that one disposition, one Lot QA role, one set of
certificates and one search cover every lot. It put every kind of lot in `iki/lots`
too: oligonucleotide lots, plasmid preps and their verifications, protein, complex and
conjugate lots, polymer lots, strain isolates and their glycerol stocks. So `iki/lots`
depended on seven plugins directly and ten through them.

A lab that wants a generic lot, or only Lot QA's release for its reagents, installs
antibodies, plasmids, strains, conjugates and the rest. Every plugin that refers to a
lot (`iki/samples`, `iki/reagents`, `iki/stability`, `iki/qc_release`) needs 11 to 14
plugins. And a new kind of material couldn't have a lot without a change to
`iki/lots`, while a lab's own plugin can (ADR 0162's "a lab can extend `Lot`").

The primitive and the domains were the wrong way round. The primitive was `Lot`, its
disposition and Lot QA. The domains were what a lot is of, and how it's measured. The
precedent is a domain depending on its primitives, as every Iki plugin depends on core
and none of core on a plugin. In Benchling, too, inventory is one model that each
registry schema's batches use.

## Decision

**`iki/lots` is the lot, and a kind of lot is its material plugin's.**

- `iki/lots` keeps `Lot` (abstract), `GenericLot`, the purity methods every kind
  uses (`PurityMethod`), and its roles, Lot QA (`qa`) and `stock_keeper`. It depends
  only on `iki/inventory`, for its suppliers.
- Each kind of lot moves to the plugin of what it's a lot of, with the lab lists, the
  calculation and the tests only it uses:

| Was                                    | Is                                        | HRID  |
| -------------------------------------- | ----------------------------------------- | ----- |
| `iki/lots.OligoLot`                    | `iki/oligo.OligoLot`                      | OLOT  |
| `iki/lots.OligoPurification`           | `iki/oligo.OligoPurification`             |       |
| `iki/lots.OligoCounterion`             | `iki/oligo.OligoCounterion`               |       |
| `iki/lots.compute_oligo_lot`           | `iki/oligo.compute_oligo_lot`             |       |
| `iki/lots.BiologicLot`                 | `iki/protein.BiologicLot`                 |       |
| `iki/lots.ProteinLot`                  | `iki/protein.ProteinLot`                  | PLOT  |
| `iki/lots.ProteinConcentrationMethod`  | `iki/protein.ProteinConcentrationMethod`  |       |
| `iki/lots.AggregatesMethod`            | `iki/protein.AggregatesMethod`            |       |
| `iki/lots.compute_protein_lot`         | `iki/protein.compute_protein_lot`         |       |
| `iki/lots.ConjugateLot`                | `iki/conjugate.ConjugateLot`              | CJLOT |
| `iki/lots.compute_conjugate_lot`       | `iki/conjugate.compute_conjugate_lot`     |       |
| `iki/lots.PolymerLot`                  | `iki/polymer.PolymerLot`                  | PYLOT |
| `iki/lots.MolarMassMethod`             | `iki/polymer.MolarMassMethod`             |       |
| `iki/lots.SECCalibrationStandard`      | `iki/polymer.SECCalibrationStandard`      |       |
| `iki/lots.PlasmidPrep`                 | `iki/plasmid.PlasmidPrep`                 | PREP  |
| `iki/lots.PlasmidVerification`         | `iki/plasmid.PlasmidVerification`         | VER   |
| `iki/lots.DNAConcentrationMethod`      | `iki/plasmid.DNAConcentrationMethod`      |       |
| `iki/lots.PlasmidPrepMethod`           | `iki/plasmid.PlasmidPrepMethod`           |       |
| `iki/lots.PlasmidVerificationMethod`   | `iki/plasmid.PlasmidVerificationMethod`   |       |
| `iki/lots.compute_plasmid_prep`        | `iki/plasmid.compute_plasmid_prep`        |       |
| `iki/lots.record_plasmid_verification` | `iki/plasmid.record_plasmid_verification` |       |
| `iki/lots.prep_verifications`          | `iki/plasmid.prep_verifications`          |       |
| `iki/lots.verification_analyst`        | `iki/plasmid.verification_analyst`        |       |
| `iki/lots.verification_reviewer`       | `iki/plasmid.verification_reviewer`       |       |
| `iki/lots.verification_flow` (setting) | `iki/plasmid.verification_flow`           |       |
| `iki/lots.StrainIsolate`               | `iki/strains.StrainIsolate`               | ISO   |
| `iki/lots.GlycerolStock`               | `iki/strains.GlycerolStock`               | GST   |

Each keeps its HRID prefix, its fields and its schema version. Its table is its new
plugin's (`iki__oligo_oligolot`).

- Each material plugin depends on `iki/lots`: oligo, protein, conjugate, polymer,
  plasmid and strains. A kind of lot's disposition, hold (ADR 0321), certificates and
  draws are still `Lot`'s, and Lot QA (`iki/lots.qa`) still releases every lot and a plasmid
  verification. A search of `iki/lots.Lot` still finds every kind.
- **A prep's host strain is `iki/strains`'.** `iki/strains` depends on `iki/plasmid`,
  for a transformed strain's plasmids, so a prep in `iki/plasmid` can't name a strain
  type. `iki/strains` adds `host_strain` to `iki/plasmid.PlasmidPrep` with an extension
  (ADR 0032's `EntityTypeExtension`). Where strains are registered, a prep names the
  one it was grown in, as before. Without strains, a prep has no such field.
- **The plasmid prep verification starter is `iki/plasmid`'s.** It keeps its ID and
  flows. Its roles are `iki/plasmid.verification_analyst` and
  `iki/plasmid.verification_reviewer`, with Lot QA. A starter can name a role of a
  plugin its own depends on, as this one names `iki/lots.qa`, so the lab assigns one
  QA for a prep and for its verification.
- **A calculation runs in its plugin's environment.** `compute_oligo_lot` runs in
  `oligo-tools`, `compute_protein_lot` in `protein-tools`, and so on. `lot-tools` is
  gone. What every lot calculation shares is in `scripts/lot.py`: one lot's run, its
  changes and messages, and a value that follows its reading. Each of the four plugins
  that work out lots has its own copy, and a test checks they're the same. That's
  ADR 0272's precedent for the atomic weights table, as each plugin runs on its own.

## Consequences

- `iki/lots` needs `iki/inventory` and core. `iki/samples`, `iki/reagents`,
  `iki/stability` and `iki/qc_release` no longer bring every material plugin.
- A material plugin brings `iki/lots` and `iki/inventory`. A lab that registers
  oligonucleotides gets their synthesis lots, as it gets their HELM. The lot is what
  the lab keeps of what it registers.
- A new kind of material gets its lot in its own plugin, as a lab's own does.
- Type names, tables and HRID prefixes freeze at M1. Before M1, these are renames
  with no compatibility shims or redirects.
- `iki/lots.PurityMethod` stays a single list, and the oligo, protein and generic lots
  all refer to it. A lab's purity methods are one list, whatever is purified.
