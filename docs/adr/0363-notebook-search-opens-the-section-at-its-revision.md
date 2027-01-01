# 0363. Notebook search opens the section at its revision

- Status: Accepted
- Date: 2026-12-04
- Amended: 2026-12-06 — deviations, amendment reasons and return reasons are searchable,
  and so are a working table's text cells (see the Amendments)
- Amended: 2027-01-01 — a passage stands for each mention without naming it (see the
  Amendment)
- Refines: [0037](0037-entity-search.md),
  [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md)
- Builds on: [0035](0035-entity-revisions-provenance-and-edit-rules.md),
  [0103](0103-the-grid-answers-a-page-in-the-same-time-at-any-size.md),
  [0176](0176-the-app-is-laid-out-around-a-sidebar-and-what-you-can-read.md)

## Context

[Roadmap 62y](../roadmap.md) lets a reader find a phrase in an entry or a
value in a result it captured, then open the evidence that matched. Entity
search already checks project access and looks for `q` in IDs and title
fields. Notebook search also walks document JSON for prose, captions and
readable file names. It returns entry IDs without the block or revision
that matched. The project notebook list currently searches pending autosaves
as well. A result table has separate pins for its submitted rows, so the
editable cells and the records they produced can have different values.

## Decision

### Searchable content and destinations

`q` keeps its existing ID and title behavior. It also finds a contiguous,
case-insensitive phrase within a notebook section's searchable text. Text
spans in one passage are joined in order so formatting does not interrupt a
phrase. Section headings, literal prose, checklist text, instructions,
prompt text, captions and readable attachment names are searchable. So is
what an entry says about its work beside its document (see Amendment). A match
stays within one text passage or value. Reference labels loaded for display
and file contents stay outside this search.

Search the latest numbered document snapshot for each entry. Metadata-only
revisions can reuse the last unchanged document snapshot and its numbered
revision. Pending autosaves become searchable on checkpoint. With the
editor open and saving successfully, it sends an autosave 800 ms after
writing pauses and requests a checkpoint five minutes after the final
successful autosave, provided there are no further edits or conflicts.
Use the manual checkpoint to publish search text immediately. Submission
and signing require a checkpoint for pending edits. Indexing commits with
the checkpoint, so there is no extra indexing delay. Continuous editing, a
closed editor or a refused save can defer the idle checkpoint until the
next successful checkpoint. The project notebook list uses the numbered
snapshot for document queries too and continues to list drafts. Older
revisions remain openable by their links.

For result tables, find text and scalar values in successfully captured rows.
Read them from the recorded result revision and its registry revision pin,
using the same typed history reader as revision reads. Use the searchable
scalar types from the record preview and include text. Store the value and,
where present, its displayed unit. Search numeric, date and Boolean values
by their canonical rendered value. A row becomes eligible when its capture
has committed and a numbered document snapshot includes the row from the
source edit or later. Raw cells awaiting submission, failed rows and future
edits contribute no captured values. Changing the result later leaves the
captured value and its pin intact.

Index the table's mapped columns, the cells a reader can select. Show and
match a value as the record shows it: an enum by its label, a Boolean as
Yes or No, which `true`, `false`, `yes` and `no` find, a time in UTC and a
quantity in the unit it was entered in, else its display unit, at twelve
significant digits. A query names a number, date or time by its canonical
form, so `12.50` finds 12.5 and `2026-03-01T01:30-08:00` finds the same
instant stored in UTC. A phrase is found within captured text; one shorter
than three characters, which has no trigram, matches a whole value.
Opening a value's result reads its revision with its registry entry
revision, so registry fields read as captured.

A document match returns the entry ID, numbered revision and stable block
ID. A captured value also returns the row ID, field and readable result
pin. An optional short excerpt comes from the matched passage or scalar,
with the match marked by separate plain-text parts. Keep one item per entry
in entity search, with a bounded list of matches in document order. An
ID- or title-only match still opens the usual entry page. Opening an anchor
reads the exact numbered revision and checks access again. A newer revision
or a removed block leaves the old link pointing at the original evidence.

