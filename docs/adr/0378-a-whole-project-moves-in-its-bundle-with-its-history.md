# 0378. A whole project moves in its bundle, with its history

- Status: Accepted (people matched across identity providers by
  [0382](0382-people-move-by-what-their-identity-provider-vouched-for.md); the
  archive's layout by [0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md);
  every carried column decided by [0412](0412-a-bundle-carries-each-fact-of-what-it-moves-as-the-target-reads-it.md);
  a plugin's review procedure definitions carried to be read by
  [0415](0415-a-bundle-describes-the-types-its-values-are-of.md); the scope of the audit
  events it carries by [0423](0423-a-copy-of-the-audit-log-reconciles-by-event-id.md))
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
This adds to the collection and hand-picked selections. A whole project
can have more than 10,000 records. The limits on the manifest, each line
and the uncompressed total (`IKI_BUNDLE_MAX_BYTES`) apply (ADR 0096).
A project with no records yet goes too: its setup, saved searches and
collection rules are its lab's work. Picked records still need at least one.
A sample project (ADR 0360) can't be exported whole: samples stay behind
when the work moves. _Amended by
[ADR 0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md): no part of the bundle grows
with the project, so only `IKI_BUNDLE_MAX_BYTES` bounds a whole project's
bundle; the optional members below are members of `bundle/v2`._

**`bundle/v1` gains optional members.** Each is NDJSON, has a line schema in
`$defs`, and is listed in the signed manifest with its SHA-256 and size. A
bundle without a member has nothing of that kind. A bundle that carries
notebook content carries its numbered edits. One without them can be read
and checked, but not imported. The people and agents these members name join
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
  - Receipts go with their requests, and a container's counts in
    `reconciliations.ndjson` (both below).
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
    entries. A checkpoint carries its combined reason and the separate
    `supplied_reason` from its writer (ADR 0392). The import transaction
    refreshes search once per affected
    notebook after applying signatures, edits and captures. This includes
    a later bundle that changes only a step outcome or adds a return for
    correction (ADR 0363).
  - Snapshots: the content-addressed run snapshots their checkpoints
    name.
- **Records a notebook body names are followed.** Its mentions, record
  cells, working-table rows and pins, and the files and runs it names are
  followed like `ref` values:
  - one in the project goes;
  - another project's record is listed as outside, and so is a file or run
    that doesn't go (see "Notebook result tables and step work" below).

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

**Requests join two projects, and both projects' bundles carry them.**
A request (ADR 0132) is the asking project's record, linked into the
service it was sent to, which receives its samples (ADR 0180), tracks each
on a line (ADR 0335) and releases results back. Its rows are _join rows_:
they tie one project's records to another's, so a whole project's bundle
carries each request it sent and each one sent to it, keyed by source ID.

- **`requests.ndjson`, each request whole.** Its `Request` row; the links
  it made (itself and what it sent, into the service; its released
  results, back into the asking project); each line with every change to
  its state, who made it, when, why, and the receipt or result that made
  it; the results released on each line; and the service's receipts, each
  with its lines and every observation, as recorded.
- **Created once all its ends are here.** Applying creates a request only
  whole, once its record, its service project and every record its rows
  name are on the target. A project is found by its source ID: the
  import's own, or the project an applied import of that project went
  into. Until then the request _waits_ for the project that isn't here
  yet, and that doesn't stop the import: it's written once the other end
  arrives (see "Rows that wait for another project" below). So two
  projects can be imported in either order, as far as their requests go.
- **Here already, it adds nothing; diverged, it's a conflict.** A request
  whose rows here are the bundle's (people compared by email, agents by
  key) is left as it is, so a second bundle carrying it adds nothing. One
  whose rows differ is a plan problem: Iki doesn't merge two copies of a
  request's history.
- **Written as recorded, checked first.** A line's state changes only
  through the request-line service, which appends an event for each
  change. The bundle's lines and events are that history already, so
  applying writes them as they were, as the ledgers are. The plan first
  checks that each line's events are numbered from 1, each from the
  state the one before left, and that the line is where its last event
  put it. The database holds the rest (a rejected line's reason, one open
  receipt per request, an observation naming an earlier one of its line).
  Nothing an import writes notifies anyone or fires a trigger.
- **What its exporter can't read isn't named.** A receipt can name a
  record only the service can read, such as an extra tube it scanned.
  Then the asking project's bundle carries the request _withheld_,
  without its rows, and the service's bundle, which names them, creates
  it. Imported in the other order, the service's import keeps the
  request whole, waiting, and the asking project's import writes it.
