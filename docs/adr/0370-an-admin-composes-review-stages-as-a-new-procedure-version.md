# 0370. An admin composes review stages as a new procedure version

- Status: Accepted (amended 2026-12-06: a service account can't change how records are reviewed; a
  regulated flow's last step is an independent approval, whoever's role signs it)
- Date: 2026-12-06
- Refines: [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md),
  [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md),
  [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md),
  [0340](0340-a-review-stage-can-be-assigned-to-an-eligible-person.md)

## Context

A review procedure is a plugin's manifest (ADR 0301). A project's Admin chooses one of its
flows for a type, from a starter, and an Org Admin can set the deployment's default
(ADR 0302). To add a reviewer, run two reviews side by side, or put QA before a
second review, a lab had to write a procedure in a plugin of its own and deploy it.

Benchling lets an admin edit a review workflow's stages, and how many reviewers each
needs, from its settings. GitHub's branch protection sets the number of required
approvals and whose review is required. In a regulated lab the review procedure is a
controlled SOP. A change is versioned, attributed and has a reason. It applies to work
started after it, and never rewrites a decision already made.

Core already supports a state with several signatures, given on the same revision in
any order, with the state set by the last (ADR 0126). A procedure's state could declare
only one.

## Decision

**A parallel stage is a state with several signatures.** A procedure state may declare
`signatures:`, two to five, instead of `signature:`. Each has a meaning, a label, an
optional statement and `role`, one of the state's `set_by` slots
([ADR 0294](0294-a-manifest-says-each-thing-one-way.md)). Iki/v1 also reads the
earlier spelling `by` and compiles either spelling to the same signature.
All signatures must be given by different people on the same revision. The compiler adds a `distinct` guard
for that (`signatures.all(s, s.by != actor.person)`), and each signature is given by
whoever plays its own slot. The state's `independent_of` applies to every one of its
signers. An exclusion of `signers: [state]` naming a parallel stage excludes each of
its signers, not only the last one, through the `signers` that each history change now
carries. An authorship signature is the maker's alone, so a parallel stage can't hold
one or declare `maker`.

**A quorum is a number of signatures from one slot.** ADR 0126 sets a state once all its
signatures are given, so Iki has no "any two of these three people". "Two reviewers"
is two signatures from the reviewer slot: any two eligible, different people, as
GitHub's required approvals count works. Choosing who reviews (ADR 0340) treats each
signature of a parallel stage as a stage of its own (`reviewed`, `reviewed.1`). Each
stage can be assigned, and the same person can't be named for two of them. A return
for correction can be made by the assignee of any of the next step's stages.

**A regulated flow ends in an independent QA approval.** A flow is regulated when it's
Regulated QC, or when a procedure marked for GxP (`signing_assurance: second_factor`)
signs it. Its last state must have an approval signature, and that signer must be
independent of the record's creator, its editors and everyone who signed earlier on
the route. The validator checks this for every procedure. Every regulated flow Iki
ships already meets it.

**An admin composes a flow in the app.** The editor shows the flow new records of a type
follow in a place: a project, or the deployment's default. It lists the steps after the
first state, in order, with buttons to move each one. Each step has one stage, or
several in parallel. Each stage has a name, the lab role that signs it and what the
signature means. A step also says whom its signers must be someone other than: whoever
created the record, whoever edited it, and the signers of each earlier step. It can say
that its signers may return the record for correction. The flow diagram previews the
draft as the server would enforce it.

**One validation path.** The server turns the draft into a procedure manifest and checks
it in order: against the procedure's JSON schema, read by the same reader, with the same
procedure checks as a plugin's file, and paired with the type and every type that follows
it (ADR 0301). For a project, it also checks that the people who hold each role could
sign every stage, keeping apart those who must be different people. Each problem is
given in plain words with the step it concerns. Checking a draft saves nothing.

**Saving installs a new version owned by the app.** The version is installed as a
procedure of its own, `app/project_<project id>.<type>@<n>` or `app/deployment.<type>@<n>`,
with one flow. It keeps the edited flow's name, so a regulated flow stays regulated. It
also keeps what the editor doesn't show: each kept state's description, reason, lock
and on-edit return, the first state, the flow's guards on states it still has, and the
procedure's annotations. Removing a step that a flow guard applied to is listed among
the changes. It becomes the place's current choice for the type, through the same
choice ADR 0302 audits, with the slots bound to the roles the editor chose. Records
made from then on are pinned to it. Records already made keep the version they started
with, its flow and their decisions. A record's state panel says which procedure, flow
and version it follows, and the type and starter pages say who composed it and why.

**A plugin's procedure is copied, never edited.** The first composition from a plugin's
flow makes the copy, and the plugin's file and its installed version stay as they
were. Plugins keep declaring and upgrading their procedures, and starters keep offering
them. Applying a starter later replaces the composed choice, as any choice is replaced.
Its records keep the composed version.

**Who composes is who chooses.** A project's Admins compose its stages; an Org Admin
composes the deployment's default. Either is a person's act. Choosing, clearing or composing a
review procedure, or applying a starter, changes a controlled procedure, and the change
carries a person's name. A service account's own credential is refused with a 403 that
says so, even when the account is a project's Admin. This matches how the web app treats
it: it offers a service account no editing. An app or agent that a person lets act for
them, by consent or delegation, acts as that person and is named beside them (ADRs 0072,
0073). That person's roles and the app's both apply. No setup or seed automation chooses
procedures as a service account: the first-run setup and the dev seed act as a person. Anyone who can read the project sees the
stages and their history. Saving needs a reason, and the version the editor started
from. When the choice changed since, saving is refused (409
`review_composition_changed`) instead of overwriting another admin's version. A draft
with problems is refused with each one (409 `review_composition_invalid`). Each version is kept with who
saved it, when, why, the version it was based on and what changed, a sentence each. That
record is append-only, for every database role (ADR 0025). The audit log has the same,
with the procedure's full definition.

## Consequences

- A lab adds a second reviewer, a parallel statistical review or a reordered step without
  a plugin release, and every change is a version with its reason.
- The stages people see, the preview and the guards the server enforces all come from the
  same compiled procedure.
- An app-composed procedure can't use what a procedure file can and the editor doesn't
  show, such as several flows or moves of its own. A lab that needs those writes a
  plugin, as before.
- The deployment's default isn't checked against people, because no single project's
  members sign it. Each project that follows it is checked when its Admin composes its own.
- Assignment stage keys for parallel stages use a dot (`reviewed.1`). A state name can't
  contain one.

## Amendment of 2026-12-06 — the last step is an independent approval, whoever's role signs it

The rule above calls the last step of a regulated flow a QA approval. What Iki checks is
an approval signature whose signer is independent of the record's creator, its editors
and everyone who signed it earlier; it doesn't check which lab role signs it, since a
role is the lab's to name and no role is QA by kind. An admin can add a step after QA
releases a record, and that step is then the approval the rule asks for. The editor, the
validator's messages and the API say what's checked, and the page names the flow's last
step and asks for it to be the step that releases records, signed by the role that does.
