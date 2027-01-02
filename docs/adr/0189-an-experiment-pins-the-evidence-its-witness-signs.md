# 0189. An experiment pins the evidence its witness signs

- Status: Accepted (amended 2026-11-30 and 2026-12-01)
- Date: 2026-11-22

## Context

A scientist follows a controlled protocol, records work in the lab's ELN,
draws material from lots and collects results in Iki. An ELN entry, protocol
or analytical result can change after a witness signs the experiment. A live
link alone cannot identify the evidence that was closed.

## Decision

An experiment names the external protocol and revision followed and the
external ELN entry and revision containing the notebook narrative. It records
sample references, dated observations and direct attachments. When the author
captures the results, Iki writes the concrete result IDs and their record
revisions into the experiment. For a registered result it also captures the
registry entry ID and revision. An update against the revision the capture
action read prevents a delayed run from overwriting a concurrent change.
[ADR 0188](0188-a-plate-read-keeps-the-wells-behind-a-fitted-endpoint.md)

A draw naming an experiment writes its movement to the source amount ledger
and appends the evidence to the experiment in the same transaction. The
evidence identifies the source, amount, unit and movement. The experiment's
revision advances, so a signature covers the materials used up to that
revision. A locked experiment refuses further draws. A failed update to the
experiment rolls back the withdrawal.
[ADR 0139](0139-a-records-amount-is-a-ledger-of-what-moved.md)

A research witness signs the recorded experiment. In regulated QC, the author
signs the submission, an independent reviewer signs the review and QA signs
the release. Each signature binds the selected result revisions, external
revision identifiers, material usage and hashes of the experiment's direct
files. The experiment retains the setup's selected flow in its signed content.
[ADR 0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md)

## Consequences

A witness can open the numbered result revisions even after newer values are
recorded. The ELN remains responsible for retaining and serving its named
revision. A lab that needs a rendition available inside Iki can attach it to
the experiment before capture and sign-off.

## Amendment of 2026-11-30 — a pin shows the record as it was at its revision

**Context.** The Evidence tab named a captured result by what it's called now, beside the
revision it captured. Renaming a result doesn't change the experiment, so a witness
signing after a rename read a caption the captured revision never had. The button opened
the right revision, but its label said something else. ALCOA+ asks that what a signer
reads is what was recorded.

**Decision.** A pin is a row with `record_id` and `record_revision`, and `entry_revision`
for a registered record, as Iki already checks a component's request to open one.

- **A record's read gives what it pins, as it was then.** `pinned` lists each record a
  pin names that the reader can open, with its HRID and its title at that revision (and
  its entry's revision). It's on `GET /entities/{ref}` and
  `GET /entities/{ref}/revisions/{n}`, in the web app and through MCP. A page of records
  leaves it out. A pinned record the reader can't open isn't listed.
- **A pin is shown as it was.** The Evidence tab and the record page's table of rows name
  a pinned record by its title then, beside its revision, and open that revision. Renamed
  since, it says so beside it: "Since renamed “Corrected caption”." Without its title then,
  it's named by its HRID alone, never by its title now.
- **A revision is named as it was.** A revision's read gives its `title` then. Its page,
  and a view showing a record at its saved revision, use it. A given signature's records
  open at the revision it was given on.

Pins, and the signatures binding them, are unchanged.

## Amendment of 2026-12-01 — the notebook keeps the experiment's evidence

The experiment is an `NBK` notebook entry (ADR 0335). A project can start it
from a reusable Experiment template and find it again by its entry kind. It
can name an outside ELN's entry and revision and an outside protocol's ID and
revision. A native protocol run keeps its independent publication pin and step
outcomes. A reference to another Iki entry can be a record block.

Dated sections hold observations. File blocks keep the original files and
their content hashes. Record blocks and mentions name the samples and results.
A signing checkpoint pins the revision of every record block, including its
registry revision where applicable. Result tables link the notebook rows to
the resulting typed records. Material draws write the source movement and the
receipt on the notebook entry in the same transaction. A signature covers the
checkpointed document, the citations and the draw ledger. The notebook review
roles staff the project's chosen review procedure.

Notebook review version 3 keeps the signed correction returns from version 2.
Regulated QC requires a native or outside method, or a written method and the
reason no established method exists. It also requires recorded or pinned
evidence before the author signs the submission. Research can witness a
notebook entry without those prerequisites. An outside citation includes its
identifier and exact revision in every flow.

## Outside citations at save time

A draft can already guide someone else's work. The notebook entry checks
each outside citation when the author saves it. The ID or URL identifies the
protocol or ELN entry and the revision identifies the exact text. A missing
part gets a message on its own field. Version 5 leaves this check to the
entry type in every flow. Existing entries keep their procedure pins.
