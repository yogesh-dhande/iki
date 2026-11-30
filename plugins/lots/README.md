# lots

A lot records material made or bought at one time for a project. A registry
entry identifies the shared design, such as a plasmid or a strain. Each lot
has its own label, measurements, evidence and QA disposition.
[ADR 0162](../../docs/adr/0162-a-lot-is-a-projects-record-of-an-entrys-material.md)

Every kind of lot extends one abstract type, `iki/lots.Lot`, so a search of it finds
them all. This plugin has that type and the generic lot, and each kind of lot is in the
plugin of what it's a lot of, so a lab installs only the kinds it keeps
([ADR 0317](../../docs/adr/0317-each-kind-of-lot-is-its-materials-plugins.md)):

| Type                         | HRID           | Lot of                                                    | Amount kept in                   | What's measured, and worked out                                                                                                                 |
| ---------------------------- | -------------- | --------------------------------------------------------- | -------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `iki/lots.GenericLot`        | `GLOT-000001`  | any entity                                                | mg, by mg/mL; mL; or whole items | Concentration and purity; kept by mass, by volume (a solvent or buffer) or as whole items (a 1 mg vial, a 384-well plate), as each lot says     |
| `iki/oligo.OligoLot`         | `OLOT-000001`  | `iki/oligo.Oligonucleotide`                               | nmol, by µM                      | Synthesis scale, purification, counterion, purity; yield in OD260 and nmol; mass by ESI-MS against the one its HELM gives                       |
| `iki/plasmid.PlasmidPrep`    | `PREP-000001`  | `iki/plasmid.Plasmid`                                     | µg, by ng/µL                     | Prep scale and method, kit, host strain; concentration from A260; A260/A280, A260/A230, supercoiled share, endotoxin; how it was verified       |
| `iki/protein.ProteinLot`     | `PLOT-000001`  | `iki/protein.Protein`, `iki/core.Complex`                 | mg, by mg/mL                     | Concentration from A280 and its sequence's ε280; purity and aggregates, with their methods; endotoxin; formulation                              |
| `iki/conjugate.ConjugateLot` | `CJLOT-000001` | `iki/conjugate.Conjugate`                                 | mg, by mg/mL                     | As a protein lot's, with its own measured ε280; DAR from its drug load distribution (HIC, LC-MS, reduced chains), unconjugated share, free drug |
| `iki/polymer.PolymerLot`     | `PYLOT-000001` | `iki/polymer.Polymer`                                     | mg                               | Mn, Mw, Mp, dispersity (Mw/Mn), how each was measured and against which standards                                                               |
| `iki/strains.StrainIsolate`  | `ISO-000001`   | `iki/strains.BaseStrain`, `iki/strains.TransformedStrain` | µL                               | Isolate label, transformation or parent stock, verification evidence                                                                            |

