# dna

Iki's DNA plugin: DNA sequences and primers, and sequencing reads aligned to
them.

- **`iki/dna.DNASequence`** (`DNA-000001`): a plasmid, gene, construct or genome.
  - Its identity is its bases, topology (linear or circular) and
    strandedness (double or single): each sequence is registered once in a
    registry (ADR 0115), with one ID, and registering it again, in any
    project, finds that entry. A circular sequence is found from any of its
    rotations, and a double-stranded one from either strand, as its reverse
    complement ([ADR 0138](../../docs/adr/0138-an-identity-reads-sequences-and-sets-of-parts-as-what-they-are.md)).
    A single-stranded one is found only by its own bases, as its reverse
    complement is another molecule, and the same bases single- and
    double-stranded are two sequences. A project that hadn't got it gets its
    own record of it; one that had finds its record. Its length and GC
    content are the entry's.
  - Each project's record keeps the accession it came from
    ([ADR 0154](../../docs/adr/0154-an-accession-is-the-records-not-the-entrys.md)):
    one molecule is in several databases' records, as pUC19 is GenBank's
    L09137.2 and M77789.2, and each import or fetch keeps the record it read
    as its origin.
  - Its features are kept as GenBank lists them: type, location, strand and
    qualifiers.
  - The plasmid plugin's **Annotate from feature library** action adds
    exact matches to the DNA sequence's **Sequence** tab. Each hit shows its
    location, strand, and source accession. The sequence record keeps the
    library version alongside the hits and retains the imported features.
    [ADR 0206](../../docs/adr/0206-dna-sequence-annotation-records-library-matches-and-provenance.md)
  - Its length and GC content are computed by the plugin's
    `compute_composition` action, a calculation Iki runs once for each
    sequence, when it's registered (ADR 0310).
- **`iki/dna.Primer`** (`PRM-000001`): a primer or probe, which is an
  oligonucleotide: it extends the oligo plugin's `Oligonucleotide`
  ([ADR 0323](../../docs/adr/0323-a-primer-is-an-oligonucleotide.md)), so its
  identity is its canonical HELM. A primer registered already as an
  oligonucleotide is refused as a primer, naming it, and a 5′-biotin or 6-FAM
  primer is a primer too, and another one from its plain primer. Its bases,
  length, weight, formula and ε260 are its oligonucleotide's, computed by the
  oligo plugin from the monomers it's made of. It adds the direction it primes
  in, the sequence it binds, its vendor and order number. Its GC content,
  melting temperatures and checks are computed by `primer_properties`, a
  calculation Iki runs for each primer once the oligo plugin has worked out its
  bases (ADR 0310), and are its entry's: when its strand is unmodified DNA, of
  its bases alone, any group at its ends aside, and otherwise left empty, with
  a note saying why.

- **`iki/dna.CodonOptimization`** (`OPT-000001`): a design that rewrites a
  coding region in a host's own codons, keeping the protein exactly
  ([ADR 0203](../../docs/adr/0203-a-codon-optimization-is-a-design-and-its-product-is-a-registered-sequence.md)).
  It names the template and the region of it that codes, which strand, the
  host whose codon usage is used, how codons are chosen, and the restriction
  sites and motifs to keep out. It has no identity: the same protein is
  optimized differently for different hosts and constraints, and which design
  a lab ordered is the lab's record. `optimize_codons` works it out, registers
  the product as a `DNASequence` derived from the design, and records how far
  it moved: the codon adaptation index and GC content before and after, every
  codon that changed, and any constraint it could not meet.
  - Its **Codons** tab draws the design codon by codon: a strip with one mark per
    codon, as tall as the host's relative adaptiveness for the codon now written
    there and marked apart where the design rewrote it, with the index and GC
    content before and after and the reference set the index is against; then
    every codon rewritten, with the host's relative adaptiveness for the codon
    that went and the one that came, and anything no synonymous codon could
    avoid, placed. Nothing is told by colour alone: the strip is said in words
    and everything is in the tables. Until the run has been, the tab names the
    action that works the design out and offers it where the person viewing it
    may run it
    ([ADR 0170](../../docs/adr/0170-a-component-can-offer-its-plugins-actions-on-its-entity.md)).
