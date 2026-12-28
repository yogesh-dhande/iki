# 0096. Bundles carry entities between deployments, with their history

- Status: Accepted (identities amended by [0115](0115-registries-keep-identities-projects-keep-records.md); whole projects and their history by [0378](0378-a-whole-project-moves-in-its-bundle-with-its-history.md); people matched across identity providers by [0382](0382-people-move-by-what-their-identity-provider-vouched-for.md); the archive's layout by [0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md); what runs carry by [0412](0412-a-bundle-carries-each-fact-of-what-it-moves-as-the-target-reads-it.md); the dated record of each bundle key by [0425](0425-every-signing-key-is-kept-with-its-dates.md))
- Date: 2026-11-15
- Refines: [0015](0015-gitops-config-and-export-import-bundles.md)

## Context

ADR 0015 says data moves between deployments only in explicit bundles: a
lab validates reference data on staging (primers, cell lines, standard
sequences) and promotes it to production. In a regulated lab the record
that moves has to stay the record: who made each revision and when, what
each was, the files it named, and the runs that made it (ALCOA+). A copy
that starts its history again on arrival is a new record, not the
validated one.

Each deployment numbers its own HRIDs from 1 (one sequence per prefix), and
provisions its own people through SSO. Entities, revisions, files and runs
have UUIDv7 IDs, unique across deployments.

Precedent:

- GitLab's project export is a versioned archive of JSON per relation and
  the uploads, imported into a new project, with members matched by email.
- GitHub Enterprise Importer keeps each record's author. Authors with no
  account on the target become _mannequins_, placeholder users that an
  admin later claims for a real account.
- Jira and Benchling renumber issue keys and registry IDs that are taken
  on the target, and keep the old one on the record.

## Decision

**A bundle is a signed archive of entities from one project.** An admin of
the project picks what goes: a collection, a search, or entities by hand.
The bundle also takes each entity they reference, if it's in the same
project, so it arrives whole. It holds, for each entity:

- every revision, with who made it, when, through what (web, API, a run,
  an agent) and why;
- the values at each revision, by type and field name, as history keeps
  them, removed fields included;
- the files any revision names, their bytes once each by SHA-256;
- the runs that made or changed it, with their inputs, parameters, seed and
  plugin commit, the files they read and made, and its lineage.

A reference to something that doesn't go, such as a run's input in
another project or a lineage parent left out, is kept as it was (the UUID,
HRID, type and revision) and listed in the bundle as _outside_, so the gap
is visible on the target, not silent. Purged entities don't go.

Making an archive requires current read access to every record or entry its
history and proofs identify, including readable tombstones. Iki keeps those
identities with the archive and checks them for the caller each time it
issues a download link. An archive made
before this list was recorded requires a fresh export to obtain a link.

The archive is `.tar.gz`, readable with standard tools. `bundle.json`
describes it: the format (`bundle/v1`, a spec schema like the others), the
source deployment and its Iki release, who exported it, when and why, the
plugins and schema versions of its types, and the SHA-256 of every other
member. `bundle.json.sig` is an Ed25519 signature of `bundle.json` by the
source deployment's bundle key, so one signature covers every byte. Each
NDJSON member's lines have a schema too (`bundle/v1`'s `$defs`): people,
agents, files, entities and what's outside. _Amended by
[ADR 0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md): the format is `bundle/v2`, and no
part of it grows with the project. `bundle.json` comes first, then its
signature, and lists the NDJSON members; `contents.ndjson`, listed last,
lists each file's bytes. Each revision of a record is a line of
`entity-history.ndjson` or `entry-history.ndjson`._

**A deployment imports only bundles from deployments it trusts.** Each
deployment has a bundle signing key (`IKI_BUNDLE_SIGNING_KEY`, a secret
like its other keys), and its configuration lists the public keys of the
deployments it accepts bundles from, by name (`bundles.trusted`, reviewed
in its GitOps repository). A bundle that isn't signed, or is signed by a
key the configuration doesn't list for the deployment the bundle names, is
refused. A reader trusts nothing in an archive until it checks out: it
extracts nothing to disk, accepts only the members a bundle has, each
listed with its SHA-256 and size, and limits what it unpacks
(`IKI_BUNDLE_MAX_BYTES`). `iki-server verify_bundle` runs these checks
alone.

