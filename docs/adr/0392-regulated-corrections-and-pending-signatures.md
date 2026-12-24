# 0392. Regulated corrections and pending signatures

- Status: Accepted
- Date: 2026-12-19
- Supersedes the optional reason for these changes in [0035](0035-entity-revisions-provenance-and-edit-rules.md)

## Context

A scientist reading a regulated result needs to know why a recorded
measurement changed, including during preparation for review. A signer
needs to know why the revision they signed stopped counting. Filling in
the first measurements of a working record is ordinary data entry.

## Decision

Use the procedure and flow pinned to the record (ADR 0302). In Regulated
QC and procedures designated as regulated by the same rule (ADR 0370),
replacing or clearing a non-empty saved value, archiving a record and
restoring it each require a reason. Zero and false are saved values.
An empty field or collection can be filled for the first time. A save
that changes nothing makes no revision.

For a typed list, additions are ordinary data entry wherever they go in
the list. Each saved item, including each duplicate, must still occur in
the same order. Removing, changing or reordering a saved item requires a
reason. A JSON field is a single value even when it contains an array.

Under `effects.updates`, an action declares each input's replacement
fields in `fields` and the lists it only adds to in `appends`. At launch,
replacing or recomputing a saved value needs a reason. A list declared in
`appends` can be extended without one. At commit, Iki checks the full
proposed list against the locked record. Removing, changing or reordering
a saved item breaks the action's declaration and rejects the entire
output, even with a reason. A workflow that can replace a field at any
step declares it as a replacement.

In any flow, an edit that would lapse a pending signature requires a
reason, including an edit to the shared entry that signature covers.
A withdrawn signature or one already carried by a transition imposes
no such requirement. Research edits otherwise keep their existing rules,
including reasons for corrections after unlocking.

A person decides whether to enter an unsigned state that locks a regulated
record or to lift its hold. Agents can propose a change or request review.
A token or service account cannot make either decision. Signed transitions
continue through the signing ceremony. Research keeps its state and hold
permissions.

### Definitions approved as editions

A notebook template or protocol version is a document in preparation.
Its author may revise or clear draft contents without a correction reason.
Independent approval controls each regulated edition, and published
editions are immutable. Returning a submitted edition reopens its draft,
so editing it requires a reason. The rules for pending signatures,
archiving and restoring still apply. Once a notebook entry runs a method,
the entry records what happened and follows the notebook rules below.

A specification version has its own approval state and carries no
regulated review pin. Adding a pin would require deciding how this rule
applies to its drafts.

### Notebook entries

In a regulated notebook, match each block to the last numbered document by
its stable block ID. Match a result cell by row ID and column. Changing or
clearing recorded text, a file, a measurement or another non-empty value
needs a reason. So does removing a block that contains recorded values.
Adding a block or filling a blank value is ordinary data entry. Moving a
block unchanged leaves its values alone. The edit history records the move.

A writer may revise a value they have added to the pending draft until it
has stood unchanged for 24 hours. From that instant, changing or removing
it needs a reason. Changing or removing another person's draft value needs
one immediately. Iki uses the server clock and the time and author of the
edit that last changed that value. A later save elsewhere in the document
leaves both intact. Every autosave records the writer, time and changes.

At a checkpoint, Iki compares the draft with the numbered document and
accepts the reasons already recorded on its autosaves. An idle checkpoint
can file them together. Each reason remains with the edit that supplied it.
The autosave event names the edit and the affected blocks. The numbered
revision publishes each distinct reason once, including a reason supplied
at the checkpoint. The first numbered edit of an imported notebook is
recorded content under the same rule.

The numbered edit keeps the checkpoint writer's own explanation in
`supplied_reason`. An empty string means they supplied none. This distinction
survives a repeated explanation, including one with line breaks. The
revision's combined reason, the activity stream and the per-field CSV keep
their existing units of publication. The inspection copy pairs each
explanation with its writers using the numbered edit and its autosaves
(ADR 0343).

The next revision starts a new draft. A pending signature or a lifted lock
still requires a reason on each save and checkpoint. Submitted results keep
their protections.

The draft returns the reader's latest non-empty reason since the last
checkpoint as `pending_reason`. A person and each agent acting for them
have separate reasons. This field is empty when the reader has supplied
none in the pending draft. The editor asks for a regulated correction on
the server's refusal, so the draft omits `can.correction_reason_required`.

Protocol outcomes are numbered immediately. Marking a pending step Done
or finishing the remaining steps fills blank outcomes. Changing an
outcome in a regulated entry is a recorded correction. Its refusal names
the corresponding block in the entry. Deviations and skips still require
a reason. Only unrecorded document edits use draft authorship and age.

## Consequences

The revision pipeline checks the locked records before writing, including
bulk edits. The reason is trimmed and kept on the revision alongside the
author. Web, REST, MCP and run writers share this check. Clients can ask
for the reason using the record's edit, correction and archive permissions.
The server checks again at save time because another person can sign
between opening the form and saving it.

The activity log, its CSV, the audit stream and the inspection copy carry
the reason with the revision it explains. A protocol step event points to
the revision that records the reason for a skip, deviation or correction.
The record trail CSV repeats the reason on every field row of the revision
so a reader can review any field on its own. An inspection copy uses the
history selected at request time and the names recorded on each revision.
A legal hold protects the copy from expiry.

Before starting work, a run checks the saved values of the fields it
declares it will update. Batch and workflow launches check all their
targets. A step checks again when its inputs become known. The person's
reason travels with the work. An automatic description of a trigger or
workflow step cannot supply that reason.

The edit flag includes signatures that cover facts shared through a
registry entry. A change to a project-only field leaves signatures on
other projects' records alone. A signing checkpoint that only pins
references leaves the author's text unchanged.

The notebook editor sends the proposed document to Iki. A missing reason
returns HTTP 422 with `notebook_reason_required`, a pointer to `#/reason`
and every applicable cause with the IDs of the affected saved blocks.
The refusal leaves the revision and edit number unchanged. The editor
can send the same change with a reason. An intervening save still makes
the edit stale and an intervening revision still changes its ETag.