- **`intakes.ndjson`, what a service takes.** A whole project's bundle
  carries its own intake, and each other project's that names it as a
  source, with it as the only source. The intake arrives where its
  service has none here; one already here that takes other types, or
  from all its registry or not, stays as its admins set it, and the plan
  says so. Each source joins as its project arrives. A request type not
  installed here is kept, inert, and taken once its plugin is deployed.

Join rows in other members follow the same rule: see "Rows that wait for
another project" below.

What ordering can't fix: a service's results and work items name their
request in a required `ref` field, which the database holds to a record
that's here. So a service whose results were released can't be imported
before the project that asked: the plan names the request, as for any
reference outside the bundle. Its join rows don't add to that.

**A whole project's own setup goes with it.** What its lab configured goes
in six more members, each only in a whole project's bundle: they're the
project's, not a record's, so records picked from it go without them.

- **`searches.ndjson`**: its saved searches, each its owner's (ADR 0037).
  The import plan checks each saved search with the API's own query schema.
  A search of every project is its owner's alone and stays.
- **`dashboard.ndjson`**: the app its page opens with (ADR 0090), which is
  one of its records.
- **`calculations.ndjson`**: the calculations its Admin turned off, or on
  again (ADR 0310), with who and why. A calculation's definition is its
  plugin's action, and what needs working out again is rebuilt.
- **`triggers.ndjson`**: its triggers (ADR 0080), on or off, each with its
  settled firings: the record of what its automation did. A pending
  firing, or one whose run hasn't finished, is still at work and stays
  with its run. The runs the firings launched go, even one that changed
  nothing: a member names the runs and files its lines need, and a whole
  project's finished runs and its own files among them go.
- **`mappings.ndjson`** and **`spreadsheets.ndjson`**: its saved
  spreadsheet mappings, and each committed import whose run goes (ADR
  0178): which workbook and sheet, its columns, the mapping it applied,
  who imported it and why. The sheet names the agent that started it.
  Its run supplies the channel and client of the commit and identifies
  the confirming agent. The source's project confirmations travel as
  history in `audit.ndjson`. Each deployment requires its own confirmation
  to apply a plan. The workbook and the rows the run wrote go
  with it. A draft, or an import that failed or was discarded,
  wrote nothing and stays. Its preview's rows don't go: the run's creates
  file is what was written.

Where it's imported:

- **The target's own setup is kept.** A row the project has by its ID
  (an earlier import's) is the same row. So is a trigger or calculation
  setting of the same name, a saved search its owner has by that name
  with the same query, or a mapping of that type and name with the same
  columns. The target's own is kept as it is, and the plan says where the
  bundle's differs, as a project's review choices are (above). A
  dashboard arrives only if the project has none. A search or mapping
  whose name is taken by a different one arrives as `<name> (imported)`,
  so no one's search is lost or overwritten.
- **People are matched as every author is**: a search's owner, who turned a
  trigger on, the account it runs as, who saved a mapping or imported a
  sheet. Recorded attribution and times are kept.
- **What the target lacks makes a row inert, not a problem.** A search
  naming a type or field the target hasn't still arrives, and the plan
  says what it can't find, as running it does. A mapping to a type the
  target hasn't, or a setting of a calculation it hasn't installed,
  arrives and applies once the plugin is deployed.
- **Nothing fires on the import's own writes.** The records an import makes
  fire no trigger, the triggers are written after them, and firings
  arrive settled, so nothing launches them again. A trigger that was on
  keeps its state, unless it can't run here: its trigger or action isn't
  installed, or the person or service account it ran as has no account
  here. Then it arrives paused, as Iki pauses one: off, by nobody, saying
  what's missing, with an audit event by the importer. An Admin turns it
  on again once the target has it. A scheduled trigger that's on next
  runs at its next time after the import, never for times it missed while
  it moved. Whether the person it runs as may still run it here is checked
  as it fires, as everywhere.
- **A firing comes once**, by its ID, and joins the target's trigger of
  its name if the project has one. A firing that names a record, file or
  run that's neither in the bundle nor here (a request another project
  sent, say) waits for that project, and is written, settled, once it's
  here (see "Rows that wait for another project" below).

**What moves, what stays, and what is rebuilt.** Every table with a
foreign key to an entity, revision, run, project or record export is classified
in `bundles/coverage.py`. A record export lists its projects by UUID, so the
inventory also starts there. Its selected activity stays on the deployment
that writes the file. The classes are:

- **carried**: entities, revisions and their parts, files and their uses,
  runs and their records, signatures, the audit events, comments,
  ledgers, folders, procedures and choices, notebook edits and
  snapshots, notebook result tables and step work, requests between
  projects with their receipts, intakes, review assignments, container
  counts, and a whole project's setup;
