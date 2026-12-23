# 0380. A deployment's work moves project by project, under one signed move

- Status: Accepted
- Date: 2026-12-11
- Refines: [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md),
  [0378](0378-a-whole-project-moves-in-its-bundle-with-its-history.md)
- Builds on: [0345](0345-operators-can-replay-deployment-usage.md),
  [0360](0360-a-signed-installer-runs-iki-on-one-machine.md)

## Context

A postdoc runs Iki on their laptop: a plasmid prep project, an IL-6 ELISA
project, notebook entries, a signed record. They join a lab whose institute
runs Iki on a server. Roadmap row 62am says the work moves "as a bundle with
its history". ADR 0378 gave each project a whole-project bundle. This ADR is
about moving every project of a deployment, as one operation an operator
can start, check, resume and finish.

Four problems remain once each project has a bundle:

1. **Deployments have no identity of their own.** A bundle names where it's
   from by the environment's name (`IKI_ENVIRONMENT`). Every personal
   install is `personal`. Two postdocs' laptops are the same "deployment" to
   a server, and so is the server's own sample install. The name is used to:
   - trust a bundle's key;
   - label imported audit events (ADR 0378);
   - find placeholders' `imported_from`;
   - bind foreign signing keys to the deployment they sign for;
   - find "the latest applied import of that source project from the same
     deployment" (ADR 0378's re-import).

   With every laptop called `personal`, a key one laptop vouches for can be
   bound as another's, and one laptop's re-import can update another's
   records.

2. **Projects refer to each other.** An ELISA standard refers to the
   expressed protein's structure in the plasmid prep project. Imported
   alone, the ELISA project's plan counts that reference as missing.
3. **The source keeps changing.** A bundle is a snapshot. If people keep
   working on the laptop during the move, what arrives is already behind.
4. **A move is long and can fail half way.** Uploads drop. One project
   conflicts with something on the server. The operator must be able to
   retry without applying anything twice, and without unapplying what
   arrived.

Precedent:

- **GitHub Enterprise Importer** locks the source repository for the
  migration, and keeps a migration record with each repository's state.
  A failed repository is retried on its own.
- **GitLab direct transfer** moves groups with their projects in
  dependency order. Each entity has its own status, and a failed one
  doesn't stop the others.
- **Atlassian's cloud migration assistant** plans a migration, shows one
  review, then runs it. The source stays usable, and is frozen only at
  cutover.
- **Part 11 practice:** the migration itself is an auditable event on both
  systems. The receiving system records what it received and when. It never
  presents the history as if it had happened there.

## Decision

### A deployment has an ID and a label

**ID.** Each deployment's ID is the usage journal's `deployment_id`
(ADR 0345). It's created with the database and kept by upgrades. A restore
keeps it: a restored copy is the same deployment. No second identity is
made. ADR 0345 already gives this one exactly these semantics.

**Label.** The label is what people read: the organization's name, or
"Alex Rivera's personal Iki" on a personal install, with the host
(`Alex Rivera's personal Iki (localhost:8000)`).
The label is never cut, because signed files keep it. The bundle schema's
`deploymentLabel` sets the one limit, 500 characters, and moves and
imported events use it too. That holds the longest name and the longest host
and port Iki accepts. Iki doesn't start with a longer host in
`IKI_PUBLIC_URL`, and a bundle or move with a longer label is refused.

**Bundles carry both.** Bundles name the source's `deployment_id` and
`label` beside the environment's name.

**Matching uses the ID.** Each place in problem 1 matches the ID:

- `BundleImport.source_deployment` keeps it;
- imported audit events keep `origin_id`;
- foreign signing keys keep the `deployment_id` they sign for;
- re-imports match on `source_deployment`;
- trust may name a key by the deployment's ID
  (`IKI_BUNDLE_TRUSTED_KEYS=<deployment-id>=ed25519:…`) as well as by
  name. `iki-server bundle_key --public` prints the key in that form, and
  `iki move start` prints the source's.

What people read uses the label: placeholders' `imported_from`, origins in
the record view, imported runs' "from".

**Signed documents keep the environment's name.** A signature's document
names the environment it was made in. That's what was signed (ADR 0126),
so it isn't rewritten. The binding of a signing key gains the ID.

**Older bundles still read.** A bundle made before this ADR has no ID. It
is matched by its name, as before, and its plan warns about it:

> made before deployments had IDs … every personal install is `personal`.

A key binding with no ID that names this deployment's environment is
refused. The importer is told to export the bundle again.

### Moving is one move, with one bundle per project (B1)

**Where it's from.** An Org Admin starts a move (`POST /moves`,
`iki move start`). They must be the Admin of every project. Starting a move
does all of this:

- turns read-only mode on, with a reason naming the move and who started
  it;
