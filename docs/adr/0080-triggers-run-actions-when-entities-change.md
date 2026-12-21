# 0080. Triggers run actions when entities change

- Status: Accepted (refined by [0297](0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md): a value from the record's own values is worked out at every save, not by a triggered action); Superseded in part by [0310](0310-a-calculation-is-declared-on-the-action-that-keeps-it.md): rechecks, `watch_included` and calculation triggers are calculations declared on their action
- Amended by [0298](0298-a-plugin-can-run-its-dependencies-actions.md): `action:` may name a declared dependency's action; a recheck runs only its own plugin's
- Amended by [0311](0311-a-trigger-is-automation-and-its-shape-follows-its-event.md): a trigger is automation only, its schema a union on `on:`, which takes a list; `entity.updated` and `entity.state_changed` are both `changed`
- Amended by [0312](0312-triggers-and-notifications-select-events-the-same-way.md): a trigger selects its event as a type's notification does, with `on`, `field`, `to`, `from` and `where`
- Date: 2026-11-13
- Refines: [0013](0013-agents-via-mcp-oauth-approvals.md),
  [0079](0079-workflows-are-dags-of-ordinary-runs.md)

## Context

Some work should just happen. When a protein is added, its molecular
weight and isoelectric point should be computed. When a sample is
registered, its storage should be assigned. Today someone has to remember
to launch the run. Labs want such runs to start by themselves. They also
want each one to stay a person's run, recorded as started automatically,
and never able to loop.

GitHub Actions runs workflows on repository events. A repository's admins
choose whether Actions may run. Events caused by a workflow's own token
start no new workflows, which is how GitHub stops loops. Slack's workflow
triggers are added by people the workspace admins allow, and run as them.

## Decision

**A plugin declares triggers next to its actions.** Triggers live in
`triggers/*.yaml`, with `kind: Trigger`. They are named in snake_case and
qualified by the plugin (`protein.compute_new_protein_properties`).

- `on` is `entity.created` or `entity.updated`.
- `type` is an entity type; subtypes count too.
- `run` is one of the plugin's actions.
- `input` is the action's input that takes the entity. It can be left out
  when only one input can take it.
- `params` are fixed values.
- `fields` narrows `entity.updated` to changes of those fields, as
  GitHub's `paths` filter does.

The build checks that:

- the type exists and has the fields;
- the action takes an entity of the type in one input and needs no other;
- the params fit;
- the action doesn't run on the client tier, where nobody may be at their
  computer.

**Installing a plugin turns nothing on.** Each trigger is off in every
project until one of the project's Admins turns it on there
(`project.triggers.manage`). They can do that only in the web app; tokens
can't, so no agent can set up standing work in someone's name. Turning a
trigger on, or off, is audited.

**Its runs are the Admin's.** A trigger runs as whoever turned it on last,
and it is refused to an Admin who can't run its action's tier in the
project. Each run it starts:

- is an ordinary run, launched as that Admin with `via=trigger` and a
  reason naming the trigger and the change;
- is checked as any run they launched would be: their role, the project's
  budget, quotas, reuse of identical results (ADR 0057);
- waits for that Admin's approval on the container and VM tiers, as an
  agent's runs do (ADR 0013).

Approval requests name the trigger that asked. If the Admin's role no
longer lets the run start, Iki turns the trigger off, records why, and
tells the project's Admins. It never runs as anyone else.

**Firings are recorded with the change.** A change only fires triggers in
the entity's owner project. In the same transaction as the change, each
enabled trigger it fires gets a `TriggerFiring`: the entity, the revision
the change made, and the event. A task launches the run once the change has
committed. Task runners pick up any firing whose task was lost, each
minute. A firing ends in one of three states:

- `launched`, with its run;
- `failed`, saying why;
- `skipped`, when the trigger was turned off or the entity archived before
  it could fire.

Each project lists its triggers and what they fired. A run's page names the
trigger and the change that started it.

**What a triggered run writes fires nothing.** This is GitHub's rule, and
it is the whole of loop protection. A trigger can't fire itself, or set
off another that fires it back, however triggers are combined. Chaining
actions belongs in a workflow (ADR 0079), where the chain is declared and
reviewed. Changes made by people, their own runs, workflow steps and
agents fire triggers as usual. A bulk import's entities (ADR 0056) fire
nothing one by one: a trigger can't start a run for each of millions of
rows.

## Amendment of 2026-11-24 — rechecking an edited assembly

Changing the stated product or any part of the plan invalidates its verification in
the edit transaction. The record shows **Needs re-verification** immediately. A
pending or older check cannot authorize a transition on the edited plan.

The recheck is on by default. It runs with the editor’s existing permissions,
including the limits of the credential used for the edit. The firing and its run
identify the trigger acting for that editor and the revision that prompted it.
If evidence is unreadable, the record stays **Needs re-verification** and names
the evidence field that could not be checked. Someone with access can recheck it.

Only a project Admin can turn off automatic rechecking for that project. The
Admin supplies a reason. The audit trail records the Admin, trigger, project,
time and reason. Edits still invalidate the verification immediately while
automatic rechecking is off.

A calculation can also declare the fields it reads through pinned references.
When a named field changes, affected records show which calculation needs to
run again. Projects that enabled that calculation queue a new run for editable
records. Registry changes apply to every holder. Project observations apply
within their project. Filling a previously empty registry value can wake its
dependents because that value can be filled only once. A completed calculation
clears its notice after checking its input and evidence revisions.

Note of 2026-11-27: the build checks those reads. A calculation's trigger
(`on: entity.updated`, its action updating the record it's given, no `recheck`)
lists under `watch_included` every reference its input includes whose
entities have a value that can change, naming the fields it reads, which must
be fields they have and not states. A required, immutable value, or a lab
list's immutable fact, is fixed: naming it only says the calculation reads it,
and it never wakes one. A reference with nothing that can change needs no
entry. When the trigger lists `fields`, every reference its input includes is
among them, fixed or not: a move to a superseded entry's or lab list option's
replacement re-points even an immutable one (ADR 0115, ADR 0270). A recheck
can't watch references, since a change to what they name has no editor whose
credential could run it.

Note of 2026-11-27: a recheck can watch a record's registry facts (ADR 0115).
Any change to one clears the check's result on every record of the entry, in
the change's transaction, and each shows **Needs re-verification**. A holder
who fills the fact in by editing their record has the recheck run on it with
their credential. The entry's other records, and all of them when a registrar
changes the fact, had no editor in their project, so they wait for someone with
access to recheck them. A record whose state locks it, an archived one, or one
of a detached plugin keeps its result, and shows which check needs to run
again.

A fixed fact never changes, so what changes what a calculation read of it is
supersession (ADR 0143). A lab whose A280 method should calculate nothing
supersedes its option with one that doesn't; each record moved to the
replacement is flagged as needing its calculations again, and its trigger
fires where the project turned it on. Superseding alone moves nothing and
flags nothing, and neither does a label change. A record moved to its own
entry's replacement is that entry's record now: each record of the project
that reads through a reference to it is flagged, and fired where it's on.

## Amendment of 2026-11-27 — a firing whose launch keeps breaking

A launch can fail for a reason that has no answer for the lab, such as a bug.
Then the launch is undone and the firing stays `pending`, with the failure
counted and logged for the operator. The minute's sweep tries it again. After
five failures it ends `failed`, saying its run couldn't start and that the
server's log records why. No firing stays pending for good, and none holds up
the firings after it.

## Consequences

- Automatic work stays accountable. Every triggered run names a person, the
  trigger and the change. Its cost counts against the project's budget,
  and costly tiers still need a person's yes.
- Loops are impossible by construction, with no depth limit to tune. The
  price is that a trigger can't build on another trigger's output. That
  needs a workflow.
- A trigger whose Admin leaves stops, and says so, rather than quietly
  running under someone else.
- Scheduled triggers (cron, run as a service account, never overlapping)
  build on the same records ([ADR 0081](0081-scheduled-triggers-run-as-a-service-account.md)).

## Amendment, 2026-12-19. Authority at launch

Launching a firing locks the project's trigger through the authority check
and launch. A firing waiting for its task uses the enablement in force when
that task launches it. The firing, its approval request and the launch
event all reference that same append-only enablement event. Its actor is
the Admin who authorised the run and decides any approval. A handover
applies to subsequent launches. For schedules and arriving requests the
chosen service account remains the run's requester and the actor on its
results.

When a pre-authorisation covers the launch, the launch event names
both the enablement and the pre-authorisation, including the person
who set its budget ([ADR 0050](0050-agents-runs-on-costly-tiers-wait-for-approval.md)).
A new enablement needs its own budget.

A project bundle carries the authorising person and source event with each
settled firing. Iki marks imported authority separately. For existing local
firings the migration links the most recent enablement recorded by the time
the firing launched. Where no such evidence exists, the historical Admin
is unknown.