- **rebuilt on import** from what is carried: search documents and
  values, unique and range values, graph edges, lineage indexes, rule
  breaches, holds and guard lapses, recalculations, and low-stock alerts
  (the hourly maintenance pass raises them again);
- **the deployment's own, not moved**:
  - memberships, notifications and watches;
  - webhooks, budgets, quotas, Slurm accounts, cost records;
  - legal holds (the target's admins place their own);
  - uploads in progress, unfinished runs and their jobs, run artifacts;
  - app drafts: a preview for one person, for a day, never a record
    (ADR 0090); the app saved from one goes;
  - signings in progress (below);
  - the rows an import left waiting for another project, kept with the
    import (below);
  - collection rules' dry-run listings, which a rule approved on the
    target makes again;
  - run batches and workflows, which each run keeps as facts (ADR 0096);
- **not carried yet**: none, since part 3a-2. The class stays for a table
  added later and not carried yet: a whole project's bundle lists how many
  rows the project has of each (`not_carried` in `bundle.json`), and
  `verify_bundle` and the import plan show them, so nobody believes they
  moved. It lists the same way the rows the project's own imports left
  waiting that are still waiting: they're here only as those rows, not as
  the project's data yet.

  The content-addressed run snapshots have no key to any of these and are
  listed apart (`UNKEYED`).

### Notebook result tables and step work

Part 3a-2 carries the rest of a notebook entry's work: the result tables it
captured and the bench work done from its steps (ADR 0335).

- **`captures.ndjson`, each result table an entry submitted.** Each line has:
  - the table's block, its submission identity, and when every row went in;
  - each submitted row: its row ID, the edit it was captured from, the
    record it made, and that record's and its entry's revisions.

  Who captured a row is its record's first revision's author, with their
  agent and means. The `notebook.results_submitted` event comes in
  `audit.ndjson`. The records the rows made are the entry's project's, and
  are followed so they go with the entry.

  Captures go with their entry, as edits do:
  - a new entry's captures come whole;
  - a capture already here (same ID) gets only the rows it lacks, and its
    completion;
  - an entry in conflict brings none.

  A table captured both here and at the source is a problem, and Iki doesn't
  merge it: either rows differ, or the same block or key is under another
  submission. Imported entries are indexed for search again, because their
  captured rows are searchable.

- **`steps.ndjson`, each piece of work done from a step.** Each line has:
  - its step and key;
  - the person and agent, each mapped as every author is;
  - its means and time;
  - what it did: a draw's movement, the run or batch launched, or the
    request sent.

  It keeps its ID. Nothing is done again on import: no draw, run or request
  is repeated.

- **A draw from another project's stock is a row with two ends.** The entry
  is one project's. The stock's ledger, which holds the movement, may be
  another project's. The bundle of each project holding an end carries the
  line, and an import writes the row once both ends are on the target.

  Until then the row waits for the other project, and the import still
  goes ahead (see "Rows that wait for another project" below). A second
  copy of the same work adds nothing, and work that differs from the row
  here is a problem. Because step work is append-only, an import never
  fills in a row later: it writes the whole row once.

- **What a run or batch launched is kept, even when it can't come.**
  - A finished run goes with the bundle, followed from the step work.
  - A run that hadn't finished stays at the source, as unfinished runs do.
    So does a batch, which is the deployment's own.
  - The row then arrives inert, keeping the run's or batch's ID, HRID,
    action, status or size, and the deployment it stayed at (`imported`).
    A run likewise keeps its batch's ID and HRID (ADR 0096).
  - The step shows them as they were, at that deployment, with no link,
    until one with that ID is here. A request is the entry's project's
    record and goes with it.

  This is an inert arrival in place of a plan problem: the lab keeps a
  record that the work was done, and loses nothing. The alternative,
  dropping the row until a run arrives that may never come, would lose it.

- **A notebook's files and runs that don't go are listed as outside.** These
  are the files and runs a notebook body names, or step work names, that the
  bundle doesn't carry: another project's, a run that hadn't finished, or
  one only an earlier revision names. Each `outside.ndjson` line now has a
  `kind` (`record`, `file` or `run`). A line also has the run's HRID or the
  file's name, given only when the exporter can read it, and a record's
  revision at export. A line without a `kind` is a record's, so older
  bundles still read.

  The plan lists files and runs with the records and says whether each is
  on the target, so the gap shows there. A missing one doesn't stop the
  import: the notebook already shows what it names only once it's on the
  target and readable. A record that a value names still has to be on the
  target, as before.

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

### Rows that wait for another project

Requests, intakes, step work, trigger firings and the two ledgers have rows
that join a project's records to another project's. Projects that refer to
each other can't all go first, so such a row never stops an import. It
_waits_, the same way for every member.

- **Planned.** The member's plan section has `waiting` (`count`, and the
  first 100, each with a `label`, the `project` it waits for by its source
  ID, slug and name, or else the `entities` it names by HRID). The plan
  gathers them into one list, `waiting`, shown on the import page under
  "Waiting for other projects". The row's decision says what it waits for:
  the projects (by source ID), records, runs and files (by ID).