- **`iki/dna.Mutagenesis`** (`MUT-000001`): changes stated against a sequence
  and made to it, with the primers that make them
  ([ADR 0204](../../docs/adr/0204-a-mutagenesis-states-its-changes-in-hgvs-and-registers-the-mutant-and-its-primers.md)).
  It names the template, the changes as HGVS names them, which published
  protocol's primers to design, and, where the lab says so, where the coding
  region is. It has no identity, as an assembly and a PCR have none: one mutant
  can be made from several templates by several protocols, and how a lab made
  its own is the lab's record. `apply_mutagenesis` checks every base a change
  states against the template's own, makes the changes, registers the mutant as
  a `DNASequence` and each primer as a `Primer`, both derived from the design,
  and records what each change does to the protein.
  - Its **Changes** tab places each change along the template -- a strip with a
    mark where each one lies, as wide as the change is -- then every change as it
    was stated and as HGVS names it where it lies, what the changes do to the
    protein, and the oligos to order with their bases, how much of each matches
    the template, and what the protocol's own acceptance rule measures. Nothing
    is told by colour alone: the strip is said in words and everything is in the
    tables. Until the run has been, the tab names the action that makes the
    changes and offers it where the person viewing it may run it
    ([ADR 0170](../../docs/adr/0170-a-component-can-offer-its-plugins-actions-on-its-entity.md)).
- **`iki/dna.GuideDesign`** (`GDE-000001`): where a CRISPR nuclease can cut a
  sequence, and how particular each place is
  ([ADR 0205](../../docs/adr/0205-a-guide-design-says-where-a-nuclease-can-cut-and-how-particular-each-place-is.md)).
  It names the target, the stretch of it the cut must fall in, the nuclease,
  and the sequences to search for other places the guides could cut. It has no
  identity: the same gene is targeted differently for different nucleases and
  against different genomes. `design_guides` reads both strands for the
  nuclease's own motif and records every site with what is known about it. The
  guides themselves are a field, not entities: a guide is a stretch of a
  sequence Iki already has, and the oligo a lab goes on to order is registered
  where oligos are.
  - Its **Guides** tab places each guide along the target, the forward-strand
    ones above the line and the reverse-strand ones below, then every guide
    with its protospacer and PAM, where it cuts, GC content and specificity;
    what is known to make a guide work less well, each under the work that
    says so; and everywhere else each could cut, with where the mismatches
    lie and what that place scores. Nothing is told by colour alone. Until the
    run has been, the tab names the action that finds the guides and offers it
    where the person viewing it may run it
    ([ADR 0170](../../docs/adr/0170-a-component-can-offer-its-plugins-actions-on-its-entity.md)).

`DNASequence` extends `iki/core.Sequence`, and `Primer` does through
`Oligonucleotide`, so a search for sequences finds them alongside proteins and
other plugins' sequences, and a search for oligonucleotides finds primers.

A primer refers to the monomers its HELM names by their identity
([ADR 0324](../../docs/adr/0324-a-run-refers-to-a-registered-entry-by-its-identity.md)),
so the oligo plugin's library must be registered first: run **Register the HELM
monomer library** (`iki/oligo.register_monomer_library`) once. A primer run
before it fails, naming the monomer that isn't registered.

## Settings

- `ncbi_email`: the address NCBI asks automated clients to give, so it can
  contact the lab before blocking heavy use. Fetching from NCBI needs it:
  `fetch_sequences` names it under `requires_settings`, so on a deployment
  that leaves it unset the fetch isn't offered, and a launch is refused before
  it's queued
  ([ADR 0169](../../docs/adr/0169-an-action-names-the-settings-it-cant-run-without.md)).

## Secrets

- `NCBI_API_KEY` (optional, for `fetch_sequences`): an NCBI API key, from an
  NCBI account's settings, raises NCBI's rate limit from 3 to 10 requests a
  second. Set it in the deployment's run secrets as `iki__dna.NCBI_API_KEY` (the plugin's label, `iki__dna`, then the name).

## Actions