- writes a whole-project bundle (ADR 0378) of each project except sample
  projects (ADR 0360), which stay. A project with no records yet still
  goes: its folders and audit trail are its history too, and a move leaves
  no project behind;
- once every bundle is written, signs a manifest (`move/v1`) with the
  bundle key.

The manifest holds:

- the move's ID;
- the source's environment name, ID, label, URL and key;
- each project with its bundle's file, SHA-256 and size;
- what each project refers to in the move's other projects (`refers_to`)
  and which projects it depends on (`depends_on`);
- the order the projects are applied in.

The dependencies come from two places. One is the references each bundle's
export found. The other is a new optional `Member.joins` hook, for rows that
join two projects without an entity reference. ADR 0378's join rows declare
it: service requests and intakes join the asking project and its service,
a step's draw joins its entry's project and its stock's, and a trigger's
firings join its project to the projects of the records and files they
name. Requests, intakes and draws are both bundles' rows, so their two
projects join each other and are applied together: the row is written whole,
and never waits for the other project.

The order groups projects into strongly connected components (Tarjan's
algorithm). Each group comes after every group it depends on, and ties go
by name, so the order is the same every time. A move's bundles don't expire
while it's open.

**Where it goes.** An Org Admin imports the move (`POST /move-imports`,
`iki move import`). Iki checks:

- the manifest against its schema;
- its signature against the key it trusts for the source (ADR 0096);
- that it isn't this deployment's own move.

Then, for each project, it finds the project that an earlier applied import
of it went into: same `source_deployment`, same source project. If there is
none, it makes one in the chosen team. A name the team already has is
refused, and the operator can rename it (`--name SLUG=NAME`). An import of
each bundle is started, the client sends the archives, and each is planned
as any import is (ADR 0096). One difference: a reference to one of the
move's other projects' records, listed in `refers_to`, is **arriving**, not
missing.

**File scanning.** The destination checks the size of each project archive
and its expanded contents against its bundle limit (ADR 0216). Each plan
names files above the destination's scan ceiling, including files registered
in place. Problems block that project. Warnings explain an existing usable
decision or the lab's explicit permission to accept oversized files without
a scan. Before a group commits, every file needs a usable local decision on
its immutable bytes. Retry checks each outstanding project again and keeps
the projects already applied.

The operator reviews the plans together. The move's `plan` token is a hash
of each import's ID and plan revision. Applying sends it back. If any plan
changed since the review, nothing is applied (`stale_plan`).

**People.** Who the source's people are here is ADR 0382's ladder, the
same for every project. A move has one reviewed email mapping
(`--people-mapping`, ADR 0382's CSV) for all its projects. Each import
gets the move's mapping, and a line naming someone one project's bundle
doesn't name isn't a problem for that project. Changing the mapping
(`PUT /move-imports/{id}/people-mapping`, `iki move people`) plans every
import not yet applied again. That changes the move's plan token, so a
review from before can't be applied. An import of a move's project
refuses a mapping of its own.

ADR 0382's matching and ADR 0378's waiting rows tell the source by its
deployment ID. A person is matched by their ID only when the bundle is
from this deployment: signed with its own key, with its ID. A person
earlier imports made is matched only when those imports came from the
same `source_deployment`. A project another project's rows wait for is
found the same way. A placeholder records the source's ID next to its
label. So two personal installs, both `personal`, never take each other's
people or projects.

### Each project is all or nothing, and the source stays read-only (D1, D2)

The projects are applied in the manifest's order. A task (`apply_move`)
applies one group at a time.

- **Each project is all or nothing.** It's applied in one transaction, as
  any import is.
- **Projects that refer to each other in both directions are applied
  together, in one transaction.** Either the whole group is applied or none
  of it is. A group shares one download pass, one HRID settlement and one
  `keeping` lock. Every member is planned again before anything is written.
  - If any changed, nothing is written, and it's planned again for review.
  - Each later member is planned again after the earlier members are
    written. If it changed in a way they don't explain, the whole group is
    rolled back and planned again.
- **Earlier projects' changes don't count as changes.** When an earlier
  project of the move is applied, a later project's replan differs from its
  review in ways the review expected:
  - its arriving references are now here;
  - a person the earlier import made a placeholder for is now that
    placeholder;
  - a registry entry the earlier import registered is now here.

  `ReviewedPlan.difference` accepts exactly these differences
  (`Settled`), row by row. Anything else stops the project for review.
  This is a safe failure: nothing is applied that wasn't reviewed.

- **A conflict stops only its own project and what depends on it.** A
  project whose plan can't be applied, or whose apply fails, is marked
  failed with why. The projects that need it wait. The others are applied.
- **The target keeps a move record.** `Move` holds each project's state:
  pending, applied (with its import), or failed (with why).
- **A retry skips applied projects.** `POST /move-imports/{id}/retry` and
  `iki move retry` replan every project that isn't applied. A project whose
  archive never arrived, or was refused, gets a new import, and the client
  sends the archive again. Importing the same manifest again also resumes
  the move. A different manifest with the same ID is refused.
- **An archived source project is archived** once its import is applied.

**The source stays read-only for the whole move (D1).** Bundles are
snapshots, and so is a move: nothing changes on the source after the
snapshot, because nothing can. The source leaves read-only mode only in two
ways:

- **End.** The operator ends the move with the target's **receipt**: the
  move's ID, the source deployment's ID, and each project's bundle SHA-256.
  The receipt must list every project of the manifest, as complete.
- **Abandon.** The operator abandons the move and gives a reason. The
  source keeps its work.

Both are audited on the source. The middleware lets the two requests
through while read-only mode is on: they take the fence themselves.

If an operator changed read-only mode's reason during the move (an
upgrade, a restore), ending or abandoning the move leaves it as they set
it.