- **Kept.** Applying keeps each waiting row in `iki_bundle_waiting_row`
  with:
  - its member and its source ID among the member's rows;
  - the line as the bundle carried it, and the plan's decision;
  - what it waits for;
  - who the people and agents it names were for that import.

  The table only grows. A row ends once (`completed`, or `abandoned` when
  the same bundle, imported again, leaves the same row waiting instead),
  with the import that ended it and when; triggers refuse every other
  change, and any delete, to every role. The other project's copy of a
  row waits beside it, since one may hold what the other can't.

- **Completed, whatever brings the other end.** After any import is
  applied, in its transaction, Iki offers each member its waiting rows
  whose ends are all here now. A project is here once an applied import of
  it, from the same deployment, put it in a project here. Earlier imports'
  rows go first, the import's own last: a row it completes can be what its
  own waits for, as a request a core's import kept lets the lab's withheld
  copy end. The member writes each row exactly as its import would have:
  - people as that import mapped them, never as whoever completes it;
  - recorded times kept;
  - nothing fires.

  A row the other project's bundle carried too is found here already, by
  its source ID, and ends without being written again. `bundle.imported`
  counts what the import completed, what it left waiting, and what still
  conflicts (`waiting`).

- **A conflict waits on.** A row whose writing would clash with what's
  here, such as a tube moved here since, isn't merged. It stays waiting,
  saying why. The import that would have completed it still goes ahead,
  and its plan lists it under `completes` with the reason. The original
  import's page shows each row's state, and why one still waits.
- **Ledgers don't wait for another project's records first.** Records only
  a ledger names, such as what a draw was used in or the box a tube was
  kept in, are listed as outside with `why: ledger` and don't stop the
  import (values that name a record outside still do; cycles between
  projects' values are 3c's).
  - A movement's link to such a record (counterpart, what it was used in,
    its lot) is written empty. It's filled in once the record arrives, by
    `iki_amount_movement_link_arrived`. That function is the only way the
    app's role can change a movement: one link, only while it's empty, and
    only to a record that's here. The movement's append-only trigger, which
    binds every role, allows that one change and no other, and the graph
    gains the link's edge as if it had been there from the start. So the
    ledger arrives whole and in order.
  - A storage event or place needs its container, and an entity's storage
    ledger waits as a unit, so it never arrives with a hole. Its own grid,
    if it's a container, comes at once, for what's kept in it.
- **Moved again before it's completed.** A row still waiting is here only
  as that row, not yet as the project's data. A whole project's bundle
  counts them as staying behind (`not_carried`, as
  `iki_bundles.WaitingRow`), so the next deployment knows.

Alternatives considered:

- Re-importing the first bundle once the other project is here. Rejected:
  it depends on someone remembering, and a bundle of picked records may
  not be at hand.
- A row waiting until both projects' bundles carry it. Rejected: a trigger
  firing or a tube's storage ledger is only in one of them.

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
  - Each is marked "Before it came here" in Of. Source deployment and
    Source event identify where it happened and the event there.
  - Who, Email and Project are the labels recorded there. Person ID and
    the current name and email identify the person the import matched
    here. After contains the source's recorded details. A bundle carries
    the original labels with each revision and audit event, including
    when a record moves again.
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
- A new table with a foreign key to an entity, revision, run, project or
  record export has to be classified before its tests pass. The class
  determines whether it moves.
- People mapping across identity providers, the `move` command, its
  manifest and the read-only source are later slices of 62am. _Amended by
  [ADR 0382](0382-people-move-by-what-their-identity-provider-vouched-for.md):
  the people these members name are matched by what their identity provider
  vouched for; a reviewed email mapping can confirm a matching address, or
  say which address can claim a placeholder; what the members recorded about
  them is never rewritten._ ADR 0380 moves a deployment's projects
  under one signed move, and gives each deployment an ID: a bundle's
  source, imported events and signing keys are matched by it, not by the
  environment's name.