They run on backend workers, in the `sequence-tools` environment (Python 3.12
with Biopython, which `align_reads` and `align_pair` use; the others need only Python's standard
library), except `align_multiple`, which runs MAFFT on the container tier, in the
`alignment-tools` environment (at least 1 CPU and 2 GiB; MAFFT uses as many CPUs as
it's given). `align_reads` and `align_pair` list Biopython 1.88 as their software,
and `align_multiple` MAFFT 7.505, so each alignment they make is recorded as made with it
([ADR 0106](../../docs/adr/0106-how-an-entity-was-made-recorded-by-iki-or-stated-by-its-source.md)).

- **`compute_composition`**: a DNA sequence's length and GC content, for
  many at once.
- **`optimize_codons`**: rewrites a `CodonOptimization`'s coding region in its
  host's codons and registers the result. The codons are chosen from the host's
  codon usage (`highest_usage`, `usage_matched` or `harmonized`) and then
  repaired until nothing breaks a constraint: no codon the host hardly uses, GC
  content within a band overall and in a window, no long run of one base, no
  repeat, no hairpin, none of the named restriction sites or motifs, and none of
  the host's own motifs that would be read inside a gene. The run translates the
  template and the product and registers nothing if the two proteins differ;
  where a stretch has no synonymous choice that meets every constraint, the
  design is registered with each one placed and named. The nine hosts' codon
  usage tables are in `data/`, counted from RefSeq assemblies
  ([`data/README.md`](data/README.md) says from which).
- **`apply_mutagenesis`**: makes a `Mutagenesis`'s changes and designs the
  primers that make them. Each change is HGVS's name for it on a genomic
  reference -- `g.1234C>T`, `g.1240_1242del`, `g.1250_1251insGGATCC`,
  `g.1250dup`, `g.3_6inv`, `g.1260_1261delinsTA`, with `o.` for a circular
  template -- which are the names `align_reads` writes, so a change is asked for
  the way it will be read back. Every base a change states is checked against
  the template's own, and a change whose stated base isn't there is refused
  rather than made; so are two changes that touch the same bases. The mutant is
  registered as a DNA sequence derived from the design, and each primer as a
  primer, with the template as its target. Three designs, each a published
  protocol with its own rules: `overlapping` is the QuikChange design, by the
  kit manual's numbers and its acceptance formula; `partially_overlapping` is
  Zheng's and Liu and Naismith's, where the pair share the change at their 5'
  ends and each keeps bases of its own at its 3' end; `back_to_back` amplifies
  a circle outwards to be ligated blunt, and is refused on a linear template.
  `none` applies the changes and designs nothing. Where the design says where
  the coding region is, the run says what the changes do to the protein --
  silent, missense, nonsense, a frameshift, an in-frame insertion or deletion --
  with the HGVS protein name.
- **`design_guides`**: finds a `GuideDesign`'s guides. Both strands of the
  target are read for the nuclease's own protospacer adjacent motif -- NGG
  after a 20-base protospacer for SpCas9, NNGRRT after a 21- to 23-base one
  for SaCas9, TTTV _before_ a 23-base one for AsCas12a and LbCas12a, TTN for
  FnCas12a -- and the sites whose cut falls in the region the design names are
  kept. Each is reported with where it cuts (one place for Cas9's blunt cut,
  two for Cas12a's staggered one), its GC content, and what is known to make a
  guide work less well: GC outside CHOPCHOP's band, a run of T that RNA
  polymerase III reads as a terminator, no G at the 5' end for the U6
  promoter, and self-complementarity. None of those is a score: the published
  efficiency models' weights were never published, which ADR 0205 says more
  about. Every place in the sequences the design names that matches a guide
  within so many mismatches, beside a motif the nuclease cleaves, is listed
  with where the mismatches lie; for SpCas9 each is scored and each guide
  given a specificity, by the formulas the CRISPR Design tool published at
  crispr.mit.edu. Where nothing was searched, or the nuclease isn't the one
  those weights were measured on, no specificity is reported and the record
  says why.
- **`register_primer`**: registers a primer by its bases, 5′ to 3′ in IUPAC
  codes, or a modified one by its HELM, with its name, direction and the
  sequence it binds. A degenerate base is a mixture of the bases it stands for
  (Y is `[dR](C+T)`), so a degenerate primer has no one weight.
- **`import_primers`**: registers each row of a CSV file, such as an order
  sheet (`name`, `bases` or `helm`, `direction`, `description`, `vendor`,
  `order_number`), failing whole on a row it can't import unless told to skip
  such rows. Each records the row it came from.
- **`primer_properties`**: a primer's GC content, melting temperatures and
  checks, for many at once.
- **`import_sequences`**: registers each record of a FASTA or GenBank file
  (up to 10,000, and 1 GiB), or a SnapGene file (`.dna`), as a DNA sequence,
  and a SnapGene file's primers as primers. A sequence already registered
  is found, and the project gets its record of it, or keeps the one it has. Each records the file and record it came from, with the record's
  SHA-256.
- **`fetch_sequences`**: fetches nucleotide records from NCBI by accession
  (up to 500, such as `NM_000546.6`, `NZ_CP009273.1`, or `L09137` for the latest version), in
  GenBank format with their features, and registers each as a DNA sequence.
  Each records the NCBI record and version it came from, its link, when it
  was fetched and its SHA-256. It reaches only `eutils.ncbi.nlm.nih.gov`,
  through the deployment's egress proxy, and needs the `ncbi_email` setting.
- A RefSeq model's record (`XM_`, `XR_`, from either) says in its COMMENT that
  NCBI's annotation pipeline predicted it, and with which gene prediction
  method: its origin says so, as NCBI's word
  ([ADR 0106](../../docs/adr/0106-how-an-entity-was-made-recorded-by-iki-or-stated-by-its-source.md)):
  computed, by gene prediction, with Gnomon and the pipeline at its version.
  Other records don't say how their sequence was made, so theirs say nothing.
- **`align_reads`**: aligns sequencing reads to a DNA sequence, such as Sanger
  reads of a clone to the plasmid it should be, into an `iki/core.Alignment` the
  alignment viewer shows, the sequence its reference
  ([ADR 0088](../../docs/adr/0088-alignments-are-entities-of-sequence-entities.md)).
  It takes up to 96 files, chosen together
  ([ADR 0089](../../docs/adr/0089-a-param-can-take-several-files.md)): AB1
  traces, one read each, named by their file, or FASTQ or FASTA files, named
  by their records, up to 1,000 reads in all. It keeps `alignment.fasta` as an
  artifact, which is also the alignment's file: in a read's row, `-` is a
  deletion and `.` a place it has no observation of, beyond its ends. That
  `.` is Iki's: other tools reading aligned FASTA take it for a base (Biopython
  counts a mismatch), so the run keeps `alignment-standard.fasta` too, with `-`
  for both, as they expect. There a `-` can't say whether a read has a deletion
  or no observation, so each read's header says where it lies on the sequence
  (`; on DNA-000001 101–300`), in both files.
- **`align_pair`**: aligns two DNA sequences, globally as EMBOSS needle does or
  locally as water does, with their defaults: EDNAFULL (NCBI's NUC.4.4: a match
  +5, a mismatch -4, IUPAC's ambiguity codes scored by the bases they share), a
  gap opening penalty of 10 and an extension penalty of 0.5, gaps at the ends
  free in a global alignment. The query is aligned as given and as its reverse
  complement, the better kept (either strand, the default), or only one way. It
  records the score, the length, and the identity, similarity (pairs EDNAFULL
  scores above zero, such as A with R) and gaps as percentages of the length,
  unrounded, as needle reports them: pUC19 against pBR322 is 2,238 of 4,806
  columns identical, scoring 10,916, as needle 6.6.0 finds. It keeps
  `alignment.txt` in EMBOSS's pair format and `alignment.fasta`, which is also
  an `iki/core.Alignment` of the two, the target its reference. A row that's
  part of its sequence is headed `DNA-000002/2072-4353`; one that's the query's
  other strand runs down, `DNA-000001/2686-1`, as Rfam writes a row on the
  reverse strand, and the viewer and the EMBOSS file number its bases down.
  Sequences up to 200 million cells (two of some 14 kb); it asks for 1 GiB.
- **`align_multiple`**: aligns up to 2,000 DNA sequences with MAFFT 7.505 (from
  Debian, without its GPL-licensed extensions, `--nuc`) into an
  `iki/core.Alignment` of them, each row headed by its sequence's HRID, in the
  order given. A reference, if chosen, is the first row. MAFFT's strategy is the
  run's, as the protein plugin's `align_multiple` takes it: Auto (the default)
  lets MAFFT choose, and the method records the one it used. MAFFT adjusts
  sequences' direction (`--adjustdirection`, or `--adjustdirectionaccurately`),
  as Benchling's MAFFT alignments do unless told not to: a sequence whose reverse
  complement fits the first better is aligned as that, and its row is headed
  `DNA-000005/8835-1`. The first sequence, the reference if there is one, is
  never turned round. The run fails if MAFFT changes a row's bases rather than
  only adding gaps (or turning it round, when asked to). It keeps
  `alignment.fasta`, the alignment's file. Sequences up to 200,000 bases, and 10
  million in all. MAFFT's alignment can depend on how many threads it runs on
  (the same with one to three threads, another with four, for the six vectors in
  `server/tests/data/plasmids/`), so the method says how many it was given.
- **`consensus`**: registers an alignment's consensus as a DNA sequence, derived
  from the alignment
  ([ADR 0173](../../docs/adr/0173-dna-is-aligned-as-proteins-are-and-a-consensus-is-a-sequence.md)).
  Each column gives one base, as Geneious calls a consensus. Rows count where
  they have a base or a gap; `.` (no observation) counts as neither. A column
  where more rows have a gap than a base is left out. Otherwise its base is the
  one at least the threshold's share (50%, by default) of its rows with a base
  have, or the IUPAC code of the fewest commonest bases that together do, those
  tied at the edge taken together or not at all: 6 A, 3 G and 1 T is A at 60%,
  R above it to 90%, D above that, the example Geneious's manual gives. A row's
  own ambiguity code is an equal share of each base it stands for (R half an A
  and half a G). Without ambiguity codes, such a column is N. A column no row
  observes is N, or left out at the ends of a linear sequence; a circular one
  keeps them all. The reference counts as a row unless the run leaves it out,
  as it should for reads, so the consensus is what they read; then reads of a
  clone that cover all of it give the clone's sequence, found in the registry
  if it's there. The run says how many bases are ambiguous or unobserved and
  how many columns it left out.

GC content counts G, C and S among the bases whose pairing is known (A, C, G,
T, U, S and W). Other IUPAC codes, such as N, are left out.

A primer's own checks — its melting temperature, the hairpin it folds into, the
dimer it forms with another copy of itself, how firmly its 3′ end is held and
its longest run of one base — are computed by the packaged WebAssembly module
`data/oligo-checks.wasm`, built from the Rust the server and the web app run
([ADR 0201](../../docs/adr/0201-a-primers-checks-use-each-fields-own-parameter-set.md)),
so a number on a record and the same number in a browser agree. The module is
never committed: git holds the Rust and the digest beside it,
`data/oligo-checks.wasm.sha256`, and `scripts/build-oligo-checks-wasm.sh`
builds the bytes. Run that script once in a fresh checkout, or the action has no
module to call. The digest is of the Linux x86-64 build, which is what an image
and a deployment run; on another platform the script builds the module for the
tests here and says it isn't comparing, because rustc's precompiled wasm32
standard library differs between host platforms (ADR 0200).

**Melting temperature** uses SantaLucia's unified nearest-neighbour parameters
(_PNAS_ 95:1460, 1998) **in the buffer a PCR runs in**: 50 mM Na⁺, 1.5 mM Mg²⁺
and 0.6 mM dNTPs, with 25 nM each of the primer and its complement, which is
Primer3's default. The magnesium is corrected for by Owczarzy et al.'s measured
equations (_Biochemistry_ 43:3537, 2004, equation 22; 47:5336, 2008, equation
16), and is worth several degrees: a primer annealed at its sodium-only Tm runs
cold. An oligo that is its own complement carries SantaLucia's symmetry term and
all the strands are that one species, as Biopython's `Tm_NN` has it with
`selfcomp=True`. It is computed only for primers of A, C, G and T alone.

The parameters describe natural DNA, so a primer's checks are computed only
when the oligo plugin says its strand is (`strand_chemistry: dna`): every
nucleotide a 2′-deoxyribose with A, C, G or T, joined by phosphodiesters. A
group joined at an end, a 5′ biotin, a dye or a quencher, isn't its strand: the
checks are of its bases, and its note says the group isn't counted. A strand
with a phosphorothioate, a 2′-modified or locked sugar or 5-methylcytosine, or
an RNA one, gets its GC content and longest run, which are of its bases, and
its other checks are left empty, its note naming what no parameters describe.

**Hairpins and self-dimers** are the most stable structure the primer folds into
or pairs with itself as, by free energy at 37 °C, on the DNA parameters of the
Nearest Neighbor Database (_Nucleic Acids Res_ 38:D280, 2010; _J Mol Biol_
436:168549, 2024) — a different set from the melting temperature's, used whole,
for the reasons ADR 0201 gives. Below about −9 kcal/mol is worth redesigning,
which is where IDT's OligoAnalyzer draws the line; a primer that folds into
nothing gets a positive free energy rather than no value, so the field can be
filtered on. These numbers will not match Primer3's or IDT's to the decimal,
because those tools use other parameter sets; expect agreement in the ordering
and in what counts as concerning.

**End stability** is the free energy of the last five bases against their
complement: how firmly the 3′ end a polymerase extends from is held. **Longest
run** is the longest stretch of one base, four or more G being the one that can
stack into a quadruplex.

The plugin pins the SHA-256 of its Linux x86-64 build in
`data/oligo-measurement.wasm.sha256`. When building a deployment, Iki takes the compiled
measurement from the installed `iki-spec` distribution and includes
`data/oligo-measurement.wasm` in both the worker image and downloadable plugin archive.
Release builds on Linux x86-64 compare its bytes with the pin. Other developer hosts
require the built module and report why they skip that comparison. The dev cluster
gets the verified Linux x86-64 bytes from Docker.
The Rust standard library notice accompanies it in `data/oligo-measurement.wasm.notices.html`.
The worker runs it offline with the Wasmtime wheel in `sequence-tools`. The browser and
server compile the same Rust source. In the Iki source checkout, `scripts/build-wasm.sh`
builds the modules and places an ignored copy in the plugin for direct action invocations.
After changing the Rust measurement, run `pnpm generate:temperature` to update its digest
and the browser implementation. Deploy with an Iki release that supplies the pinned
measurement. Retain previously shipped measurements when adding a new digest to a release.

GenBank records give the name (LOCUS), description (DEFINITION), accession
with its version (VERSION), organism, topology, strandedness and features.
LOCUS's molecule type says the strandedness: `ss-DNA` and RNA records
(`mRNA`, `rRNA` and the like) are single-stranded, `ds-DNA` and `ds-RNA`
double, and plain `DNA` doesn't say, so it's left at the default, double. A
mixed-stranded record (`ms-DNA`, partly single and partly double) fails the
import, saying which: as either, it would be registered as another molecule.
An mRNA is kept as its bases in GenBank's T alphabet, as a cDNA is. Each
feature keeps its type, where it lies, strand, name (its `/label`, `/gene`,
`/locus_tag` or `/product`) and qualifiers. Where it lies is its first and
last base, and, for a location with several parts (`join(…)`) or between two
bases (`5^6`), its parts as INSDC's feature table reads them, each with its
strand: the viewer draws and counts those, not what lies between them, so
`join(2..4,10..12)` is six bases and `5^6` none. A join's parts are kept in
the order they're read (a reverse-strand join's last first); a feature with
parts on both strands is `mixed`; one crosses a circle's origin only when
that's the shorter way round its parts. An `order(…)` (its parts found in
that order, nothing said of joining them) rather than a `join(…)` is kept as
`operator: order`, and partial ends (`<2..>9`: ends beyond the bases they
name, as INSDC writes them) as `partial_start` and `partial_end` on its parts,
so the viewer writes them so, and gives such a feature's length as "at least"
the bases annotated. Such locations keep GenBank's own text in a `location`
qualifier too; a record registered from another origin or the other strand
has its features, their parts and that text placed along its entry's sequence
(ADR 0138), partial ends on the ends they were on and an order's parts never
made one. Features on
other records, or whose location isn't on the sequence, are left out, and
the run says so. The organism is the taxon its source feature names
(`/db_xref="taxon:9606"`), an `iki/core.Organism` the import makes the first
time it meets it
([ADR 0140](../../docs/adr/0140-an-organism-is-a-taxon-by-its-ncbi-taxonomy-id.md)),
its name and taxon read together from that feature. A record with several
source features (stretches from several organisms) is of the one INSDC marks
as its main organism, `/focus` or `/transgenic`, or else of the one that spans
the whole record; the others are kept as features, named by their organism.
When none is, its organism is left out and the run says why. A record without
a taxon has no organism, and the run says so. FASTA records give a name (the header's first word) and a
description (the rest), and an accession where the header has one
(`L09137.2`, NCBI's `gb|L09137.2|`, or a RefSeq one such as
`ref|NZ_CP009273.1|`). A FASTA header can say its record's topology with
NCBI's source modifier, `[topology=circular]` or `[topology=linear]`, as Iki's
own FASTA export writes it; the modifier is taken out of the description.
Otherwise FASTA doesn't say whether a sequence is circular, so the "Topology
of FASTA records" param does: it is `linear` unless it's set to `circular`,
which is the right default for a file of genes, reads or primers, and what a
plasmid in a FASTA file needs changed. A GenBank record's own LOCUS line, and
a SnapGene file's own flag, settle it, whatever the param says, since the
file knows; the run's log says, for each record, which of them its topology
came from. Nothing of a linear record
reads across its ends: a location that runs off the end and back to base 1
(`join(2306..3215,1..1623)`, as INSDC writes a gene across a circular genome's
origin) says the molecule is a circle, so on a record whose LOCUS says `linear`
that feature is left out, with a message saying which and why.

SnapGene files: SnapGene doesn't publish its format, so the import reads it as
Biopython and other readers do, and is tested against files SnapGene itself
wrote (`server/tests/data/snapgene/`). It reads:

- the bases (upper-cased) and topology, from the file's DNA packet;
- the name, from the file's custom map label when SnapGene uses one, or else
  the file's name;
- the description and accession, from the file's notes;
- each feature's name, type, strand, qualifiers and segments, as the GenBank
  import keeps them. A segment that runs past the end of a circle and back is
  two parts across the origin; gaps between segments aren't parts;
- each primer, as an `iki/dna.Primer` bound to the sequence, by its HELM as
  natural DNA, and each binding site SnapGene would show as a `primer_bind`
  feature named for its primer.

What a DNA sequence can't hold isn't kept, and the run says so for each file.
That covers:

- the host's methylation (Dam, Dcm, EcoKI);
- a feature marked as running both ways (kept with no strand), its segments'
  names and its cleavage sites;
- notes with no field here, such as the file's type, references, and what it
  was transformed into;
- a linear molecule's sticky ends and end modifications;
- an organism, which a SnapGene file names without an NCBI Taxonomy ID;
- SnapGene's history of how it was made, and the sequences aligned to it in
  SnapGene, such as sequencing reads (align those with `align_reads`);
- binding sites below the file's own hybridization settings.

SnapGene's display state (colours, the map's layout, enzyme choices) isn't
kept either, and isn't mentioned. The whole file is kept as the record's
origin, so nothing in it is lost. A file of a protein or RNA (`.prot`,
`.rna`), or one that keeps its bases compressed, fails the import, saying
why.

