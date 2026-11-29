# 0323. A primer is an oligonucleotide

- Status: Accepted
- Date: 2026-11-28
- Supersedes in part: [0147](0147-oligonucleotides-are-found-by-their-bases.md)
  (a dna Primer kept apart, with an identity of its own)
- Refines: [0144](0144-canonical-helm-is-an-identity.md),
  [0145](0145-a-registry-of-helm-monomers.md),
  [0165](0165-a-subtype-of-a-registered-type-has-registry-fields-of-its-own.md),
  [0201](0201-a-primers-checks-use-each-fields-own-parameter-set.md),
  [0285](0285-a-sequence-names-its-residues.md)

## Context

The dna plugin's `Primer` was a sequence identified by its bases. The oligo plugin's
`Oligonucleotide` is identified by its canonical HELM (ADR 0144). They are one kind of
molecule in two registries:

- The same unmodified primer could be registered once in each, with no link between the
  two. ADR 0165's refusal of an identity registered as another type didn't fire, because
  the identities were different values.
- A primer with a 5′ biotin, a dye or a phosphorothioate could only be an
  oligonucleotide, so it lost the primer's direction, the sequence it binds, both melting
  temperatures, its hairpin, its self-dimer and its 3′ end stability.
- A primer had no formula or weight, which a lab needs to turn an order's nanomoles into
  micrograms.

Benchling models a primer as an oligo: a DNA oligo entity, attached to a template where
it binds.

## Decision

**`iki/dna.Primer` extends `iki/oligo.Oligonucleotide`.** It has no identity of its
own: its identity is its parent's, its canonical HELM. So:

- An unmodified primer registered as an oligonucleotide can't be registered again as a
  primer, nor the other way round: the second is refused, naming the entry it is
  (ADR 0165). A registrar supersedes the entry with one of the other type, which takes
  its identity (ADR 0165's amendment).
- A 5′-biotin primer is a primer, and a different molecule, and entry, from its plain
  primer, as it's a different oligonucleotide (ADR 0147).
- Searching oligonucleotides finds primers too; searching primers finds only primers.
- Its residues are its HELM, its parent's role (ADR 0285). Its bases, 5′ to 3′, are its
  parent's computed `bases`, which the plasmid plugin's binding sites and maps read.

A primer keeps its parent's fields, computed from its monomers (its monomers, bases,
length in nucleotides, formula, weights, monoisotopic mass, ε260, modifications and
positions), and adds its own:

- on each project's record: its direction, the sequence it binds, its vendor and order
  number; its purpose is narrowed to primer or probe, primer by default;
- on its entry: its GC content, its Tm at 50 mM Na⁺, its Tm in PCR buffer, its hairpin,
  its self-dimer, its 3′ end stability and its longest run (ADR 0201), and a note saying
  how they were computed or why they weren't.

**Its checks are computed when its strand is unmodified DNA.** Every nucleotide is a
2′-deoxyribose with A, C, G or T, joined by phosphodiesters. The oligo plugin says what a
strand is, from its monomers' structures, in a new computed field, `strand_chemistry`:
`dna`, `rna` or `modified`. Groups joined at its ends (a 5′ biotin, a dye, a quencher, a
5′ phosphate) aren't its strand. The checks are computed on its bases and the note says
the end groups aren't counted: SantaLucia's and Primer3's parameters describe the
strand alone. A modified sugar, base or linkage (a phosphorothioate, LNA, 2′-O-methyl,
5-methylcytosine) leaves every check empty, and the note names it, since no parameters
describe it. The checks are a calculation (ADR 0310) that reads `bases`,
`strand_chemistry` and `modifications`, so they follow the oligo plugin's own
calculation.

**A degenerate primer is a mixture at a base.** A primer synthesised with mixed
phosphoramidites, such as 515F's `GTGYCAGCMGCCGCGGTAA`, is written in HELM with each
degenerate position a mixture of natural bases, `[dR](C+T)P` for Y. The oligo plugin
reads a mixture or list of natural bases at a base position, and nowhere else. Its bases
give the IUPAC code (Y), and its canonical HELM is its identity, as for any oligo. A
mixture is many molecules, so it has no one formula, weight, monoisotopic mass or ε260;
they're left empty, and the note says why. Its GC content counts the bases whose pairing
is known, and its other checks are empty, as for a degenerate primer before.

**A primer is registered by its bases or its HELM.**

- `iki/dna.register_primer` takes IUPAC bases 5′ to 3′, or HELM for a modified primer,
  with its name, direction and the sequence it binds.
- `iki/dna.import_primers` registers each row of a CSV file of names and bases or HELM.
- The SnapGene import and the mutagenesis designs register theirs the same way.

Each writes the primer's HELM and refers to the monomers it names by their identity
(ADR 0324): the registry's, which the oligo plugin's library seeds. A primer's form takes
its HELM and its monomers, as an oligonucleotide's does.

## Consequences

- One molecule is one registry entry, whichever plugin's action registers it.
- A modified primer keeps what a primer has, and a primer has what an oligonucleotide
  has: its weight, formula and ε260.
- A deployment registers the HELM monomer library (Register the HELM monomer library)
  before it registers a primer. A run naming a monomer the registry hasn't got is
  refused, naming it.
- A degenerate oligonucleotide can be registered, without a formula or weight.
- A primer's length is in nucleotides (`{nt}`), as an oligonucleotide's is. It keeps its
  `PRM` IDs.
- The dna plugin depends on the oligo plugin.
- Primer's schema changes (version 3): its bases are computed, not given. Before M1
  there are no databases to keep, so nothing is migrated.

## Alternatives considered

- **Keep both, and register an unmodified primer's canonical HELM as a lookup.** Two
  entries for one molecule stay possible, a modified primer still loses its checks, and
  every search and every reviewer has to know about the lookup.
- **Primer as an extension of every oligonucleotide**, or a field group shown when its
  purpose is primer. Every siRNA strand and gapmer would carry a target and a direction,
  and a primer would have no type of its own to search, reference from a PCR or number
  with its own IDs. A primer is a kind of oligonucleotide, which is what `extends` says.
- **Tm on any strand, modified or not.** Nothing published gives nearest-neighbour
  parameters for phosphorothioates, LNA or 2′-modified sugars in general. An empty value
  with a reason is better than a number that's wrong by several degrees.
