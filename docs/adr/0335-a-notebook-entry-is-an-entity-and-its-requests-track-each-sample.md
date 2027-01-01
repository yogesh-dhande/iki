# 0335. A notebook entry is an entity, and its requests track each sample

- Status: Accepted (amended 2026-12-06: a protocol is made with its first version, and
  core's starter offers its approval; working tables have text columns, and result tables
  say their decimal mark; a note needs no method under Regulated QC)
- Date: 2026-11-30
- Amended by [0414](0414-a-retried-post-reads-the-resource-it-created.md) for POST retries.
- Refines: [0035](0035-entity-revisions-provenance-and-edit-rules.md),
  [0132](0132-a-request-is-owned-by-the-project-that-asks-and-served-by-another.md),
  [0149](0149-a-result-leaves-its-service-only-by-release.md),
  [0180](0180-where-material-is-and-how-its-received-moved-and-counted.md),
  [0189](0189-an-experiment-pins-the-evidence-its-witness-signs.md)

## Context

Iki becomes the lab's notebook before M1 (roadmap 62t–62ab), not only the records beside
another ELN. A notebook entry needs a citable ID, a history whose every version can be read,
witnessing and sign-off over exactly what was signed, locking after release, a reasoned
amendment, links to the samples, lots and results it used, search, export, a readable copy
for inspection, comments, and tools for the agents people bring. Iki's entities already do
all of that (ADRs 0035, 0126, 0189). A separate document store would need a second audit
trail, a second permission model and a second signing path: that is how GxP gaps start.

Two things entities don't do yet. An ELN saves every few seconds, so one revision per save
would bury the versions that matter. And an entry's body is a document, not a set of
fields.

Larger studies hold smaller experiments, each with its own work, owner and sign-off. And an
entry's samples often go to another team: "run NGS on these and return the results". The
lab must then follow each sample, through the request and back to its results, even when
the samples travel in a plate or a rack.

"Entry" already means a registry entry (ADR 0115), so the product always says "notebook
entry".

## Decision

### A notebook entry is an entity

**`core.NotebookEntry` is a core entity type.** It's project data, with no registry
identity, like a view or a collection. It has its own HRID prefix (`NBK`). It's filed in
the project's folders, has revisions, states and locking, takes review procedures
and signatures (62o, ADR 0126), and can be pinned, referred to, searched, exported and
commented on like any entity.

**Its body is a document field.** A core field type holds an ordered list of blocks: text,
checklist, table, image, file and embedded record, each with an ID that stays the same
across revisions. A comment, a pin or a search hit anchors to a block at a revision. A
table bound to a type produces typed records, each linked to the row it came from (62v).

**Saving is not a revision.** Every save of a block is appended to the entry's edit history
with who, when and what changed, so the audit trail is complete. A revision is made at the
points that matter: when the author checkpoints, when the entry is submitted, before it is
signed, and after a pause in editing. Signatures, pins and comments always name a revision.

**An experiment is a notebook entry.** The Experiment template starts an ordinary
`core.NotebookEntry` with the kind set to experiment. The kind is filterable in the
project's notebook. Its body uses dated sections for observations, file blocks for
attachments, record blocks and mentions for samples and results, and result tables
for captured readings. The entry can keep an outside method's ID and revision
alongside a native protocol run, and cite the exact revision of a notebook held in an
outside ELN (ADR 0189). Plugins can still subtype `core.NotebookEntry` to add fields
for their domain.

### Child entries are linked, not nested

**A child entry is an entry of its own with a "part of" reference to its parent,** in the
same project. It has its own revisions, owner, reviewers and signatures. The parent lists
its children with their state ("3 of 5 signed"). Archiving or moving a parent doesn't change
its children.

**A parent signed over its children pins their revisions,** as an experiment pins its
results, so its signature covers exactly those versions, and a later change to a child is
visible against it.

Entries don't contain entries. Containment would make every lab answer the same questions
differently: whether the parent's signature signs its children, whether a child may change
once its parent is locked, whose permissions apply, and what moves with what.

The rule a scientist sees: if a piece of work needs its own owner, sign-off or state, it's a
child entry. If not, it's a section or step in the entry. Work for another team goes through
a request, not a child entry in their project.

### An entry's samples go to a service as a request