A record that can't be read (RNA written with U, gaps, letters that aren't
IUPAC bases, a file cut short, or a GenBank record whose bases aren't as many
as its LOCUS line says) fails the whole import, and the run says which record and
why, so nothing is half imported.

Fetching follows NCBI's rules for automated clients: it names itself
(`tool=iki-dna`) with the lab's address, asks for up to 100 records at a time,
and makes at most three requests a second (ten with `NCBI_API_KEY`). When NCBI says to slow down or
fails on its side, it waits and asks again. An accession NCBI has no record
for fails the run, which names it.

Aligning reads: each file's format is read from its first bytes. A read with
qualities (AB1, FASTQ) is trimmed to its best stretch by Mott's algorithm,
as phred does (limit 0.05), unless the run says not to. Each is aligned
locally to the sequence on both strands, and the better kept, with BLASTN's
match and mismatch scores (2 and -3), a gap of n bases costing 5 + 2(n - 1),
and N matching anything at no score. (BLASTN's gap opening 5 and extension 2
would charge 5 + 2n: Iki's opening cost is the first base's, as EMBOSS and
Biopython count it.) A circular sequence is aligned as if it went round
again, so a read across its origin aligns in one piece. A read aligns if at
least half its trimmed bases do (and 20); others are left out, and the run
says so, as is one with nothing scoring above zero (all N, say): a warning
for each reason, naming the reads, and each read, with why, in the run's
artifact `left_out.tsv`. Two more reads are left out there. One that lies
equally well on another stretch of the sequence, or as well on both strands,
says nothing of the place it was put on — bowtie2 gives such a read a mapping
quality of 0 — so neither its coverage nor a difference in it is claimed for
one of them. And one that reads round a circular sequence more than once
passes a place twice, which the alignment's one base per place can't hold:
align it in parts. The run says
where the reads cover the sequence: a read's base covers its place only when
it says what's there, so N, or another ambiguity code that could be the
sequence's base, covers nothing, and the run lists where reads have only such
bases. Bases compare as the sets their IUPAC codes stand for: a read's Y where
the sequence has R is a difference, and where the sequence is itself
ambiguous, the base a read has there is listed apart (`R31A`). It lists each
difference from the sequence, as HGVS's DNA recommendations name them with the
sequence as their reference, numbered from its first base: `o.` for a
circular sequence (a plasmid), `g.` for a linear one. They are substitutions
(`g.1234C>T`), deletions (`g.1240del`, `g.1240_1242del`), insertions
(`g.1250_1251insG`), duplications (`g.1250dup`), inversions, where more than
one base is replaced by its own reverse complement (`g.3_6inv`), and, for
other changes side by side, deletion-insertions (`g.1260_1261delinsTA`), with
the reads that show each and their least quality there. A deletion or
insertion in repeated bases is named at its 3′-most place; a circular
sequence's origin is no end, so one may move on round it, and one across it is
named from the last place to the first (`o.2686_1insA`). Where that rule would
carry a deletion or an insertion onto a base another change names — no
sequence has both a base deleted and that base changed — the two are one
change, named from the whole stretch that differs (`o.223_224delinsC`).

