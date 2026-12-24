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

### Project scope

A project's Admin can turn on regulated corrections. Applying the
Regulated QC starter flow does so as part of the same reviewed change.
Research leaves the setting alone. Only an Org Admin can turn it off.
Each switch needs a reason. The project shows who last switched it and
when. The audit event records that person, any agent acting for them,
the old and new settings and their reason. A service account acting for
itself cannot switch it.

New and existing projects start with the setting off. Switching it
applies to future changes to every record the project owns, including
records already there, of any type. No previous revision, signature or
review pin changes. A regulated pin still protects its record under
ADRs 0302 and 0370 even after the project switches off. The project
setting concerns corrections only. It does not choose who signs or
change a procedure's rules about who may lock or release work.

A shared link leaves ownership alone. A record moved to a new owner
follows the destination from then on. A shared registry fact is protected
if any project with a record of the entry is regulated. A local field
follows only its own project. Registrars still explain all fact changes.
The writer reads the current setting under the record or entry lock and
holds shared locks on the relevant projects through the write.

A bundle preserves the original history, including any reasons. The
destination's rule governs subsequent corrections. Importing records
cannot turn that rule off. A deployment move also carries the source
project's setting in its signed manifest. Where the source requires
regulated corrections, the destination keeps that protection in the
transaction that imports the project. The confirming admin's reason
explains the switch. Older manifests make no change to the setting.

### Recording the configuration for qualification

An Org Admin or Auditor can keep a dated report with the lab's
qualification packet. `GET /api/v1/qa-configuration` returns one
private, non-cacheable JSON document. A token needs organization-wide
access and read scope, plus admin scope if relying on the Org Admin role.
This grants access to the listed policy metadata even for projects the
reader cannot enter. It confers no access to their records. Reasons,
membership lists, identity provider addresses, backup destinations,
credential material and diagnostic messages stay out.

The report names the running release, build revision and plugin lock
digest where available. A read-only snapshot covers the database reads.
Admin → QA configuration, at `/admin/qa-configuration/`, shows it to the
same two roles. The page reads the report once and saves the response's
own bytes, so a later change cannot alter the download. Its `schema_version` is 1. Readers tolerate new
fields. A lab can request another copy after a change to compare the two.

The report lists the correction setting separately from review choices,
including for archived projects. It gives the ID and recorded name of
whoever last changed the setting. A later rename leaves that name alone.
A missing name is shown as unknown, keeping email addresses private.
A preset names the starter and version
offering a flow. An active choice names the type it was made for, its
source and the roles chosen for its slots. For each reviewed type, use
the project's resolved override if present, otherwise the deployment's
resolved default. Both already account for type inheritance. A record
that follows a reference takes its pin from that record. Requests take
the service's choice at send time. These choices describe new pins.
Inspect an existing record's history for the pin actually used.

Other sections give the deployment's session limits and activity rules,
signing assurance, file scan policy, artifact retention including action
overrides and the live minimum, and the fixed notebook draft window.
For fresh sign-in after inactivity, the report separates the request
policy from each current or previously enabled provider's last observed
answer. The source is the successful sign-in event and its time. A provider
with no such observation shows unknown. See [ADR 0153](0153-only-what-a-person-does-keeps-their-session-open.md).
A deployment setting reports the value in force even if it equals a
shipped default. Equality cannot tell who supplied it. For measured
recovery settings see [ADR 0366](0366-backup-health-is-shown-and-told-against-targets.md).

### What needs a reason

In a regulated project, or for data protected by a regulated pin,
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

Taking work uses the same rule. Filling a vacant assignment or adding
a name to a list leaves the previous values intact. Replacing a former
assignee needs a reason in regulated work. A pending signature on the
record or a lifted lock requires one for any take. The server lists
the assignment fields needing an explanation in `can.take_reason_required`.

Changing a protocol or template's sharing replaces an access decision,
including when the previous scope was implicitly private. A manual link
from a collected file to a record or run in a regulated project needs
the person's reason in the link event. Automatic links follow the
collection rule's recorded edition.

### Definitions approved as editions

A notebook template or protocol version is a document in preparation.
In a regulated project, correcting saved draft values requires a reason,
including on a specification version. Elsewhere, an author may revise
or clear a draft template or protocol without a correction reason.
Independent approval controls each regulated edition, and published
editions are immutable. Returning a submitted edition reopens its draft,
so editing it requires a reason. The rules for pending signatures,
archiving and restoring still apply. Once a notebook entry runs a method,
the entry records what happened and follows the notebook rules below.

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

The checkpoint keeps the revision author's own reason in `supplied_reason`.
An empty string means they supplied none. This distinction survives a
repeated reason, including one with line breaks. The inspection copy pairs
each reason with the edits and writers that gave it (ADR 0343). The
activity stream still publishes each change once.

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

Pass `reason` with a REST change or launch. MCP tools such as
`update_entity` and `run_action` take the operator's reason verbatim.
A sheet has one reason for its saved changes. A bulk file import uses
the launch reason for each correction to a matched record. A match
may only be known at commit, so a missing reason there refuses the
import as a whole. Creating a record needs no correction reason.
Use `PATCH /projects/{id}` with `regulated` and `reason` for a switch,
or `iki starter apply --reason` when setup will enable it.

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
