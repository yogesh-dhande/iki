# 0378. A whole project moves in its bundle, with its history

- Status: Accepted
- Date: 2026-12-11
- Refines: [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md),
  [0115](0115-registries-keep-identities-projects-keep-records.md)
- Builds on: [0360](0360-a-signed-installer-runs-iki-on-one-machine.md)

## Context

A person tries Iki on their laptop, or a lab runs it on one server. Later the
lab adopts a larger deployment, and the work has to move there: the records
and also what happened to them. Roadmap row 62am promises that it moves "as a
bundle with its history". A regulated lab can't accept a move that drops the
audit trail, the comments a reviewer left, a sample's custody and amounts, or
the review procedure a record was signed under (21 CFR Part 11 §11.10(e),
ALCOA+).

A bundle (ADR 0096) carries entities from one project: their revisions,
files, runs and signatures. It leaves out much of a project's history and
working state:

- the audit log;
- comments;
- amount and custody ledgers;
- folders;
- the records a notebook body names, which are text, not `ref` fields;
- registry entries' own revisions (ADR 0115 sends their values only);
- the review procedures an admin composed in the app (ADR 0370).

A record pinned to an app-composed procedure fails to import, because the
target has no such procedure.

Precedent:

- **GitHub Enterprise Importer** moves a repository with its issues,
  comments, reviews and their authors. Authors who have no account on the
  target become mannequins for an admin to claim. The source repository is
  locked while it migrates.
- **GitLab's project export** carries each relation, notes included, and
  maps members by email.
- **Part 11 practice:** an audit trail moved between systems stays the
  original system's record. The new system's own trail records the
  migration itself. It never rewrites history as if it had happened there.

## Decision

**A whole project can be one bundle.** An export's selection may be the
project: every record it owns that isn't purged, plus what they refer to.
This adds to the collection and hand-picked selections. Only the archive's
size limit bounds it (`IKI_BUNDLE_MAX_BYTES`), not the 10,000-pick cap.
A sample project (ADR 0360) can't be exported whole: samples stay behind
when the work moves.

**`bundle/v1` gains optional members.** Each is NDJSON, has a line schema in
`$defs`, and is listed in the signed manifest with its SHA-256 and size. A
bundle without a member has nothing of that kind, so bundles made before
this ADR still read. The people and agents these members name join
`people.ndjson` and `agents.ndjson`, and are matched there as every
author is.

- **`audit.ndjson`, the source's audit events.**
  - Which events go:
    - those about the bundle's entities, entries, runs, comments and
      folders;
    - for a whole-project bundle, every event recorded in the project.
  - What each line keeps: the event's ID, time, action, actor (by the
    bundle's person ID, with the label recorded then), agent, means,
    target and data, as recorded.
  - What doesn't go:
    - the client's IP address and OAuth client, which are about the
      source's network, not the record;
    - events recorded at deployment level.
  - A project that moves again carries what it brought: the events an
    earlier import kept as provenance go too, each naming the deployment
    where it happened, so the comments they back still have their events.
- **`comments.ndjson`, each thread.**
  - The revision it is pinned to (by ID and number), and its anchor in the
    record or notebook.
  - Its author and when it was resolved.
  - Each message with:
    - its author and agent;
    - each version (number, body, whether deleted, and the ID of the
      audit event that recorded it);
    - the people it mentions.
- **`amounts.ndjson` and `storage.ndjson`, the ledgers.**
  - Amounts: each entity's amount with every movement (its kind, change,
    balance, counterpart, what it was used in, who, when, by what means
    and why).
  - Storage:
    - each container's grid;
    - each entity's place;
    - every storage event, with from and to, custodians, the handover and
      its confirmation.
  - Receipts and reconciliations aren't carried yet (see the inventory).
- **`folders.ndjson`, the project's folder tree,** or, for picked
  records, the folders holding them with their ancestors. Each folder's
  ID, parent, name and position, and the entities placed in it.
- **`procedures.ndjson`, the app-composed procedure versions.**
  - Which go: those that the bundle's records are pinned to, or that the
    project's review choices name.
  - What each line holds:
    - the definition and its digest;
    - the composition: type, version, flow, based-on, binding, changes,
      who composed it, when and why;
    - the project's choices that name it, current and superseded.
  - A plugin's procedures aren't carried: plugins install them, like the
    types. A line names one, with its digest and plugin release, so the
    plan can say which release to deploy. A whole project's choices of a
    plugin's procedures go by name.
