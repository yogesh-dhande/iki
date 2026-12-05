# 0361. A released notebook entry is corrected by signed addendum

- Status: Proposed
- Date: 2026-12-04
- Roadmap: 62x
- Refines: [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md),
  [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md),
  [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md),
  [0343](0343-inspection-copies-use-the-packs-frozen-evidence.md)

## Context

A released entry is evidence of what the signers saw and concluded. A scientist who
discovers an error needs to preserve that evidence and publish a corrected conclusion.
An ordinary field correction records who changed a value, why and when in the revision
history. A return for correction during review uses the procedure's existing transition
and starts a fresh review cycle on the same record. A post-release amendment has its
own text, review and signed conclusion.

## Decision

### Start from a signed release

An amendment is a new notebook entry of the same type and in the same project, opened
through an explicit amendment operation. The caller must be active, able to read the
source and allowed to create and edit an entry of that type in the project. The source
must be the current signed conclusion, in the final locked state of its pinned review
flow. The caller supplies the revision they read through `If-Match` (ADRs 0289 and 0300).
The server checks the release and creates the draft in one transaction with the source
locked first. A stale revision gets 412. A competing draft or an already amended source
gets 409. The database enforces one direct amendment per source. A returned draft
can be revised and resubmitted as that same amendment.

The draft starts at the first state of the source's pinned procedure and flow, even if
the project has since chosen a different procedure. Its addendum explains what changed
and states the corrected conclusion. The source entity ID, exact release revision and
nonblank reason are immutable server-set data and are part of the amendment revision's
signed content. It starts with its own addendum body and carries no source signatures,
draft edits, requests, material draws or results. Evidence cited in the addendum follows
the usual rules for references and signing. Ordinary creates, copies, edits and worker
outputs have no ability to set or replace the amendment relationship.

### Review and release

The addendum follows the pinned flow through the normal notebook checkpoint, lock,
review and signature operations. The procedure supplies the same signer requirements,
roles, ordering, independence and meanings as for the original. Each slot needs a
fresh signature from an eligible person. A carried signature on the original keeps
its meaning, evidence and verification. A signature already carried at a completed
amendment stage also remains evidence of that stage. If a signer is disabled while
their signature is pending, the ordinary eligibility recheck lapses it before it can
carry. A disabled assignee must be replaced through the existing review assignment
rules. The stage waits for an eligible signer and the published conclusion remains
the original until the addendum completes release.

The source's revision, values, state and signature documents stay intact. The signed
addendum points back to the source release. The forward link is derived from the
amendment record. Readers see an in-progress amendment separately from the released
successor. The last released version in the chain is the current conclusion. A later
amendment starts from that version. Starting and releasing an amendment records both
version identities in the audit trail, with the actor and reason. Existing review
notifications and identifier-only realtime updates refresh the affected views under
the usual access checks (ADRs 0025, 0030, 0129 and 0336).

### Read and carry the chain

The API exposes the exact version addressed, its signatures, the readable predecessor
and successor, and which released version is current. Review drafts and every link
are subject to the permissions on their target. An unreadable version or link exposes
no identifier, content or draft status. Search and its downloads identify historical
and current hits without substituting another revision's text. A direct historical
link still opens the historical revision. Comments and mentions remain anchored to
the version discussed under 62aa and the amendment to ADR 0018.

Data exports and bundles include the links, reasons, released version identities
and signatures under the existing visibility and history rules. The bundle validates
and restores relationships against exact revisions and preserves signature proof.
An inspection pack freezes amendment links and current status with its other evidence.
The PDF renders the same frozen links and state as the signed manifest, including
the existing treatment of evidence that cannot be included (ADR 0343).

Run references retain the notebook entity ID and revision actually used. New run
inputs and evidence record that pin as they are resolved, and historical references
report the pin wherever it was recorded. Resolution of a registered identity still
follows ADR 0324. The notebook is a project record and its amendment links supply
context alongside the original run reference.

### Machine access

MCP reads the same version and chain as REST and starts an amendment through the same
permission checks, revision precondition and validation. Writes record the MCP client
and the authorizing person through the existing channel (ADRs 0013, 0049 and 0072).
The signer's own reauthentication remains required. For comments, 62aa owns the REST
and MCP thread operations. A machine can address the exact version through those
operations with the same visibility as a human reader.

## Pull request slices

1. **Amendment lifecycle and REST.** Ship the immutable source and reason, guarded
   draft creation, inherited review, release chain, audit and realtime refresh.
   Test conflicting starts, signature and permission checks, and original proof.
   **UI follow-up** Add a revision-aware amendment action and show the in-review addendum
   and released chain beside the exact signed version being read.
2. **MCP and discovery.** Expose REST parity in MCP and surface version status in
   search and search downloads. Test delegated attribution, token scope and historical
   search hits. **UI follow-up** Label historical hits and link the current conclusion.
3. **Exports, bundles and inspection copies.** Carry the chain through archive
   verification and import, and pin it in the inspection PDF and manifest. Test
   round trips, a release during export and omitted evidence. **UI follow-up**
   Show chain completeness on export results and link to the included copies.
4. **Run provenance.** Expose the exact notebook version used in run evidence and
   test that releasing an amendment leaves the run's pin intact. **UI follow-up**
   Link to the version used from run inputs and results.