`o.` and `g.` are HGVS's two prefixes for a genomic reference sequence, which
is what a DNA sequence here is: its identity is its bases, topology and
strandedness, and says nothing of what the molecule is in a cell. HGVS's other
prefixes need what this reference doesn't carry — `c.` and `n.` number along a
transcript, from its coding start or its first base, and `m.` says a reference
is mitochondrial DNA — so a mitochondrial genome's differences here are `o.`
like any other circle's, and a variant to be sent to a variant database is
renamed against the transcript or chromosome it's called on, which is a
different reference from this one.

In the alignment, each read's row is as it lies on the
sequence (its reverse complement if it read the other strand), and bases a
read has that the sequence doesn't get columns of their own.

Where a primer binds a molecule, and what a pair of primers amplifies, are the
plasmid plugin's: it holds the annotation and the maps those are read on
([ADR 0172](../../docs/adr/0172-what-the-bases-say-orfs-primer-sites-and-the-product-of-a-pcr.md)).
A PCR product it works out is registered here, as the linear `DNASequence` it
is. Reverse complements and restriction digests come later.

A primer `apply_mutagenesis` designs is a registered primer like any other, so
where it binds the template, and whether it binds anywhere else, is read with
the plasmid plugin's `primer_binding_sites`: the design places each primer by
the protocol's rules and doesn't search the molecule for second sites, which
is that action's work.