### Read access governs matches and previews

Run every document match through one caller-scoped predicate. Check the
entry with the record read policy and the route's project and token scope.
For an attachment name, require current access to that file. For a captured
value, require current access to the source row and the pinned result,
including any registry fields it supplies. Use the same field and reference
projection as opening that evidence. Index only the supported literal
fields and scalars. Keep file and record references as separate source IDs so
their access can be checked at query time. If a source or field cannot be
opened, its text contributes neither a match nor an excerpt. The authorized
predicate supplies membership before ranking, counting or pagination, and
supplies the match details returned for the page. Scope changes take effect
without rebuilding the index.

Entity search, search everything, notebook lists and any search-based
exports or collection membership consume this predicate. MCP calls the same
REST search as the UI. Saved views keep their query and rerun it as the
reader, including when another user shared the view. A preview serializer
uses the authorized matches from that execution and never derives text from
a whole unfiltered block or record. Cover cross-project access, token
limits, revocation, and unreadable referenced evidence with positive and
negative tests at the service and public entry points.

### Keep the index in PostgreSQL and rebuild it from history

Persist a derived search document for each entry with rows for its
searchable passages and values. Key them by the numbered document snapshot,
block and source, keeping row and field identity on captured cells. Use the
existing PostgreSQL trigram search for phrases and indexed equality for
scalar values. Match attachment names through the existing file search and
join the readable file IDs to the snapshot's attachment references. Keep
project and revision joins indexed. Short terms with few usable trigrams
use an indexed exact match or a bounded, scoped text lookup. Broad searches
retain the existing timeout and narrow-search response.

Refresh the projection when a numbered document is written, in the same
transaction as the ordinary write. A capture into an already numbered
snapshot adds its eligible values in the capture transaction. Changes to
the result's current value leave earlier pins alone. Match only the
projection for the current numbered document. Archiving follows the
existing entity filters. Purging removes derived text, and queries discard
unavailable sources through the usual read policy.

Every search reads the indexed passages, file references, values and
notes. The numbered bodies supply section labels for matches already
selected. The completion of a rebuild has no bearing on how queries run.

### Deployment and repair (amended 2026-12-22)

The schema migration retires the completion timestamp. The previous
web pods can still read it during the upgrade. Keep the column and its
value until the next release, when it can be dropped. The runtime
indexer needs the installed plugins and their history readers, so
`migrate_deployment` runs it after plugin sync commits and before it
records a successful deployment. The upgrade that retires the marker
rebuilds all unpurged notebooks. A title or a pending draft alone has
nothing to publish. A fresh install with no notebooks has no work.

Check each batch in a read-only snapshot against the latest numbered edit,
its extracted passages, the pinned values, current notes and the layout
version. On subsequent deployments, including restores and retries after
an interruption, rebuild only entries that differ and check their batch
again. A failure or remaining difference stops deployment. A committed
body without a numbered source requires a repair from history. Deriving a
revision would invent evidence. A standby release does this work on the
publisher before the final replication barrier (ADR 0377).

Verification uses a `LATERAL` lookup by document key. With four rows visible
to `ANALYZE`, PostgreSQL 18.6 used 200 index lookups for a batch where
`= ANY` read all 55,569 documents.

The [operator command](../notebook-search.md) uses the same indexer for
manual repairs. A plain run builds missing, behind or older projections.
`--all` records progress through successful batches so it can resume.
`--verify` reads without changing progress. Read capture pins before
locking entries, then lock in ID order, check the latest numbered
sequences again, and include any captures that arrived meanwhile.
A concurrent checkpoint already indexed its own snapshot. Report
failures by entry ID and error class to keep document text out of logs.