**The entry contains the list and produces the request.** A table block lists the samples or
tubes worked with, as references to their records. Choosing rows and "Send to a service"
opens that service's request type, with its own fields (ADR 0235). Submitting creates a
request that refers to the same sample records, linked to the entry and the block it came
from. A retried submission makes no second request.

**The entry is not the request.** The request keeps its own lifecycle and its two-sided
permissions (ADR 0132). The service sees only what the request carries, never the notebook.

**Results come back by release only** (ADR 0149). The entry's block shows each request's
state and, as results are released, each result pinned at its released revision. Resending
the samples that failed is a new request for those rows, linked to the same block.

**Signing doesn't wait by default.** The entry can be signed for the work done. Released
results arrive in a new revision, which the next signature covers. A lab can instead have
its review procedure refuse submission until every request from the entry is released, as a
readiness check.

### A request tracks each sample

**A request has one line per sample, whatever the sample travels in.** A line names the
sample's record, and, when it travels in a container, the container and the position.
Sending a plate, rack or box sends it as one item. Its lines are filled from what each
position holds at the container's revision sent, and pinned there, so a later change to the
container doesn't change what was sent.

**Each line has its own state, set by the service:** expected, received, rejected (with a
reason), in progress, failed (with a reason) and released. Receiving checks what arrives
against the lines: matched, missing, extra or damaged, as receiving does today (ADR 0180).

**Each result names the lines it covers.** A per-sample result, such as one sample's reads
or its metrics, names that sample's line. It's linked to the sample's record and to its line
on release. A result for the whole container, such as a sequencing run's report, belongs to
the request and names every line it covers. Sending a plate never leaves a sample without
its own result.

**Both sides can follow a sample.** The asking project sees, for each sample, its line's
state and its released results, on the request, in the entry, and on the sample's own page,
which lists the requests it went in and what came back. The service sees the same lines in
its queue.

**A request's size follows the work.** Limits are set by the request type, sized for what a
service takes in one submission (several 384-well plates, for a sequencing core), in place
of a fixed 50 records and 96 tubes.

Assigning each line its own analyst and test, and reserving instruments from a request,
remain after M1 (roadmap "Planning work per test").

## Consequences

- Positive: notebook entries get the revisions, signatures, locking, audit, search, export
  and agent tools Iki already proves, with no second system to validate.
- Positive: a structured experiment and a plain entry are one kind of record, so labs don't
  choose a tool before they write.
- Positive: a lab follows each sample through another team's work and back to its own
  results, whether it went alone or in a plate.
- Negative: the document field and block-level edit history are new core machinery, and
  every block kind must meet the accessibility, export and inspection-copy bar.
- Negative: request lines change the requests plugin's data model and every service's
  request types. Pre-M1, so their migrations are regenerated (no data to keep).
- Negative: a "part of" tree can grow deep. The parent page shows one level with counts, and
  search finds entries anywhere in it.

## Implementation of 62t

The document field uses Iki's ordered typed rows, with server-assigned block IDs.
Its prose is literal text spans with allowlisted marks. Image and file blocks use
Iki file IDs, so the ordinary signature content includes their checksums. Project
folders reference entries independently of entry content
([ADR 0337](0337-project-folders-reference-records.md)).
The `part_of` field still expresses the parent entry within the same project and
continues to be part of the signed content.

Every notebook entry with content starts with a numbered, searchable edit.
The transaction that writes a body checks for its checkpoint and search
document before committing, including when a run imports a file (ADR 0056).
An entry created with only a title can still begin at edit zero.

Autosaves append document snapshots and changed block IDs to the entry's edit history.
They carry a separate version from the entity revision. The editor requests only blocks
the server changed relative to the submitted document, such as blocks it gave IDs.
It applies those changes by position to its submitted copy. A full draft is still
available to clients that request it and when opening or reconciling an entry.
The editor requests a checkpoint after idle, on demand, or before submission or
signing. A pending autosave prevents
signing until the author checkpoints it and the signer reviews the resulting revision.
The procedure's independence checks count each contributing editor.

After an entry's lock is lifted, as when review returns it, each autosave and checkpoint
carries a reason (ADR 0120), kept with the save in the edit history. The draft names the
state change that lifted the lock, with who made it and why. It also returns the reason the
reader gave for their own saves since then. The editor asks the author once per round of
corrections and sends that reason until the entry locks again. A refused reason waits for
a new one, never a resend.