- **`edits.ndjson`, `snapshots.ndjson`: the notebook ledgers.**
  - Edits: every saved edit and checkpoint of the bundle's notebook
    entries.
  - Snapshots: the content-addressed run snapshots their checkpoints
    name.
- **Records a notebook body names are followed.** Its mentions, record
  cells, working-table rows and pins, and the files and runs it names are
  followed like `ref` values:
  - one in the project goes;
  - another project's record is listed as outside. Another project's file
    or run a body names isn't listed: readers already show only what they
    can open.

  An import that registers an entry under another ID renames it in every
  body, history row and signed document, and the signature check knows the
  renaming.

- **`entries.ndjson` carries each entry's history.** Its revisions and part
  history go in the same shape as an entity's. This amends ADR 0115. Three
  kinds go without it, as before:
  - a lab list's options, which go by their code (ADR 0270): the list is
    the deployment's configuration;
  - a superseded entry: an import registers an identity afresh;
  - an entry with a revision made through another project, whose who and
    when ADR 0115 tells only that project.

  A signature that pins an entry revision is checked against the imported
  history when the entry came with it.

**What the plan says.** For each new member, the plan says what will be added
and what conflicts:

- **Procedures:**
  - one already installed with the same digest is reused;
  - one with another digest is a conflict;
  - a record pinned to a plugin procedure that isn't installed here is a
    problem that names the plugin release to deploy.

  This replaces today's failure at apply.

- **Folders:**
  - a folder an earlier import brought (the same ID) is the same folder,
    even if it was renamed here since;
  - otherwise a folder whose path (its names from the root) already
    exists in the project is the same folder;
  - other folders are created, after their existing siblings.
- **Entries:** an entry the bundle's registry doesn't have here arrives
  with its history. One already here keeps its own history. The bundle's
  copy is checked against it as ADR 0115 says, and isn't merged.
- **Ledgers, comments and notebook ledgers** go with their entity. An entity
  the plan skips (already here as it is) adds only the ledger rows,
  comments and edits the target doesn't have yet, identified by ID. An
  entity in conflict brings none of them.

**Imported audit events are provenance, never part of the target's
audit log.** Applying writes them to their own append-only table,
`iki_bundle_imported_event`, with the database role and triggers the audit
log has. Each row keeps:

- the import;
- the line's number;
- the line exactly as signed;
- the fields read from it;
- the person and agent that its actor and agent mapped to.

The import also keeps the signed `bundle.json` and its signature. So
`iki-server verify_imported_history <import>` can rehash the lines, compare
them with the member's SHA-256 and size in the manifest, and check the
signature with the key the import was trusted under. A record's history then
shows both:

- **what happened at the source**, from these rows, labelled with the
  source deployment;
- **what happened here**, from the audit log, which starts with
  `bundle.imported`.

The target's own audit log isn't backdated and its sequence never mixes
with another deployment's.

**Comments keep their history by provenance.** A comment version records the
event that wrote it. An imported version names its imported event in place
of an audit event: one of the two is required. A later reply, edit or
resolution on the target is a new version with a new audit event, as
always.

**Procedures arrive as they were, and choices don't override the
target's.**

- An imported app-composed procedure keeps its qualified name, so the
  records pinned to it need no rewrite. Its composition is recorded in the
  target project as composed by its source author at its source time,
  marked imported.
- The project's imported choices keep their bindings:
  - a record pinned to the procedure is played as it was;
  - the source's current choice for a type becomes the target project's
    current choice only if the target has none for that type;
  - otherwise it arrives superseded, as of the import, and the plan says
    so.
- An imported composition keeps its version number unless the target
  project used it for that type; then it takes the next. A composition the
  source made as its deployment's default arrives as the target project's:
  the source's default isn't the target deployment's.
- The procedures are written before the records, since a record's state
  names its procedure's flow.

**What moves, what stays, and what is rebuilt.** Every table with a
foreign key to an entity, revision, run or project is classified in
`bundles/coverage.py`, and a test fails when one isn't. The classes are:

- **carried**: entities, revisions and their parts, files and their uses,
  runs and their records, signatures, the audit events, comments,
  ledgers, folders, procedures and choices, notebook edits and
  snapshots;
- **rebuilt on import** from what is carried: search documents and
  values, unique and range values, graph edges, lineage indexes, rule
  breaches, holds and guard lapses, recalculations, and low-stock alerts
  (the hourly maintenance pass raises them again);