Each plugin's README says how its lots are recorded and what's worked out of them:
[oligonucleotides](../oligo/README.md#synthesis-lots),
[plasmid preps](../plasmid/README.md#verify-a-plasmid-prep),
[proteins and complexes](../protein/README.md#lots-of-proteins-and-complexes),
[conjugates](../conjugate/README.md#record-a-lot-and-its-drug-loading),
[polymers](../polymer/README.md#record-a-characterized-lot) and
[strain isolates](../strains/README.md#track-isolates-and-stocks).

### A lab's own methods

How a lot was made and measured comes from lists the lab curates itself (ADR 0270),
which every project in a registry picks from. Each starts with the common methods, and
a list's curators add the lab's own, relabel, reorder and archive them, each with a
reason:

| List                    | Used by                   | Starts with                                                                                    |
| ----------------------- | ------------------------- | ---------------------------------------------------------------------------------------------- |
| `iki/lots.PurityMethod` | Every lot's purity method | SEC-HPLC, CE-SDS, RP-HPLC, SDS-PAGE, IP-RP-HPLC, AEX-HPLC, CE, LC-MS, GC-FID, quantitative NMR |

The methods only one kind of lot uses are its plugin's lists, such as a protein lot's
`iki/protein.ProteinConcentrationMethod`, a plasmid prep's `iki/plasmid.PlasmidPrepMethod`
or a polymer lot's `iki/polymer.MolarMassMethod`.

Iki's own calculations run only for the methods they implement. A concentration
method's option says which, its **calculation**: A280 for a biologic lot, A260 for a
plasmid prep. A lab's own method can be one too, such as an A280 by variable path length
on its own SOP, and Iki works it out as any A280; one with no calculation, such as a BCA
assay, is entered as measured. A lot that names no method is worked out from its reading,
as by A280 or A260. Each molar mass method says which averages it gives, and a polymer
lot's Mn and Mw are each by one that gives it: an osmometry counts molecules, so it gives
Mn, not Mw.

## What every lot has

`iki/lots.Lot` (abstract) gives every kind:

- **Where it came from:** its lot number (its supplier's, or the lab's own),
  whether it was made or bought, its supplier (one of the registry's
  `iki/inventory.Supplier`, so a search by supplier finds every kind of lot)
  and catalogue number, who made it, when it was made and received, and when it's retested and expires,
  with its storage conditions, and who's responsible for it, such as whoever
  ordered a bought lot. Its expiry is after it was made, and its retest date
  by its expiry: the type's rules keep both at every save.
- **Its certificates of analysis**, as files (PDF, PNG, JPEG or CSV, up to 20
  of 50 MiB each): its supplier's, and the reports they cite. A certificate
  issued for it in Iki, such as by `iki/qc_release`, needs no file: it's an
  **Issued certificate of analysis** (`IssuedCertificate`), which names the lot
  and the lot's revision it states. QA releases the lot on it, and QA's signature
  names it at its signed revision
  ([ADR 0333](../../docs/adr/0333-a-signed-state-names-the-records-it-is-set-on.md)).
- **How much of it is left** (ADR 0139): each kind keeps its amount in the
  unit it's made and used in, so an oligonucleotide lot's is in nmol and a
  protein lot's in mg. Where a concentration is recorded, it can be drawn by
  volume. For example, 50 µL of a 100 µM oligonucleotide lot is 5 nmol, 2 µg of a
  420 ng/µL plasmid prep is 4.76 µL. Every draw, transfer and split is a
  movement of its ledger. A draw records its purpose (routine use or QA
  sampling), who took the material and why. Routine use is the default.
  Taking a QA sample also requires Lot QA (`iki/lots.qa`) in the project
  that owns the lot. A transfer into a lot pools its concentration (ADR 0157).
  A molecular lot's `amount.material` identifies its registered molecule.
  A strain isolate's material is the isolate record itself. A transfer into
  either requires its particular material. A released lot
  takes only released material, whatever its concentration.
- **Its disposition**, which QA sets (the plugin's `iki/lots.qa` role, Lot QA),
  or, for material the lab uses without a QA release, a stock keeper
  (`iki/lots.stock_keeper`):

  | State          | Locks it | Holds its amount | Signed                        | Set                                                                                                                                                                                                                                                                                                                                                                                                     |
  | -------------- | -------- | ---------------- | ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | Quarantined    |          |                  |                               | Where every lot starts, as GMP keeps material until it's tested and released (21 CFR 211.84). It can be drawn from, to be tested. Set again from Released, Available or Due for retest, with a reason, to correct it.                                                                                                                                                                                   |
  | Released       | ✓        |                  | QA release (approval)         | From Quarantined or Due for retest, on a certificate of analysis (a file, or one issued for it in Iki and finally signed, which QA's signature names), saying whether it was made or bought, and for one made in the lab who made it; by someone in QA other than who made it or recorded it, signing in again (21 CFR Part 11), in Iki itself rather than through an agent. Not while a rule holds it. |
  | Available      |          |                  |                               | Set by a stock keeper, from Quarantined. In use under the lab's own procedure, with no QA release or certificate, as for research material and consumables. It isn't Released: its values stay editable, and a released lot takes none of it.                                                                                                                                                           |
  | Due for retest |          |                  |                               | Set by QA once its retest date has come, from Released or Available. Only QA sampling, until QA releases it again on its retest or it expires.                                                                                                                                                                                                                                                          |
  | Rejected       | ✓        | ✓                | QA rejection (responsibility) | With a reason. Kept, with its records, but not used.                                                                                                                                                                                                                                                                                                                                                    |
  | Expired        | ✓        | ✓                |                               | By QA or a stock keeper, once its expiry date has come, or its retest date where the lab expires it then rather than marking it Due for retest.                                                                                                                                                                                                                                                         |

  For a lot made in the lab, the QA signer must also be independent of
  anyone who edited its record since it last entered Quarantined or Due for
  retest. Whoever made it and whoever's responsible for it hear when it's
  released or made available. They, and the project's stock keepers, hear
  when it's put on hold or rejected, which they can't turn off. The states
  are the abstract type's, and hold the amount of every kind, each in its
  own unit (ADR 0162).

- **Its hold**, apart from its disposition (ADR 0321). A stock keeper or Lot QA puts a
  lot on hold while something is looked into, saying why, such as "OOS-2026-017: assay
  91.2 % against 95.0–105.0 %; investigation open." Nothing is drawn, transferred or
  split from a held lot, or from a tube of it, until the hold is lifted, and the
  refusal gives the reason. The lot keeps its disposition: a released lot under
  investigation is still released, and QA can reject it while it's held. Lot QA's
  hold is lifted only by Lot QA; a stock keeper's, such as one for a shipment that
  arrived warm, by a stock keeper or Lot QA, each saying why. Its page shows who held
  it, as which role and when.

  Which route a project's lots take is who holds which role there (ADR 0242).
  A GMP or GxP project leaves Stock keeper unassigned. Then only Lot QA's
  signed release makes a lot usable, exactly as before. A research project
  assigns Stock keeper and needs no Lot QA. A project can have both, for
  example to release purchased critical reagents while consumables are
  only made available. A lot's page and its exports always show which it is.

  Where a project has both, a lot can need Lot QA's signed release whoever
  else holds a role. A lot records **Needs a QA release** when it's
  recorded: a reagent lot takes it from its stock item, and a lot made in
  the lab takes it from its maker, unset by default. While a lot needs one,
  a stock keeper can't make it available and is told why. Its **QA release
  requirement** starts As recorded, and only Lot QA changes it, to Required
  or Not required, saying why; its history keeps each change. Requiring it
  of an Available lot leaves it in use until QA puts it on hold.

  A lot's page also shows when its dates restrict use. Starting on the
  retest date, only a QA sampling draw is allowed, even for a released lot.
  Starting on the expiry date, all draws, transfers out and splits are
  blocked, including QA samples. The date check applies immediately, even
  before QA changes the disposition.

## A kind of lot of your own

A plugin adds a kind of lot by extending `iki/lots.Lot`, or
`iki/protein.BiologicLot` for a protein's, with a reference to what it's a lot
of, its own amount, and its measurements. A kind of lot belongs in the plugin of
what it's a lot of, as Iki's own do (ADR 0317). Name the registered entity reference
as `material` if lots of the same entity may be pooled. Use `material: id`
when each physical lot must keep its own identity in the ledger. The plugin
depends on `iki/lots`. Its
lots have the same disposition, certificates and QA, and a search of
`iki/lots.Lot` finds them. The immutable `ConjugateLot.conjugate` points to
the registered conjugate. Its lot keeps the distribution measured on the
physical sample. The immutable `PolymerLot.polymer` points to the registered
polymer design. Each batch records its own Mn, Mw and measurement methods.
Two batches of the same polymer can therefore have different distributions
and dispersities. The deployment checks existing lot references when
upgrading (ADR 0136).

## Licences

The plugin is Apache-2.0. It has no scripts.