A search across every project looks up hits first, then checks access only
for the entries, results and registry entries those hits name. It doesn't
list every entry the reader can open. A search within a project's notebook,
or of the entries on a page being previewed, starts from the entries in
scope instead, because a project holds a small share of the deployment. A
phrase shorter than three characters has no trigram, so it reads sections
only within a scope. A search across every project matches such a phrase
against whole captured values, titles and IDs, as search everything already
ignores short text. Membership and counts leave the matched text out.

### Verify at representative sizes

Use a generated corpus with 100,000 entries across at least 100 projects,
about a million text sections and a million captured scalar values. Include
several revisions per entry, restricted users, common terms, sparse hits,
short scalar lookups and terms present only in inaccessible results. Test
first and deep pages, count caps and sustained checkpoints during a rebuild.
Record plans, read latency, write overhead and backfill throughput. Use the
one-second page budget from ADR 0103 for selective indexed queries on the
test VM and record broad cases that require narrowing. Check a small
version in CI and run the larger corpus on the test VMs.

`server/tests/test_scale_notebook_search.py` builds that corpus
(`make check-scale-notebook-search`; CI runs 300 entries). Two runs on the
test VM on 2026-12-05 covered 100,001 entries in 100 projects. They held
1,000,101 sections over three numbered revisions per entry and 2,000,020
captured values, 1,200,012 of them scalar, in a 3.3 GB database:

| Case                                                  | Time (ms)   |
| ----------------------------------------------------- | ----------- |
| An entry's reference, everywhere or in its project    | 301–406     |
| A run's phrase in a hundred entries                   | 425–533     |
| A sample's label, a captured purity or date           | 308–520     |
| Values held only by samples the reader can't open     | 594–680     |
| Another project's reference, for a one-project reader | 106–135     |
| Two letters, in one project or in every project       | 196–725     |
| A phrase in every entry, one project's list           | 201–281     |
| A phrase in every entry, first to tenth page and 90 % | 1,286–1,834 |
| A phrase in every entry, counted to the cap           | 2,483–3,149 |
| A phrase in every entry, for a one-project reader     | 1,010–1,046 |
| A checkpoint, with and without indexing               | 135 vs 127  |

Every selective query stays within one second. A phrase in every entry
across every project is the broad case. It takes 1.3–1.8 seconds a page and
needs narrowing to a project, where it takes about 0.2 seconds. Indexing adds
about 6–8 ms to a checkpoint. The backfill built 100,001 entries at 69–87 a
second while another session checkpointed throughout, and those checkpoints
took 156–217 ms at the median.

## Consequences

- A hit names stable evidence even when an author continues editing the entry.
- Index storage and checkpoint writes grow with searchable sections and
  captured values. A rebuild can repair derived data without changing lab
  history or signed evidence.
- A pending autosave can appear in a project notebook's list before its text
  can produce a revision link in search.

## UI follow-up

- Render plain-text match excerpts and their highlighting in search everything,
  notebook lists and saved views. Keep the ordinary destination for title-only
  matches.
- Open the pinned revision, scroll and focus the matched block, and select the
  row and field for a captured value. Let the reader open its pinned result
  separately when available.
- Handle an older revision and access lost between searching and opening with
  the existing revision and unavailable states. Show when a pending edit must
  be checkpointed before it can appear as a section hit.

Built as follows. Each match also names its block's kind and the heading of the
section it is in, read from the numbered document it was found in; both are
the entry's own text, returned only with a match the reader may see. The
⌘K palette shows an entry's first passage under its title, with how many more
there are, and opens at that match; a project's notebook lists each match under
its entry; the records grid, and saved views through it, add a "Found in"
column while searching. A passage's parts are shown as text with the match in
a `mark`, never as markup. A link opens the revision at `#block-<id>`, or a
captured value at `#cell-<row>-<field>`, which the revision page scrolls to,
focuses and marks; a value's pinned result is a link of its own. The editor and
the entry page say that autosaved changes are searchable once checkpointed.

## Amendment of 2026-12-06 — what an entry says beside its document is searchable