- **the deployment's own, not moved**:
  - memberships, notifications and watches;
  - webhooks, budgets, quotas, Slurm accounts, cost records;
  - legal holds (the target's admins place their own);
  - uploads in progress, unfinished runs and their jobs, run artifacts;
  - run batches and workflows, which each run keeps as facts (ADR 0096);
- **not carried yet, listed for a later slice**:
  - service requests, receipts and reconciliations;
  - notebook captures and step work;
  - signings and review assignments in progress;
  - saved searches, dashboards, app drafts;
  - project calculations and triggers;
  - spreadsheet imports and mappings.

  A whole project's bundle lists how many rows the project has of each
  (`not_carried` in `bundle.json`). `verify_bundle` and the import plan show
  them, so nobody believes they moved.

  The content-addressed run snapshots have no key to any of these and are
  listed apart (`UNKEYED`).

**Instrument collection rules move with a whole project, and never collect
as they arrive.** `collections.ndjson` holds a whole project's rules (row
62ak); a bundle of picked records has none, since a rule is the project's,
not a record's. A rule's lines are together, its own first:

- `rule`: every edition, with its config, who saved it and when, and the
  workers its editions name, by name and host;
- then its acquisitions, the paths it watched (with the checksum last seen
  there), the files it collected (with where from, when, by which worker,
  the file itself in `files.ndjson`, its original, its acquisition and its
  link) and its flags.

A line a row, not a rule's rows nested in its line: a sequencer's run
folders can make a rule's collections number in the hundreds of thousands.

- **What doesn't go:** a file still being collected, as an upload in
  progress doesn't. Its source's checksum goes, so a collector here takes
  it in once the rule runs. Dry-run listings stay too: they're the folder
  as a worker there saw it, and approving the rule here runs a new one.
- **Workers are the deployment's.** A collection or flag keeps its worker
  by name (`worker_name`, now kept for every collection), and its key to a
  worker is empty here: that worker collected there.
- **A rule arrives stopped and unapproved.** A Compute admin approves the
  folders a deployment's collectors read (row 62al). The source's approval
  is the source admin's, so it isn't carried. The rule waits in Compute's
  approval list like a new one, and its project's Admin starts it. Arriving
  stopped also keeps two deployments from collecting the same share while a
  project moves. Nothing collects during the import, and imported
  collections fire no trigger.
- **What it needs here.** Its current edition's collector is matched by ID,
  else by name or host among the approved collection workers covering the
  project; a label needs a collector here with that label; collecting in
  place needs its bucket location allowed here.
  - Matched under another ID, the rule gets a new edition naming that
    worker. It's saved by the person who imports, with its own
    `collection.rule_configured` event naming the import. The editions it
    brought aren't rewritten.
  - Unmatched, or matched by more than one, the rule arrives **paused**
    (`paused` on the rule, status `paused`), saying what's missing. It
    keeps its whole history. Nobody can approve, dry-run or start it until
    an Admin saves an edition here, which checks the worker and location.
    The plan names each paused rule and why.
- **Data stays in place.** Its files are carried as any file is:
  registered ones keep their address and version. A collector reports by
  path and checksum, and the sources and collections keep theirs, so once
  the rule runs here a file it collected there is "ready", not collected
  again.
- **Links** go when their record or run comes with the bundle or is here:
  the project's own go, since the member names them for a whole project's
  export (`Member.names`, which also brings the collected files). A link
  to a purged record or an unfinished run can't be made. The plan counts
  it as `links_left`, and the collection arrives without it.
- **A rule here already** (an earlier import's) gets the editions and rows
  it hasn't, by ID. If the bundle brings editions, the rule stops and waits
  for approval again, as saving an edition does. A row here under another
  ID, or editions that went their own ways, is a conflict the plan names:
  Iki won't merge two collection histories. A rule in another project here
  is a conflict too.

## Consequences

- A project moves with its audit trail, comments, ledgers, folders,
  notebook history and review procedures. Each can be checked against the
  source's signature after the move.
- The target's audit log stays the target's alone. Auditors read the
  source's events as imported provenance, labelled with where they
  happened.
- `bundle/v1` grows in place, which is allowed before M1 (ADR 0096). The
  new members are optional, so a reader never needs them.
- A new table with a foreign key to an entity, revision, run or project
  has to be classified before its tests pass. That decides, deliberately,
  whether it moves.
- People mapping across identity providers, the `move` command, its
  manifest and the read-only source are later slices of 62am.