**Audit, on both sides:**

| Source           | Target                                          |
| ---------------- | ----------------------------------------------- |
| `move.started`   | `move.import_started`                           |
| `move.ready`     | `move.project_applied` (each project)           |
| `move.failed`    | `move.project_failed` (each project that stops) |
| `move.ended`     | `move.completed`                                |
| `move.abandoned` | `move.import_abandoned`                         |

Each `bundle.imported` event also names the `source_deployment`.
The receiving deployment keeps the move and its `move.confirmed` event
together. The confirmation covers the reviewed plans across the move,
so it stays with that deployment when a single project travels again.

### Trusting the source on an installed server

A server the installer set up has no Helm values for an operator to edit.
`install.py trust-bundle-key <deployment-id>=<key>` adds the key to a
ConfigMap (`iki-bundle-trust`), and `--remove` and `--list` manage it. The
chart reads the ConfigMap into `IKI_BUNDLE_TRUSTED_KEYS`
(`bundles.trustedConfigMap`) and the command restarts Iki's deployments to
pick it up. The chart refuses both `bundles.trusted` and
`bundles.trustedConfigMap` at once, so trust has one source.

### The web app

Admin → Moves (Org Admins) lists the moves this deployment received and
the ones it sent. A received move's page shows each project's state, why it
stopped and what it waits for, and the command that comes next: apply,
retry, or save the receipt. Review and applying stay on the command line,
where the archives are. On the source, the read-only banner names the move
and who started it.

### The command line

`iki bundle export | import | apply` and `iki move start | status | end |
abandon | import | apply | retry | receipt` call the API with the caller's
token. Plans print for a terminal, or as JSON with `--json`. `apply` and
`receipt` aren't in the brief's list:

- applying needs its own confirmation, the reviewed `plan`, so it is its own
  step;
- the receipt is what the source ends the move with.

## Design choices taken here

- **The deployment ID is the usage journal's.** A new `Installation` field
  was the alternative. It would have been a second identity with the same
  lifetime, so this ADR reuses the existing one.
- **Trust may name a key by ID or by name.** Requiring IDs would break
  every existing `IKI_BUNDLE_TRUSTED_KEYS` value. Names are kept for older
  bundles, with the plan's warning. An operator who names a key by ID gets
  ID-exact trust.
- **Settling is exact, not loose.** One alternative was to skip the replan
  comparison for later projects in a move. That would apply a plan nobody
  reviewed if something else changed in between. Instead, `Settled` names
  each kind of expected difference and accepts nothing else.
- **A whole group is rolled back when one member changes.** The other
  option was to apply the members that didn't change. That would break the
  group's all-or-nothing promise and leave references that don't resolve.
- **Trust on an installed server is a ConfigMap the installer edits.**
  Asking operators to edit the chart's values by hand would bypass the
  installer's state, and a later upgrade would drop the key.
- **The source can't end the move without a receipt.** Ending is what makes
  the source writable again. Without a receipt from the target, work could
  continue in two places, so ending needs proof that everything arrived.
  Abandoning is always possible, with a reason.

## Consequences

- Two personal installs no longer look like the same deployment. Keys,
  re-imports and imported provenance are matched per deployment.
- A move is resumable and auditable on both sides. Its record on the target
  says, for each project, what happened and why.
- The source is unusable for writes while the move is open, which can take
  hours on a large deployment. That's the price of a move that's exactly
  what was on the source. Abandoning restores it at once.
- The installer drill's `move` scenario proves the whole path on two
  machines: a personal install's work, with an edit, a signature and a
  comment, moves to a server the installer set up, and the personal
  install ends the move with the server's receipt.
- 3a-2 and 3b work across a move. Join rows order and group the move's
  projects through `joins`. People, earlier imports and waiting rows are
  matched on `source_deployment`, not on the name. One reviewed mapping
  applies across the move.