Both note and experiment entries receive material draws on their signed revision.
A parent signature uses the signed evidence mechanism of ADR 0333 to bind each
child's current numbered revision. It verifies that the child set and revisions
stayed the same during reauthentication.

Starting from an entry revision reuses its layout, explicitly marked method
instructions, and empty prompts and result tables. Section dates use the date selected
for the new entry. Checklist completion resets and block IDs are new. The copy preview
lists what carries over and what is excluded. A copy gets its own review and no step
outcomes, observations, results, rows, attachments, samples, requests, material
movements, or signatures. The new record pins the source revision in its provenance.

## Implementation of 62u

A project's `core.NotebookProtocol` record names a method. Each
`core.NotebookProtocolVersion` has its own version identifier, UTC effective date, and
revision history. The same `NotebookDocument` field group supplies the ordered blocks
for a version and an entry. A step block has an instruction and a flag that says
whether the run requires an outcome. Checklists remain ordinary document blocks.

The project chooses its protocol version review during setup, from core's _Notebook
protocol approval_ starter (ADR 0303), in Research or Regulated QC; an Org Admin can make
either the deployment's default. A new version pins that choice. Until one is chosen, the
Protocols page says so and links its Admins to the starter. A protocol is made with its
first version's draft, in one request and one transaction: if either is refused, such as
for a project that hasn't chosen, neither is made. No other path makes a protocol, so none
is ever left without a version. In Research the author signs for authorship and can publish their own signed
method. In Regulated QC the author submits and an independent approver signs into the
locking Approved state. A Protocol publisher then publishes the independently approved
version, following the separation used for specifications (ADR 0241). A publisher can
withdraw a publication with a reason. The original independent approval procedure
remains available to records pinned under it. A changed published method is a new draft.

The owning project can share a protocol with selected projects or the deployment. A
destination project can see and run its current effective publication. Its project roles
govern the run, and the owner's roles govern method editing, review, and publication.
Sharing respects the originating project's permission to share. A receiving project has
access to the published method's own attachments. A run keeps its pinned method and file
evidence if the owner later revokes sharing.

A successor takes effect after its predecessor. Withdrawing a scheduled version before
it takes effect cancels that change. Withdrawing an effective version leaves the older
versions superseded. Publication, withdrawal, and starting lock the version then the
method, so they agree on the current schedule.

A run pins the revision that recorded the final method signature. It copies the method
into its body with fresh block IDs. Every copied step carries the published block's ID as
`source_block_id`. The run read also returns the entry block ID with each step outcome.
For earlier runs, Iki derives the mapping from the unchanged creation revision, where
the original copy preserved method order. The editing API preserves the published
steps' instruction, required flag, and relative order. People can add and move their own
blocks around them. This keeps the method and a person's recording of their work
separately identifiable even when steps have identical instructions.

Required steps need an outcome before the entry can lock or be signed. Done records the
actor and time. Done with a deviation also records what was done instead and why.
Skipped requires a reason. The bulk action marks the remaining required steps done in
one revision. Optional steps appear as method text. The run read shows deviations,
skips, and additions with their surrounding published step IDs. The entry's revisions
and signatures bind the outcomes and document, and the audit trail keeps corrections.

A copy of a run starts the current effective publication and records that selection in
its provenance and creation response. The source revision and its original method pin
stay available for inspection. A regulated experiment that has no established method
records why and writes its method in the entry. The author, independent reviewer, and
QA sign that reason and the recorded method. An experiment using an external controlled
protocol still gives its identifier and revision.

### Entry templates

The template library stores the same ordered notebook document on
`core.NotebookTemplate` records. Each edition has its own record and numbered history.
Successor editions point to the first edition, which gives the family a stable identity.
Template managers in the owning project create drafts and choose where to share them.
Managers see the working editions. The assigned approver role sees submitted work.
The library offers the current published edition in its approved sharing scope.

A project chooses how its editions are reviewed in the Notebook template approval
starter. Research authors publish their own forms with an authorship signature. In
Regulated QC the author submits the form and an independent approver signs and publishes
it. The approver can sign a return for correction. The author then records a reason for
their edits and resubmits. Publishing locks the edition. A successor leaves the current
edition in use while it is reviewed and supersedes it on final signature. Retiring an
edition requires a reason and leaves the older editions superseded.