The writer enforces the same byte limits before a bundle is ready.
`bundle.json` can occupy up to 16 MiB and each NDJSON line up to 64 MiB,
counting the UTF-8 bytes through the final newline. The uncompressed
total includes the manifest and its signature. These checks also apply
to project moves and signed inspection packs. An oversized line names
its member, line number and record so the exporter can locate it.
_Amended by [ADR 0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md): a line holds one
revision, so these limits don't bound how large a project's bundle may be._

A registered file (ADR 0036) goes as its address, object version and
SHA-256, not its bytes: it stays where it was registered, and the importing
deployment must be able to read it there.

**An import is planned, then applied whole.** An admin uploads the bundle
and picks the project it goes into. Iki checks it and shows the plan before
anything changes:

- every type is installed, active, and at the bundle's schema version;
  otherwise it says which plugin release to deploy, here or where the
  bundle is from (importing doesn't migrate values);
- each entity is new, already here as it is (skipped), or here at an
  earlier revision from an earlier import, when the bundle's newer
  revisions are added after it. One changed here since it was imported has
  diverged, and is a conflict: Iki won't merge two histories;
- each value a unique field or an identity can't share with an entity
  already in the project is a conflict;
- each person is matched by email to someone on this deployment. Anyone
  else becomes a placeholder: a person with their name and email who can't
  sign in, shown as "imported". When someone with that email first signs
  in, or the identity provider provisions them, they take over the
  placeholder and its records, as GitHub's mannequin reclaiming does
  (`user.placeholder_claimed`). _Amended by
  [ADR 0382](0382-people-move-by-what-their-identity-provider-vouched-for.md):
  a person is matched by what their identity provider vouched for (the same
  provider's ID, then an address verified on both sides); an email mapping
  the admin reviews can confirm a matching address, or say which address can
  claim a placeholder; an unverified address matches nobody, and claims no
  placeholder;_
- each file is here already, or its bytes are in the bundle, or it's
  registered where this deployment may register files from;
- what the entities' current values refer to outside the bundle is here
  already;
- the plan says which records keep their source HRID and which need a new
  one. A replacement number is drawn from this deployment's sequence when
  the import writes the record. The entity keeps its source HRID, and its
  page says "SMP-12 on staging". Files made there that name it by that HRID, such as an
  alignment's rows, still find it: references to it list it as `formerly`.
  An app whose viewer names it by HRID gets a revision of the import's own
  that names it by its new one; the app's own revisions stay as they were.

The bundle is uploaded as files are (ADR 0036), in parts straight to the
file store, with `POST /projects/{id}/imports` and the import's own
`parts` and `complete`. A task then reads it and writes the plan:
`GET /imports/{id}` gives where it's from, its counts, types, files and
what it refers to outside it, and the problems that keep it from being
applied. `/imports/{id}/entities` and `/people` list each one's fate. Pass
the plan's `planned_at` on each page to read the decisions from that plan.
If it has been replaced, or the import discarded, the page answers 409
`stale_plan`: fetch the current plan and read its pages again. Applying the
plan doesn't replace it. Its rows keep their order, so its pages read on
across the apply, and each row then shows the HRID and person the import
gave it. An
untrusted or broken bundle is refused, with why. An import that isn't
applied can be discarded: its plan goes at once, and its archive is removed
under the project's retention rules. Planning, refusals and discards are in
the audit log (`bundle.import_planned`, `bundle.import_refused`,
`bundle.import_discarded`).

The admin sends `reason` and the reviewed plan's `planned_at` to
`POST /imports/{id}/apply`. Iki accepts confirmation only for that version.
A task holds the types' identity locks, plans again and applies the whole
import in one transaction (ADR 0056). If a decision changes, even if the
counts stay the same, the task saves a new plan and imports nothing. For
example, a different entity might now need a new HRID, or a source author
might now match a different person. The admin reviews the new plan and
confirms it with its own `planned_at`.

Every revision added by an import links to that import. When a newer
bundle extends a record, earlier revisions keep their own provenance.
The revision API and trail CSV name the source deployment wherever the
revision's author is disclosed. Readers with import permission also get
the import ID.

Imported entities keep their IDs, and revisions keep their authors, times,
means and reasons.
Files' bytes are stored once by SHA-256. Before the task plans again, it
moves each sequence whose prefix one of the bundle's HRIDs has past the
bundle's numbers. It then waits for every transaction that drew from that
sequence before then: a number is drawn only in the transaction that records
it, and that transaction holds the sequence's drawing lock until it ends.
Moving the sequence on draws a number and sets it past the bundle's, as one
step to everything drawing from it: each draw holds the sequence's counter
lock, shared, just while it takes its number, and the move holds it
exclusively, so the sequence never goes back past a number handed out. So
an HRID the plan keeps is one nobody here will be given, and neither a run
launched meanwhile nor the import fails on a duplicate. Imports keeping
numbers of the same sequence take turns, and a later one finds the earlier
one's records. A type deployed afterwards starts its sequence past HRIDs with
its prefix that records already have. Webhooks get one `bundle.imported`
event with counts, in place of `entity.created` for each. The import is a
record of its own (the bundle's SHA-256, its source, who imported it, when
and why), and each imported entity's page links to it
(`GET /entities/{ref}/bundles`).

Runs come as the record of what made or changed the entities: the
project's finished runs with an effect on them (one still going doesn't
go), with their action spec, params, settings, seed, plugin commit, each
attempt with its log, the output document, the inputs read, the lineage
and the public records read. What a run read in the same project goes
too; what it read elsewhere is kept on the run, and doesn't need to be
here. The project's files it read and made go with it, each with how
(ADR 0177: a param's, an input's, or made by it), so each file still lists
the run that used it; a file only another project's record held stays there. A run keeps its ID and, unless another run has it, its HRID. What it
was tied to there that doesn't come (its batch, workflow and approval) is
kept on it, and its page says where it ran. Artifacts and accounting
cost records stay where the run took place (ADR 0068, ADR 0070). The
amount and currency recorded for an outside API call travel with the
call's provenance (ADR 0130). Imported runs keep the volume versions
their attempts read. Exact
reproduction requires the original plugin commit and, for a run that read
managed volumes, the original setup build on this deployment (ADR 0057).

A project's Admin exports from its settings, or with
`POST /projects/{id}/bundles`: a collection (a static one with its members,
a dynamic one with what its search finds for them now in the project), or
entities by ID or HRID, with a reason. A task writes the bundle in the
background, and keeps it in the file store for a week, as GitHub keeps
migration archives. Then `maintain` deletes it, unless the project is under
a legal hold (ADR 0008). A download is a short-lived link
(`GET /bundles/{id}/content`).

Exports and imports are in the audit log, with the bundle's SHA-256:
asking for an export (`bundle.export_requested`), writing it
(`bundle.exported`), each download (`bundle.downloaded`), and importing
(`bundle.imported`, or `bundle.import_failed` when nothing changed). Exporting needs the project's Admin role, and
importing an org admin who is also an Admin of the target project. Tokens
need the `admin` scope.

## Consequences

- A validated record arrives as itself: its revisions, authors, files and
  provenance, checkable against the source by the bundle's signature.
- A bundle can be imported again after the source changes: newer revisions
  are added, and nothing already imported changes.
- Deployments that exchange bundles have to trust each other's keys, in
  configuration, which is reviewed like the rest of it (ADR 0015).
- HRIDs differ between deployments. The source HRID is kept on the entity
  and in the plan, so people can find one from the other.
- `bundle/v1` is a compatibility surface: a deployment reads bundles from
  older Iki releases, and refuses ones from newer releases it can't read.
  That starts with the first release (M1). Before it there are no releases
  and no databases to keep, so `bundle/v1` changes in place, without
  readers for earlier forms: a bundle exported by an earlier build may not
  read.