QA looks for deviations and for why entries were corrected as often as for what
they record: "which runs deviated at the incubation step", "which entries were
returned for a fraction mix-up". Those words aren't in the document. A protocol
step's outcome is the entry's own value (ADR 0335), an amendment's reason is set
when the amendment starts (ADR 0361), and a return's reason is kept with the
state change that returned the entry (ADR 0126). Search now finds them too.

**What's searchable.** Four notes, each a passage of its own:

- a step done with a deviation: what was done in its place, and why;
- a skipped step: why;
- an amendment: why it amends the released entry;
- a return for correction: the reason given with the signed return, one for each
  return in the entry's history.

They're the entry's as it is now: a step's current outcome, not one it replaced,
whose history keeps it. Other reasons in the history, such as an edit's or a
withdrawn signature's, aren't searched.

**Access.** Each note is matched through the same caller-scoped predicate as the
document, and is shown to whoever can open what shows it:

- a step's outcome and a return's reason to whoever may read the entry, as its
  page and its history show them;
- an amendment's reason only to whoever may also read the entry it amends, as the
  amendment's link to it shows it (ADR 0361). Otherwise it contributes neither a
  match nor an excerpt.

**Where a match opens.** Like a passage, at a revision and a place on it:

- a step's outcome on its step's block at the entry's latest revision, whose
  page shows each step's outcome as it was then;
- an amendment's reason on the amendment, at the entry's latest revision;
- a return's reason on the reason, at the revision that returned it.

A match says which of the four it is (`note`), and has no block when it's shown
above the document.

**The projection.** The notes are kept beside the passages and values of the
entry's projection, one row each, with a trigram index on their text. Every
revision that can change them — a step's outcome, an amendment, a state change —
rewrites them in its own transaction, as a checkpoint rewrites the passages. The
layout is now 3. A plain run of `index_notebook_search` rebuilds projections an
earlier layout built, notes included, and `--verify` compares the notes with
what the entry says now.

## Amendment of 2026-12-06 — a working table's text cells are passages

A working table can now hold text, such as a fraction's name (ADR 0335's
amendment of this date). Each text cell is a searchable passage of its own,
numbered after its block's own parts in row and column order, and opens on the
table's block like any passage. A working table's numbers aren't passages: they're
bench arithmetic, not captured results. The passage function changes for this, so
the layout is now 4: a plain run of `index_notebook_search` rebuilds projections
layouts 1 to 3 built, including their text cells and notes.

## Amendment of 2027-01-01 — a passage stands for each mention without naming it

A mention's span holds `@`, never its target's name, as each reader is shown the target
as they can open it. Its passage holds an object replacement character (U+FFFC) in its
place, so an excerpt marks where a record is mentioned. The app shows it as "record
mention"; an `@` typed as text, as in "kept @ 4 °C", stays as typed. The target's name and
HRID stay outside the passage, as this decision's reference labels do. The passage
function changes for this, so the layout is now 5: a plain run of `index_notebook_search`
rebuilds projections earlier layouts built.

The search palette's empty answer says what it searches, records by ID and name and
notebook entries by their text, and that a record's other fields, such as a sample's
notes, are found by filtering its type's list. Free-text fields stay out of the palette's
search.

## Ordered pages and the capped count

For a page in creation order, apply the cursor inside each passage,
captured value, file and note lookup. In record ID order keep the pair
of record ID and UUID together. Each source checks the evidence the
reader can open. The page checks access to the entry and applies all
filters to each batch of distinct keys before taking a result. The
standalone membership query and excerpts still check entry access
themselves. A later numbered edit invalidates a document. Seek by
entry and sequence and stop at the first such edit.

Search everything selects up to 1,001 visible keys in the requested
order once. It loads the records it displays and reports more than
1,000 only if it found the extra key. On the 100,001-entry Scale
fixture, a page of a phrase present in every entry has a median
budget of one second. The counted search has 1.5 seconds.
