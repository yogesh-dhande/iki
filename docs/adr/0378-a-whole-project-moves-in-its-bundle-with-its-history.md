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
  - A container's counts go in `reconciliations.ndjson` (below); receipts
    aren't carried yet (see the inventory).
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
  snapshots, review assignments, container counts;
- **rebuilt on import** from what is carried: search documents and
  values, unique and range values, graph edges, lineage indexes, rule
  breaches, holds and guard lapses, recalculations, and low-stock alerts
  (the hourly maintenance pass raises them again);
- **the deployment's own, not moved**:
  - memberships, notifications and watches;
  - webhooks, budgets, quotas, Slurm accounts, cost records;
  - legal holds (the target's admins place their own);
  - uploads in progress, unfinished runs and their jobs, run artifacts;
  - signings in progress (below);
  - run batches and workflows, which each run keeps as facts (ADR 0096);
- **not carried yet, listed for a later slice**:
  - service requests and receipts;
  - notebook captures and step work;
  - saved searches, dashboards, app drafts;
  - project calculations and triggers;
  - collection rules and links;
  - spreadsheet imports and mappings.

  A whole project's bundle lists how many rows the project has of each
  (`not_carried` in `bundle.json`). `verify_bundle` and the import plan show
  them, so nobody believes they moved.

  The content-addressed run snapshots have no key to any of these and are
  listed apart (`UNKEYED`).

### Review assignments, counts, the trail and offline checks (part 3a-2)

- **`assignments.ndjson`, who is to review each stage.** A line per record
  with review assignments (ADR 0370): each assignment's ID, stage, reviewer,
  who named them, when it's due, its version, whether it's active, why a
  substitute is needed if one is, and the revision that completed it.
  - It goes with its record. A record the import makes gets its assignments
    as they were, people mapped as every author is. For a record here
    already, a stage with no assignment here gets the bundle's; one with an
    assignment here keeps it, and the plan counts those that differ. The
    routing is the target's to change once the record is here, and the
    source's changes to it are in `audit.ndjson`. A record in conflict
    brings none.
  - Each assignment's stage must be one of its record's pinned procedure,
    which `procedures.ndjson` installs first, with the same digest. Applying
    checks this once the records are written, and refuses an inconsistent
    bundle rather than importing an assignment nobody can sign.
  - Nothing is announced, and eligibility isn't worked out again. An imported
    assignment is ready for its reviewer, but nobody is notified. A reviewer
    who can't sign on the target is substituted as any reviewer who lost
    eligibility is.
- **`reconciliations.ndjson`, a container's counts (ADR 0180).** Each line
  holds the count's status, note, who started, completed or cancelled it,
  and when, and its operation. It also holds every line: what was recorded
  in each position, what was scanned there, by whom, and what was decided.
  Every observation goes too, oldest first, as recorded.
  - The moves a completed count made are its records' storage events, in
    `storage.ndjson`. Counts go with their container, and the records they
    name are followed like a ledger's.
  - The people an observation's snapshot names, as who scanned or decided,
    are named as they are here, as a value naming a person is. The
    observations' audit events go with a picked container too.
  - The plan:
    - a count that isn't here comes whole;
    - one here as it is adds nothing;
    - one still open here gets the rest when every observation here is where
      the bundle's started: its count went on at the source;
    - any other difference is a problem, since Iki never merges two counts.
      An open count while the target counts the same container is a problem
      too: a container is counted once at a time.
- **Signings in progress stay with the deployment.** A signing (ADR 0124)
  is a sign-in at the deployment's identity provider. It is bound to a
  browser session there and expires in minutes. A finished one's signature
  goes in `signatures.ndjson`. Its request and its failure are audit events
  about the record, in `audit.ndjson`. A first signature's acknowledgment
  belongs to the person, at the deployment where they signed. Nothing in a
  signing is the lab's record beyond those.
- **The trail CSV holds the record's whole life.** The record's audit-trail
  CSV (ADR 0176) includes the imported events its page shows under "Before it
  came here", oldest first.
  - They come after the record's and its entry's revisions, and before what
    happened here: the source's events, then the target's.
  - Each is marked "Before it came here" in Of. Two columns are added at the
    end, so the earlier ones keep their places: Source deployment, where it
    happened, and Source event, its ID there.
  - The actor's email address there is in Email, and who that is here is in
    Who. The details it recorded, as recorded, are in After.
  - A download holds the imports applied when its `entity.trail_exported`
    event was recorded.
- **Entry history is checked offline as an import checks it.** One check,
  `bundles.entry_history`, runs both in the import's plan and in
  `iki bundle verify`. Each entry that carries its history must have:
  - revisions numbered 1 to N, each once;
  - table values only for those revisions, each table once per revision;
  - `values` that are its latest revision's.

  A bundle that fails is refused, and the message names the entry and what's
  wrong. A signature pinning an entry revision is checked offline against
  that revision's values when the bundle carries the history, as the import
  checks it on arrival.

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
