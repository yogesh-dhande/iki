# 0326. Conjugates and duplexes are complexes

- Status: Accepted
- Date: 2026-11-28
- Extends: [0325](0325-a-subtype-adds-cells-to-the-rows-it-inherits.md)
- Amends: [0182](0182-a-conjugate-is-its-carrier-and-attachments.md) (where a conjugate's
  carrier, attachments and composition are), [0161](0161-a-complex-is-its-parts-and-their-copies.md)
  (a part's copies may be empty), [0144](0144-canonical-helm-is-an-identity.md) (a duplex's
  strands)

## Context

`iki/core.Complex` is molecules held together as one, by their parts and copies
(ADR 0161), and "complexes containing this molecule" searches its parts. Two
first-party molecules made of others kept their parts apart from it:

- `iki/oligo.Duplex`, an siRNA's sense and antisense strands, in a list of its own,
  `strands`, with its own formula and molecular weight from `analyse_duplex`.
- `iki/conjugate.Conjugate`, a carrier in a one-row list, `carrier`, beside its
  `attachments`, with its own composition action. Its class (an ADC, an oligo
  conjugate, a PEGylated protein) was a cell of the carrier's row, and part of its
  identity.

So a search for the conjugates an antibody is the carrier of, or the duplexes a strand
is in, read three tables in three shapes; the biologics MS plugin unwrapped the carrier's
list to find the antibody; and three actions computed formulas and masses in two ways,
one with RDKit's isotope masses and one with AME2020's.

## Decision

**A duplex and a conjugate extend `iki/core.Complex`.** Their parts are its
`components`, each with the cells ADR 0325 lets a subtype add:

| Type                            | Roles                                                                                        | Cells it adds                       | Identity of its rows                              |
| ------------------------------- | -------------------------------------------------------------------------------------------- | ----------------------------------- | ------------------------------------------------- |
| `iki/oligo.Duplex` (DUP)        | `sense`, `antisense`: one each, an oligonucleotide                                           | none                                | part, copies, role                                |
| `iki/conjugate.Conjugate` (CJG) | `carrier`: one antibody, protein, oligonucleotide or duplex; `attachment`: 1 to 64 compounds | `site`, `loss_formula`, `peg_grade` | part, copies, role, site, loss_formula, peg_grade |

- A duplex's strands in swapped roles are another duplex, as before (ADR 0144). A
  self-complementary strand is both rows.
- A conjugate is one carrier and its set of attachments (ADR 0182): the carrier is
  the one row in the `carrier` role, whose targets the role narrows (ADR 0164). A rule
  holds the carrier to one copy, no site or grade, and its atoms lost `none`, since an
  attachment's loss is both reactants' (so an empty loss always means unknown), and
  gives each attachment its site.
- **A conjugate's class is worked out, not its identity.** The same antibody with the
  same payload at the same sites is one molecule, whatever it's called, so
  `conjugate_class` is a registry-derived field worked out from its parts: an antibody with a
  payload is `antibody_drug`; a protein or antibody with a polydisperse PEG,
  `pegylated_protein`; another protein with attachments, `protein_conjugate`; an
  oligonucleotide or duplex with attachments, `oligo_conjugate`, PEGylated ones such
  as pegaptanib included. The conjugate plugin's `describe_carrier` computes it, and
  the carrier antibody's heavy and light chain copies, which a lot's reduced-chain DAR
  weighs by.

**A part's copies may be empty.** `copies` defaults to 1 and is no longer required on
`iki/core.Complex`: a complex of unknown stoichiometry, as Complex Portal records some,
or a conjugate's distributed loading, has no one number. Such a complex has no one
formula or mass. An antibody refines its rows' copies to required; a duplex to
required and at most 1; a conjugate gives them no default, so an attachment left
without copies is distributed loading, not one copy.

**One composition, for every complex.** The complex plugin's `compute_composition`
computes every complex's formula, masses, chain count and ε280, a duplex's and a
conjugate's included, and says in `composition_note`, a new registry-derived field of
`iki/core.Complex`, what they're of or why there are none:

- An attachment's atom loss is the cell playing its type's `atom_loss` role (ADR 0325),
  taken off each copy; `none` takes nothing off, and an empty one leaves the complex
  without a formula, as an unknown loss must.
- A row whose `polydisperse` cell is filled, a PEG grade, stands for a distribution of
  chain lengths: no one formula.
- Empty copies: no one formula.
- A compound part with several components (a salt, a solvate) is refused, as the
  conjugate's composition refused it: a complex's parts are single neutral molecules.

Average masses are CIAAW's standard atomic weights and monoisotopic masses AME2020's,
for every complex, as the complex plugin computed them already. The conjugate plugin's
own composition, with RDKit's older isotope masses, is gone, and with it its
Composition tab: a conjugate has the complex's.

A duplex's free-acid formula and masses are its strands', added, from the complex
plugin, so a deployment that wants them installs `iki/complex`. The oligo plugin can't
depend on it, since the complex plugin depends on the protein plugin, which depends,
through the DNA plugin, on the oligo plugin. `analyse_duplex` keeps a duplex's region,
overhangs, pairing and sodium-salt weight. The conjugate plugin depends on the complex
plugin, as its composition is that plugin's.

## Consequences

- One search of `iki/core.Complex`'s `components.part` finds the protein complexes,
  antibodies, duplexes and conjugates a molecule is in. A conjugate's carrier is found
  by `{ "field": "components", "op": "has", "value": { "role": "carrier", "part": ... } }`.
- The biologics MS plugin reads a conjugate's carrier from its components by role.
- A duplex's and a conjugate's registry entries are named for `iki/core.Complex`'s
  identity. As a duplex's and a conjugate's rows' identity reads more cells than a
  protein complex's, a protein complex of the same parts is a different entry.
- A conjugate's class is no longer a choice made at registration, and can't disagree
  with its carrier. A protein carrying a payload without PEG, which had to be
  registered as a PEGylated protein before, is a `protein_conjugate`.
- The conjugate composition's tests are the complex plugin's now, each saying where its
  values come from: the adenylated strand's and the discrete PEG's monoisotopic masses
  are NIST's isotope masses (AME2020) summed by hand, which RDKit's give too, and their
  average masses CIAAW's 2024 weights.
- `describe_carrier` and `compute_composition` are calculations (ADR 0310): a conjugate's
  class and formula are worked out as it's registered, and again when its parts change.
- `iki plugin test` gives a test's records the types of a plugin that depends on the
  one tested, given with `--with` or, in Iki's tree, found from the records' types, so
  the complex plugin tests its composition of a conjugate and a duplex with their own
  types.

## Alternatives considered

- **Keep each type's own lists, and search all three.** Every reader of "what's this
  molecule in" would know every shape, and a lab's new complex type would be missed.
- **Keep the conjugate class in its identity.** Registering one molecule as both an ADC
  and a PEGylated antibody made two entries of it.
- **Let the oligo plugin compute a duplex's formula too.** Two calculations would write
  one field, and disagree in the last digits.
