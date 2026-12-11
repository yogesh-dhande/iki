# 0042. A run records what was asked; jobs are its attempts

- Status: Accepted
- Extended by [0284](0284-run-inputs-say-what-each-record-is.md): each entity carries its lineage and roles, and an input can say what it reads
- Date: 2026-11-11
- Refines: [0040](0040-action-and-environment-manifests.md),
  [0041](0041-compute-templates-and-bindings.md)

## Context

A result in Iki has to say where it came from: who asked for it, which
entities at which revisions it was computed from, with which params, by
which code. Work can also be lost partway through, when a spot machine is
taken back or a worker dies, and be tried again. Labs need the record of
what was asked to stay one thing, however many attempts it takes.

## Decision

**An `ActionRun` is one request**, numbered `RUN-000123`. It records:

- the action, the plugin's version and commit, and a copy of the action's
  manifest as installed, so the record stays true after the plugin changes
- the project, who asked, how (web, API, MCP, a trigger) and why
- each input entity with the revision it read (`RunInput`, append-only)
- every param, with defaults filled in
- its status: queued, running, then succeeded, failed, cancelled,
  timed_out or rejected

**A `Job` is one attempt.** It is what workers lease, with what the attempt
needs (tier, environment, resources) and a lease token that changes on every
lease, so only the current attempt can report. A lost or interrupted attempt
becomes a new job, up to the action's retries. Client-tier jobs name their
owner, so only that person's own worker can take them.

**Everything is checked before a run is queued**, so no worker starts work
that can't be committed:

- the caller's role for the tier in the project: Editor for client and
  backend, Runner for container and vm
- that this deployment can run the action: its environment is bound on its
  tier (client-tier actions need no binding)
- each input is an entity the caller can read, of the input's type or a
  subtype, and not archived
- the caller can edit every entity the action updates. A run in your
  project can't change entities you can only read.
- each param fits its type and limits, and required params are given
- an action's named CEL `checks` hold over the inputs at their launch revisions and over
  the validated params, including defaults. Each check can have a `when` condition and
  connects its message to a param. The server returns that message as a field error.
- every declared output type that takes its review procedure from project setup
  can use the project's choice, an ancestor type's choice, or a deployment
  default (ADR 0302). A refusal names each output type that needs a choice
  and directs the project's Admin to Starters. The run form reads the same
  blockers from `GET /actions/{name}/output-review?project={id}`, shows them
  above Start and keeps Start unavailable until the project has a choice. A
  refusal at launch, after setup changed, shows in the same place.

`POST /actions/{name}/runs/check` and the MCP `check_action_run` tool preview the
declared checks before Start. These read-only calls use the launch role and
input visibility, current input revisions, and validated params. They return
the same param field errors as launch. When asked to consider adding an input
to the project, the preview checks sharing and reads the input as it would be
seen from that project. Start validates the revisions it pins when it launches.

The launch form asks for this preview once the person pauses typing, for one run
it could send. Each message shows on its field and is announced politely. Focus
stays where it is, and the form shows no summary. After Start refuses, its
messages stay until the preview answers for a changed launch. A batch has no
preview: Start checks its runs together.

This also applies to triggered runs and workflow steps. A workflow checks the
outputs of all steps it may launch before starting. Launch, approval of held runs,
and result import check the review choices as they stand at each stage. Output
records that follow a reference's pinned procedure are checked when their values
are known.

Entities created by a run belong to its project. Inputs may come from any
project the caller can read; the run records them as they were read.

**Running on several entities at once** makes one run for each
(`POST /actions/{name}/runs/batch`, at most 100). Each is an ordinary run
with its own record. The batch is all or none: every run is checked first,
and they're queued in one transaction under the same waiting-runs limit. A
problem with any entity queues none, and says which entity and why. A
half-launched selection would leave people working out which ones ran.

**Cancelling** takes the same role as running. A queued run is cancelled at
once. A running one is marked, and its worker stops it.

## Consequences

- Provenance can point at a run, and through it at the exact inputs, params
  and code behind a value (commit 21c writes results).
- Plugin upgrades don't rewrite history: each run keeps the action as it
  was.
- Run numbers come from their own sequence, created once and never dropped,
  like entity HRIDs.
