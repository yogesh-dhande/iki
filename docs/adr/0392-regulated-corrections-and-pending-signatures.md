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

## Consequences

The revision pipeline checks the locked records before writing, including
bulk edits. The reason is trimmed and kept on the revision alongside the
author. Web, REST, MCP and run writers share this check. Clients can ask
for the reason using the record's edit, correction and archive permissions.
The server checks again at save time because another person can sign
between opening the form and saving it.

Before starting work, a run checks the saved values of the fields it
declares it will update. Batch and workflow launches check all their
targets. A step checks again when its inputs become known. The person's
reason travels with the work. An automatic description of a trigger or
workflow step cannot supply that reason.

The edit flag includes signatures that cover facts shared through a
registry entry. A change to a project-only field leaves signatures on
other projects' records alone. On a notebook entry the same rules apply
to changes saved in the draft and to checkpoints. A signing checkpoint
that only pins references leaves the author's text unchanged. Reasons
for a returned entry or a pending signature still apply.