A guide a design finds is a stretch of a registered sequence, so where it lies
on a map is the plasmid plugin's; `design_guides` places the guides and does
not annotate the molecule.

## Exports

A DNA sequence downloads as GenBank (`.gb`) or FASTA from the Export button on
its page, at its latest revision or, from its history, at an earlier one
([ADR 0171](../../docs/adr/0171-a-types-records-export-as-files-iki-writes-from-its-fields.md)).
Iki writes the file from the record's values at that revision, for anyone who
can read it, and each download is in the audit log with the file's SHA-256.

- **GenBank** gives the name, length, molecule (`DNA`, or `ss-DNA` for a
  single strand), topology and the revision's date in its LOCUS line, then:
  - the description;
  - the accession, when the record has one;
  - the organism and its NCBI Taxonomy ID;
  - in COMMENT, the record's Iki ID and revision;
  - each feature with its parts, partial ends, `order()` and qualifiers. A
    feature across a circle's origin is a `join(…)` across it, and a name no
    qualifier gives is its `/label`.

  What GenBank can't hold is left out and listed in COMMENT: a feature across
  a linear molecule's ends, or one beyond the sequence. A feature with no
  strand reads as forward in GenBank, and COMMENT says so.

- **FASTA** gives the ID, name, description and topology in its header
  (`>DNA-000001 pUC19 Cloning vector pUC19 [topology=circular]`), and the
  bases in lines of 70. It holds no features.