A template keeps reusable instructions, unticked checklists, blank prompts, and results
tables with columns and no rows. Starting an entry requires the current approved edition
and records its approval revision in the new entry's provenance. A Regulated QC
destination requires independent approval even when the template comes from another
project. The edition supplies the layout, with the chosen section date and fresh block IDs.
When the template specifies a protocol, the entry also pins its current effective version
in the running project. The entry follows its own project's review procedure.

An issued entry keeps its edition pin after supersession, retirement, or a change in
sharing. The receiving project's readers can retrieve that exact form. Informal reuse by
copying an existing entry remains available. The controls support electronic issuance of
traceable blank forms under [FDA data integrity guidance, question 6](https://www.fda.gov/media/119267/download)
and [MHRA data integrity guidance, section 6.7](https://assets.publishing.service.gov.uk/media/5aa2b9ede5274a3e391e37f3/MHRA_GxP_data_integrity_guide_March_edited_Final.pdf).

#### Template edition screens

Editions are numbered in creation order within their family, counting every edition,
including archived and purged ones. An edition's number therefore never changes. The
editions list is for the owning project only, newest first. Each reader sees only the
editions they may read. Managers can read drafts and submissions. The chosen procedure's
approver role also reads submissions. Another project sees only the edition it can start
from, so it gets no editions list. Every exact edition read also names the edition
currently in use, if any.

A template's page shows its edition number, where its review has got to and what comes
next. A draft links to its record's page to be signed there. That page carries the
Signatures and States sections, and signing goes to the identity provider and back. The
latest published edition offers its managers the next edition. That draft starts as a
copy and opens for writing. If a draft already exists, the page links to
it instead of offering a second one. The edition in use can be retired from its page. The
dialog sets its availability to retired with the required reason, as the States section
does. Changing a draft returned for correction asks for the reason the server requires.

The library lists each template once, by the edition that stands for it. By default it
shows the current edition of each template in use and the drafts its reader may see. A
filter lists the retired templates, each by the edition retired, with when, why and by
whom. Another filter lists the archived drafts. A search of the templates in use finds
retired ones too, marked Retired, and an earlier published edition's ID finds its
template. A retired template's page says when, why and by whom first, and offers its
managers a new edition. Read from a project it was shared with, a retirement doesn't name
the person. Another project's edition is listed only where it could start entries. "From a
template" offers only editions that can. Template editions also appear in their type's
table, under the reading rules above, so the sidebar's count matches the list (ADR 0176).

Any two editions can be compared. Each new edition gets fresh block IDs, so the comparison
matches blocks by their content in order, then pairs blocks of the same kind that sit
between matches as edits. It also shows changes to the title, the kind of entry it starts
and its protocol. An entry started from a template shows the edition and revision it
pinned. If another edition is now in use, the entry says which and links to it. There is
no upgrade path: an entry keeps the edition it was issued from, as decided above.

Benchling uses [Notebook templates and Template Collections](https://help.benchling.com/hc/en-us/articles/39939099777933-Configure-Notebook-templates-and-Template-Collections)
to standardize how entries start. SciNote uses a [protocol repository](https://www.scinote.net/product/protocol-sop-management/)
with versions that can be used in individual work.

## Implementation of 62v

A notebook entry can hold a result table as a document block. The author chooses a
concrete record type, puts its fields in column order and can choose an input UCUM
unit for a quantity column. A table can name an earlier step block in the run's
editable document. Each row has a client-generated UUID that stays with it across
autosaves. The check operation accepts unsaved input and returns row IDs, column
positions and reasons. It shares the spreadsheet import's mapping, cell conversion,
reference lookup, batched type and rule checks, and unique-value checks (ADR 0178).

Submitting uses the saved edit, the entry's ETag and an `Idempotency-Key` header
for that edit. The table keeps one submission ID and each row keeps its UUID. The entry's row lock serializes
autosaves, submission and signing. The first attempt records one submission event.
Each successful record and its append-only source link commit together. The link
names the originating entry, edit, block and row, and remembers the record revision
and its registry entry revision where applicable. The spreadsheet's file importer
commits a whole file at once. The notebook uses the same checking pipeline and saves
through the ordinary entity writer with a savepoint per row so it can report failures
while keeping successful rows. Where a registry identity already has a project record,
capture refuses the row so each submitted result has one source.

Authors can correct failed cells in the draft and submit the new edit with a fresh key.
A completed table keeps its column order and source rows. Subsequent corrections
follow the result record's own correction procedure. A notebook's signed or locking
review requires completed result tables. The review shows the originally captured
revisions, and its electronic signatures cover their content hashes (ADR 0333).

## Implementation of 62aj

A mention block names a record, worker run or file by ID. A record block also displays
a preview of the target and its files. The preview follows the target while the entry is
being written. A signing or submission checkpoint pins each record block to the revision
Iki read, including the registry entry revision for a registered record. A file is already
an immutable version. For a worker run, Iki saves an immutable, hash-addressed snapshot
of the run's status, times and verified artifact metadata. An entry's signature covers
these pins as part of its document. A later target revision changes the preview's
`newer_version_available` flag and leaves the signed notebook unchanged. Pins are Iki's
alone: one a client sends with a save is ignored, and an ordinary save leaves each record
block unpinned. The draft says when signing waits for a signing checkpoint, even with
nothing pending, as after a checkpoint that didn't pin, and that checkpoint needs no other
change to go through.

A mention can also be typed with @ in an entry's text. Its span names the target by ID, and
its text is `@` with no marks, so the stored document never carries the target's name: each
reader is shown it as they can open it. A text block's mentions count as the block's
references. Each one its writer adds needs a target they can read, and one the document
already had stays when they lose access, as a block's link does. The reverse lookup finds
mentions in text through a GIN index on the body's prose. Starting from an entry copies its
method text's mentions that the new writer can read. Templates and protocols take no
mentions, as they take no reference blocks.

The references API resolves targets and attached files for the caller. A block remains
visible when its target is private, with no resolved target data. The reverse lookup lists
the notebook entries whose latest numbered revision mentions or embeds the target. It
requires current access to both the entry and the target. Pending autosaves are available
to readers of the notebook's owning project through the draft API. Each reference names its
block and its target's ID, so a reader who can't open the target still sees where it is.
A record's Overview reads the first entries that mention it, beside its lineage.

### File blocks and working tables

A notebook file block names an ordinary project file by its immutable ID. The
file can come from an upload or in-place registration. Replacing it keeps the
block ID and caption. The earlier draft edit and numbered revisions preserve
the original ID, and ordinary file evidence binds its checksum when signed.
File blocks show the records imported from their file. Records link back to
readable file blocks through that provenance, including earlier versions
of a replaced block. The signing checkpoint stores the record and registry
revision pins. An explicit import origin takes precedence. For an action
with one file parameter value, a creation can also be traced to that single
file when the action supplied no file origin for the result.

A plugin can declare an opt-in file trigger with `on: file_added`, a qualified
`format` and the `file_param` that receives the file ID. It uses the project
Admin's existing trigger authority and the ordinary run, approval and scan
gates. Ordinary uploads and registrations record eligible firings with creation
of the project file. Attaching and replacing an existing file reuse its ID.
Worker uploads use the existing run provenance path, so triggered actions do
not fire one another through their output files.

Working tables and named working values are blocks in the notebook document.
The tables keep stable row IDs, named columns, optional UCUM units, and
actual-minus-planned differences in the actual column's unit. Record cells
refer to records the project can use. At a signing or submission checkpoint
Iki resolves their record and registry revision pins and reads those exact
values for calculation. The author can preview results on the server before
saving them. A checkpoint refuses missing or different submitted values,
then stores the results it calculated and the exact formulas the reviewer
sees alongside them.

Formulas take decimal literals, per-row columns, values named in the same
entry, and a numeric field of a record named in the row. Arithmetic supports
linear UCUM quantities. The operations are addition, subtraction,
multiplication, division, sum, mean, sample standard deviation and
rounding half to even. The editor's expression worker and the server both read
formulas with the bounded grammar in iki-wasm, following ADR 0090. The notebook
schema and editor use the same working-table limits. Whole-number literals
with leading zeroes are allowed only when all digits are zero, so `007` is
refused and `00`, `007.0` and `007e0` are accepted. Function calls accept a
trailing comma after an argument. A parenthesized name can identify a record,
so `(sample).concentration` and `sample.concentration` read the same field.

The parser returns decimal text and an expression tree. The Python evaluator
uses exact rational arithmetic through linear UCUM conversions and computes
the standard deviation square root with fixed precision before converting
each result to a JSON number. Using the same evaluator for preview and signing
preserves those results.

In the editor, a file block is inserted by choosing project files, including files
registered in place, by uploading, or by dropping files on the entry. An upload is a
draft until a save holds it (ADR 0342). Replacing the file keeps the block's ID and
caption. Autosave keeps the replaced file rather than discarding it as a removed
attachment. The block's versions list each file it has held, with the edit that first
saved it and the revision that first kept it, and any of them can be put back. A file
block shows the name, size and SHA-256 checksum of its file, and a preview where Iki has
a viewer for its format. It also lists the records imported from the file and the runs
the file started, with their status. These lines take their height when the document
first shows, and the details sit behind a disclosure, so nothing under the block moves
as they load.

A working table is edited as an ARIA data grid: one tab stop, arrow keys between
cells, Enter and Tab to commit, Escape to cancel, and Shift to select ranges. Ranges
are copied, cut and pasted as tab-separated text through a hidden text area, which
works the same in each browser without a clipboard permission. A column's unit is
chosen from `GET /notebook-working-units`, which groups linear UCUM units by what they
measure, shows them as symbols and saves them as codes. Each unit comes with its exact
factor, so an amount typed with a unit, such as 0.5 mL, goes in a column of μL as 500,
converted exactly and rounded once. A column with no unit, or one of another kind, holds
what was typed and says where its unit is set. A record goes in a cell
through the @ picker used for mentions. It is checked against the preview first, so a
record the project can't use never holds back saving. The formula bar offers columns,
named values, a record column's numeric fields and the allowed functions as they're
typed, and describes the formula's errors in place.

The editor sends a table to the preview after typing pauses, never on each keystroke,
and only when what it would send has changed. The preview calculates every cell it can
and answers with `problems` for the rest. Each problem carries a pointer into
the request, a detail for the author and a stable kind. A row waits when
it needs an input (`needs_input`). If the selected record's numeric field
is empty, the calculation has a `missing_entity_value` problem. A formula
that can't be read or resolved produces `bad_formula`. Arithmetic and unit
errors produce `calculation_fault`. The editor reads only the kind, never the
detail's words. A cell that needs input shows a dash and a neutral note naming the
blank number, record or named value, and its row counts as needing values. Every other
kind marks the cell invalid and counts it as a value that can't be calculated, with the
detail beside the cell and in the formula bar. For a record's empty field, the formula
bar also says to fill it in on the record or choose another. A malformed request is refused. Opening
an entry leaves the signed results as they were. When a signing checkpoint refuses different
values, the editor marks the cells, keeps saving the draft, and offers Recalculate to
take Iki's values. After a signing checkpoint, the record revisions it pinned are
shown in their cells.

An entry's Overview lists the later entries that used what it made, as `used_by`, with
the rest at `GET /notebook-entries/{ref}/used-by`. What an entry made is the records its
result tables submitted and its file blocks imported, and the records one step down
their lineage, followed through a registry entry where lineage names one. A later entry
used them if it mentions or shows them, names them in a working table, or made records
from them. The entry's own blocks don't count, and the list includes only entries and
records the reader can open.

Template managers can create an edition draft from the dilution series, PCR master mix
or sample normalisation starter. The draft follows the project's template approval flow.
Only a current, approved edition can supply its working table layout and named values to
a new entry. Rows and evidence are supplied in the entry. Notebook search includes literal
prose, captions and attachment names, with file names filtered by the caller's current access.

## Implementation of 62w

### Work done from a step

A step block in an entry is where its bench work starts. An Editor of the entry draws stock for
the step and launches its analysis from the step's own menu, whether the step is required or
optional. Each is the ordinary operation, a draw from a record's amount (ADR 0139) or an action
run or batch (ADR 0042), sent with a `step` naming the entry and the step's block ID.
The client sends its key in the `Idempotency-Key` header (ADR 0414). A draw goes into the entry, so the entry's
receipt of it in `material_draws` names the step too, and the entry's signature covers it. A
run from a step runs in the entry's project.

Iki records the work against the step in `iki_notebook_step_work`, in the same transaction as
the work. A retry within 24 hours sends the same key and reads that work. While the first
request is running a retry gets `409 in_progress`. A different step or record under the
same key and operation gets `422 idempotency_key_reused`.
The web keeps a draw's key for the life of its dialog, and a run's in the run form's
address, so a reload resends the same one. The MCP tools `draw_amount`, `run_action`,
and `run_batch` accept the same `step` object and a separate `idempotency_key` argument. To create and send a request in one
operation, `create_entity` accepts `step` and `send_to`. These tools call the same
REST routes and record the authorizing person and the agent on the work.

Work is recorded only while the entry can change. A locked or released entry refuses it, as it
refuses any change: a later draw for its work goes through an amendment (ADR 0361). The table
is append-only. Each row names who did the work, through which agent and client, and when, and
`notebook.step_work_recorded` records it in the entry's project's audit trail. The step lists
what it did beneath it, from `GET /notebook-entries/{ref}/step-work`, for everyone who can read
the entry. A drawn record or a run a reader can't open is named as such.

### Request lines

A request type names its physical material in `request: materials`. When the request is sent,
Iki gives each sample it carries a line of its own in `iki_request_line`. A sample named
alone is its own item. A plate, rack or box named on the request is one item, and its lines
are what each of its positions holds as it's sent: the container's revision, and the
position as the container names it (A1, or 17 in a numbered rack). A container inside it is
opened in turn, three deep at most, so a rack's boxes give their tubes. What the container
carries is linked into the service with it, checked as anything sent is (ADR 0067), so the
service can read and report on each sample. Moving a tube afterwards changes nothing sent.
A record named twice gets one line. The first-party request type's `tubes` take boxes and
racks as well as tubes.

A line's state is the service's: expected, then received or rejected, in progress, failed,
released, or withdrawn.

- **Receiving.** A receipt (ADR 0180) receives the lines of each record it checks.
  - Matched or damaged makes them received; damaged keeps its note as the line's reason.
  - Rejected rejects them, with the receipt's note.
  - A missing record's lines stay expected, for a later receipt.
- **By hand.** Material the type doesn't receive with a receipt is marked received by hand.
- **Work.** The service's Editors then mark lines in progress, or failed with a reason. They
  can also reject an expected or received line, with a reason.
- **One change for many lines.** One change sets up to 1,536 lines, all or none. Each line is
  sent at the revision last read, and a stale one refuses the whole change. A line already in
  the state asked, for the same reason, is left as it is, so a retry after a lost answer
  records nothing twice.
- **Release.** Released is set only by releasing a result. The result's material is followed
  to the lines it covers, through aliquots and draws as coverage already is (ADR 0149): a
  sample's own line, or each line of the container it names. Each of those lines links to
  the result at its released revision in `iki_request_line_result`. Every line not yet final
  is then released. Coverage counts each sample a container carried as a requested
  material while its line isn't withdrawn, so a per-sample result may name a tube that
  travelled in a box.
- **Withdrawal.** A material the asking project takes off a sent request withdraws its lines.
  New material it names gets new lines, numbered on.
- **Final states and delivery.** Rejected, failed, released and withdrawn are final. A
  request with lines is delivered once each line is final. A rejected or failed sample no
  longer holds delivery up, because its reason is the answer, and sending it again is a new
  request.

Each change appends a `RequestLineEvent` with who made it, through which agent, and why, or
with the receipt or result that made it. A change made by hand is also audited as
`request.lines_changed` in both projects.

Both sides read a request's lines, in the order sent, from `GET
/entities/{ref}/request/lines`. The answer counts the lines in each state, and says which
states the reader may set. The service sets them with `POST
/entities/{ref}/request/lines/state`.

A sample's page lists the requests it went on in "Sent to services": its state, its
position and its results, from `GET /entities/{ref}/request-lines`. The record's Overview
carries the first page of that list. The request's page lists the lines in a Samples table
under the request. The service chooses lines there and marks them received, started,
rejected or failed. A disabled action says why.

### Sending a step's samples

A step's samples go to a service from the step's own menu, through the request type's
ordinary new-record form, offered for a request type with `materials`. The form's address
carries the step and its key, as the run form's does. `POST /entities` with a `step` and
`send_to` makes the request in the entry's project and sends it to that service in one
transaction, and records it against the step as work of kind `request`, once per key. A
retry within 24 hours reads the request already sent and keeps the original status. Anything that would
refuse the send, such as a service that doesn't take the type or a sample the project can't
share, refuses the whole call, and nothing is made. The step's problems are reported at
`#/step`, and the request's values' at `#/values` as for any new record.

The step lists the request it sent, with its service and how many of its lines are in each
state, so the entry shows where each sample is until its results are released. The request
names the step it came from, to anyone who can read the entry: the Samples table on its
page says "Sent from the step … in" and links to the entry, from the lines' `from_step`.
Each released result is linked to its sample's line, so the result, the sample and the
entry's step reach each other.

## Amendment of 2026-12-06 — working tables have text columns, and result tables say their decimal mark

Browser QC found that a working table couldn't hold a label. A purification's
fractions are named E2, B7 or "Superdex 75 peak B", and the only way to record them was
to number them 2, 3, 4, losing what the bench wrote. The default first column was even
called "Item", inviting text the table then refused.

- **A working table column has a type: number, the default, or text.** A text column
  holds labels of at most 200 characters on one line, or records chosen with @, as a
  number column without a unit does. It has no unit, formula or planned column, and it
  can't be another column's planned amount. A formula that names it as an amount is
  refused at the columns, saying which column holds text; a record's field in it
  (`fraction.concentration`) is a number, as in any column of records. Text in a
  number column, or a number in a text column, is refused at its cell. Keeping labels
  out of arithmetic, rather than coercing them, means a formula's result never depends
  on how someone happened to type a label.
- **A new table's first column, Item, is a text column.** It still takes records, so a
  master mix's reagents can be chosen as before.
- **Text cells are searchable as passages** (ADR 0363), as an entry's other literal text
  is, once checkpointed. A working table's numbers aren't passages: they're bench
  arithmetic, not captured results.
- **Units for absorbance and centrifugation.** The working units add a molar extinction
  coefficient, L/(mol·cm) and L/(mmol·cm); a mass one, mL/(mg·cm); and relative
  centrifugal force, × g (UCUM `[g]`, 9.80665 m/s²). With them an A280 concentration is
  `a280 / (epsilon * path)` in μmol/L, or that times a molar mass in mg/mL, with its
  units checked as any other formula's are. Formulas still take decimal literals only:
  a constant with a unit is a named value.
- **A result table says its decimal mark.** Typed cells are read as an import's are
  (ADR 0178): a number that reads two ways, such as 1,234, is an ambiguous problem
  until the table says whether its numbers have a decimal point or a decimal comma. The
  table asks in place, beside the cell, and keeps the answer as its `decimal`, so its
  reviewers read the numbers as its author did; it's fixed once a row is submitted, as
  its columns are. A group of thousands never starts with 0, so 0.811 reads one way
  without asking. A working table's cells hold numbers, not text, and are shown with a
  decimal point: a point there is always one, a comma is read where it can only be a
  decimal comma (12,5) or thousands (1,234.5), and 1,234 is refused, saying both
  readings.

## Amendment of 2026-12-06 — a note needs no method under Regulated QC

The method rule applies to experiments, as the decision says: a regulated experiment
cites its method or writes one with the reason there is none. Version 3 of
`iki/core.notebook_review` asked every entry for a method, notes included, and a note
shows no Method panel, so a note under Regulated QC could never be submitted. Version 4
asks a note only for its evidence, and the notebook review starter applies it. Entries
pinned to version 3 keep it and its rule, as every pinned procedure is kept. A project
that chose version 3 keeps making entries under it until its Admin applies the starter
again.

## Amendment of 2027-01-01 — a block the editor can't save yet

The editor holds a block it can't save as it is, such as a working table with a cell that
isn't a number, an image still to upload or a section without a heading. An autosave sends
a held block as Iki last saved it, or leaves it out when Iki never had it, and saves the
rest of the document.

- **A block is known by its ID.** A block keeps the editor key it was made with after Iki
  gives it an ID, and so does the copy this browser keeps of unsaved typing. The editor
  matches blocks by ID wherever it has one: the saved version a held block is sent as, and
  the merge with another person's save. Opening an entry again, with a held block brought
  back from this browser, removes nothing from the entry. The person corrects the block in
  place, and that save goes through. Iki still refuses a block ID its draft doesn't have,
  and a block another person removed meanwhile stays removed.
- **A revision has only what's saved.** While a block is held, the editor names it and
  says a revision has only what's saved. The Signatures card names it too, in place of
  saying the revision has everything written here. On that page, the signing checkpoint,
  Sign and naming a reviewer wait until the block is put right. The editor's own
  checkpoint and autosave go on with the rest. A reviewer on another page reads the
  revision as Iki has it.
