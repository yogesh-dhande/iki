# 0085. Types configure Iki's own viewers

- Status: Accepted
- Date: 2026-11-14
- Refines: [0084](0084-plugin-components-run-in-sandboxed-frames.md)
- Refined by:
  [0171](0171-a-types-records-export-as-files-iki-writes-from-its-fields.md),
  which configures the files a type's records export the same way;
  [0174](0174-the-sequence-viewer-selects-finds-and-translates.md), whose
  sequence viewer selects, finds motifs and translates coding sequences;
  [0449](0449-the-structure-viewer-turns-and-finds-residues-without-a-pointer.md),
  whose structure viewer turns, pans, zooms and goes to a residue by
  keyboard or tap

## Context

ADR 0084 sets out three tiers for what plugins add to Iki's pages, and says
the first, configuring Iki's own components, does the job most of the time.
The commonest things labs look at in Iki are sequences and their
annotations, and structures. Every lab tool draws a sequence the same way:
residues in numbered rows, annotations as bars under them. A plugin that
had to ship its own component for that would cost each lab a frame, a
bundle to review, and a look of its own.

Benchling, SnapGene and Geneious each draw features from the record's own
annotations; GenBank's feature table is the shared vocabulary (a key, a
location, a strand, qualifiers). The dna plugin already keeps a sequence's
features in that shape.

## Decision

**A type names the fields Iki's viewers show.** Under `display.viewers`,
each viewer says which it is and which fields it shows. The first is
`sequence`: a string field with a sequence format, and optionally a json
field of features (`type`, `start`, `end`, `name`, `strand`). The validator
checks that each field exists and is the kind its viewer shows. Subtypes
show their nearest parent's viewers unless they declare their own, as with
the display title.

A sequence viewer can also declare `overlays` in display order. Each names
a JSON interval field, with the same coordinate checks as `features`.
It can name its own `label` and a text field for its `source` label. These
intervals are read-only in the viewer. The record header's Run action menu
lists actions that take the record.

A `gel` viewer names a `fragments` field as described in
[ADR 0202](0202-virtual-gels-draw-recorded-fragments.md).

**Each viewer is a tab, drawn by the web app.** It's part of Iki, so it
runs in the page with Iki's own policy and reads what the page already has:
the entity, as the person may read it. The sequence viewer draws residues in
rows of 60 in groups of 10, numbered, and each feature as a bar under the
residues it covers, in a lane of its own where features overlap, coloured
by its kind (coding, regulatory, terminator, origin, binding site, other)
and pointing the way its strand runs. A feature that ends before it starts
wraps the origin of a circular sequence. Features are also listed in a
table, which is how a keyboard or screen reader reaches them; showing one
marks its residues. Rows off screen aren't drawn, so a genome opens as
quickly as a primer. A feature that can't be drawn, out of range or
malformed, is left out rather than hiding the rest.

**The structure viewer is Mol\*, in a sandboxed frame of Iki's own.** Its
field is a file field of mmCIF or PDB files, the formats Mol\* reads. Mol\*
is a great deal of code that parses whatever file it's given, so it doesn't
run in the page: the web app opens it in a frame with
`sandbox="allow-scripts"`, whose document's origin is no one's, with a
policy that allows its one module and no network. A file that fooled its
parsers could draw something wrong, but couldn't read Iki's pages, cookies
or storage, or call the API as the person. The page reads the file from the
store with a link Iki signs (`GET /files/{id}/content-url`), checks the
bytes against the SHA-256 Iki recorded when it stored them, and hands them
to the frame. Iki builds Mol\* from its library, not its prebuilt viewer,
which evaluates code as it loads (for its video exporter) and would need
`unsafe-eval`. Files over 256 MiB are left to desktop viewers.

**More viewers come the same way**, each with the fields it shows. (Tracks
of per-residue values run along the sequence viewer instead: ADR 0087.)

## Consequences

- Plugins get a viewer by naming fields: no code, nothing to review beyond
  the manifest, and the same look across plugins.
- What a viewer can show is what Iki builds. A lab needing more writes a
  component (ADR 0084), or asks for the viewer to grow.
- The viewers are Iki's code, so they're tested and accessible as the rest
  of the app is, and follow its light and dark themes.
- Browsers read files from the store, so its CORS rule allows `GET` from
  Iki's origin as well as `PUT`; `iki-server setup_storage` updates it, and
  `--check` reports a bucket that only allows uploads.
- Mol\*'s own interface (its panels and controls) is Mol\*'s, inside the
  frame: Iki tests that it runs, isolated, in each browser, not its
  accessibility.