Importing either back gives the same sequence, and GenBank its features too.
Iki reads SnapGene files but doesn't write them, since SnapGene doesn't publish
its format; SnapGene opens the GenBank file with its features (ADR 0171).

## Developing it

From the repository root:

```sh
scripts/build-oligo-checks-wasm.sh                   # the primer checks' module
uv run iki plugin validate plugins/dna --with plugins/oligo
cd plugins && uv run iki plugin makemigrations dna   # after changing a manifest
```

The module isn't committed, so build it once in a fresh checkout. After a change
to the Rust that is meant to change it, `--update` writes the digest to commit
beside the source, building through the server image's wasm stage in Docker so
the digest is the Linux x86-64 one wherever it is run — that being what an image
and a deployment run, and the only platform the bytes can be compared on
(ADR 0200).

Its environment's packages are pinned, with their hashes, in
`requirements.txt`, compiled from `requirements.in` as it says. Pin the same
releases in the repository's dev dependencies, where
`server/tests/test_dna_reads.py` runs `align_reads`,
`server/tests/test_dna_alignment.py` `align_pair` and `align_multiple`,
`server/tests/test_dna_codon_optimization.py` `optimize_codons`, and
`server/tests/test_consensus.py` checks the consensus action, which shares its
implementation with the protein plugin through `iki_runtime.consensus`.
`make check-deps` checks that the pinned package versions match and are at least
3 days old.

MAFFT's image is built from `images/alignment-tools` (CI builds it and runs its
`check.py`, which aligns through `scripts/multiple.py`), and published, signed,
as `iki-dna-alignment-tools` from `main`. `environments/alignment-tools.yaml`
pins it by the digest the publish workflow's summary gives; changing the image
is a commit to its Dockerfile, then a new pin there and in `deploy/dev/sso.py`.

`server/tests/test_first_party_plugins.py` checks that it's valid, that its
migrations match its manifests, and that it migrates forwards and back.
