# 0343. Inspection copies use the pack's frozen evidence

- Status: Accepted
- Date: 2026-12-02
- Refines: [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md),
  [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md),
  [0226](0226-files-are-previewed-by-their-formats-viewers.md),
  [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md)

## Context

An inspection needs a paginated copy a person can read offline alongside
evidence they can verify. The copy shows the printed signer name, signing time,
and meaning from the original signature document, as required for
human-readable records. [21 CFR 11.50](https://www.ecfr.gov/current/title-21/chapter-I/subchapter-A/part-11/subpart-B/section-11.50)
ADR 0226 uses pdf.js to display a PDF in the browser. A task must be able to
produce the same copy without a browser, session, or system fonts.

## Decision

A request pins the selected revisions, registry entry revisions and the
connected selection in one repeatable-read snapshot. Signed evidence pins
keep the revision their signer reviewed. PostgreSQL supplies the time shown
on the copy, in the pack and in both export events. The database saves the
visible audit events, signatures and withdrawals for those records by ID,
in batches of up to 1,024. Imported evidence retains its source times,
including times ahead of this deployment's clock. A transaction still open at the
snapshot contributes nothing, even if it commits before the worker runs.

The batches belong to the request. They travel with the queue in database
backups and standby replication. Retries use the same batches. Success,
terminal failure or deletion releases them, and maintenance clears any
remaining batches for ended requests. The worker checks current access
under the request's token limits. If evidence has been purged or access
has changed, the copy and pack report the omission without naming it. Issuing each
download link also checks the records, files, and scan status of the retained
artifact. Links and exports follow the usual bundle retention and audit rules.

An inspection pack is an ADR 0096 archive with the signed member index,
original signature proofs, record history, available original blobs, and an
inspection section. Each inspection line holds the record and registry
revisions, content, audit events, comments, and the corresponding PDF path.
The PDF renders that same evidence. Inspection packs verify with
`iki bundle verify` and are read-only evidence. Inspection packs can contain
partial selections and records from more than one project, so importing
them is refused.

An export request must resolve at least one readable selection. A requested
record or a reference that the exporter may discover can be withheld. The result records a count without identities. A record whose
exact history or signature would disclose a hidden reference is withheld in
full, preserving the meaning of the signature proof. A hidden backlink
belongs to its unreadable source and is invisible, as on other graph walks
(ADR 0123). A file held by scanning is listed by checksum for readers of its
metadata, with its original and inline preview omitted. A registered external
file keeps its recorded location and checksum in the manifest's file index.
Discussion from [ADR 0362](0362-comment-threads-stay-on-the-revision-they-discuss.md)
is frozen by comment event identity in the same snapshot as the record pins.
The audit trail, manifest and PDF use those same events. A request made before
discussion freezing was available lists that gap.

The copy names the person at the time of the change, the agent they
acted through and the channel used. The pack carries the original name,
address and project on the history row, with the person's ID resolving to
their current directory entry. An unknown historical label stays empty.
The agent index includes only agents referenced by the disclosed evidence.
The audit section and the record CSV select events under the same project
access rules, with the record decision and date checks separated from
request metadata.

FPDF2 writes deterministic PDF bytes from ordered evidence, with the frozen
time as creation metadata and an embedded, pinned Noto Sans font. It takes
literal text, with no HTML, script or remote asset loading. A character
outside the font appears by Unicode code point and name. Notebook tables
paginate with repeated headings and can lay out wide tables in column
groups. Attachments carry their checksums and images are shown inline.

The server uses Pillow's native decoders for bounded decoding of
PNG, JPEG, TIFF, WebP and GIF in the export task. Inputs come from authorized,
scan-usable blobs and must match their recorded SHA-256 before decoding.
The task places bounded pixels in the PDF without original metadata. The
pack preserves available originals alongside that view. Multi-frame images
show their first frame and the omission is stated. Unavailable image
previews retain their file and checksum entry. The task also caps selections,
graph size, pages, and uncompressed archive bytes.

## Consequences

The PDF needs no online access to Iki. With the archive a reader can verify
its bytes and the original electronic signature proofs offline. A standalone
PDF carries the signature manifestations and the audited export has a
distinct file checksum. The server avoids a browser or print service in
production. The lockfile controls changes to PDF and image encoding, so a
new renderer version may produce different bytes from the same evidence.

## Amendment: the copy reads as the app does

An inspector reads the words the lab reads. The copy names the record's type, its fields
and an enum's values by the labels the deployment's plugins give them. A state reads as
the flow its record is pinned to names it, so a state change reads "Review changed from
Submitted to Independently reviewed". The pinned procedure and flow read by name and
version. A row that pins a record reads as that record at its revision. Revision kinds,
audit actions and how a change was made read as the audit page names them. A thread's
place reads as the Discussion section names it, such as On Section “Coating”, never by
block ID. Times are UTC, and say so. A name the deployment no longer has reads in words.
The pack's JSON keeps every name, so the copy's words never stand in for evidence.

## How a checkpoint credits each reason

For each notebook the request snapshot fixes the last checkpoint with
reasons through the selected revision. If the reader lacks access to the
owning project, it records only that the edits must be omitted.
The worker checks that access again after applying token limits. It reads
the append-only ledger through that sequence, in batches, without fetching
draft bodies. If access was missing at either check, the copy and the
export page report the missing edits under Completeness. Downloads also
require access to the owning projects whose edit details were used.

A revision in `entities.ndjson` keeps its exact `reason`. Its optional
`edit_reasons` groups select distinct reasons in first-use order by
zero-based Unicode code point offsets, including `start` and excluding
`end`. This preserves line breaks within one reason. Each group
lists its autosaves in sequence order, with writer ID, channel, agent,
client, time and the affected block IDs that appear in a revision up to
this one. Historical names and addresses come from the
matching permitted autosave events frozen by the request. Missing labels
stay empty. The checkpoint flag credits the revision author when they
gave that reason at the checkpoint, alone or as well as earlier autosaves
(ADR 0392).

The PDF renders these groups once in place of the combined text. A block
label comes from its latest saved revision through that checkpoint. The
checkpoint itself appears last under the reason its author gave. The
additional JSON can occupy up to 1 MiB per record and 16 MiB per request,
including for a standalone PDF. The worker checks the growing list of
references and counts the exact serialized addition at each checkpoint.
Exceeding a bound fails the export so a partial list cannot look complete.

## Amendment, 2026-12-27. A copy is PDF/A-2b

A copy outlives the deployment and the viewer it was first read in, and a records office
keeps it for the retention period of what it records. So every copy, standalone or in a
pack, is PDF/A-2b (ISO 19005-2:2011, level B): it renders the same in any conforming
viewer, from what the file holds alone.

- **The writer enforces it.** fpdf2, pinned in the lockfile, writes the copy with
  `enforce_compliance` set to PDF/A-2b. It refuses what the profile forbids, such as an
  unembedded font or encryption. Noto Sans is embedded with its Unicode map, as it was
  already. The copy carries an sRGB output intent with its ICC profile, and inline
  images are opaque RGB, composited on white.
- **Its XMP metadata identifies it.** It names PDF/A part 2, conformance B, the copy's
  title and Iki as its creator, with the frozen time as its creation, modification and
  metadata dates. The same evidence still gives the same bytes.
- **veraPDF validates it.** veraPDF, installed pinned and checksum-verified with the
  Java runtime it runs on, validates a one-page and a multi-page copy with result
  tables, working tables and images against the PDF/A-2b profile (`make check-pdfa`).
  The copies come from the server's export task, so the check runs with the other
  server suites after each merge. Every server test run checks the copy's PDF/A
  identification, output intent, embedded fonts and repeatable bytes.

Level B is the profile that fits: it guarantees how each page looks. The copy's text
stays extractable, as the literal-text tests check, and level A's tagged structure is
not what an inspection copy is read for. PDF/A-3 would allow attachments; the copy
needs none, since the pack carries the machine-readable evidence beside it.
