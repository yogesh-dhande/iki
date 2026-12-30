# 0103. The grid answers a page in the same time at any size

- Status: Accepted (amended 2026-12-22 and 2026-12-24)
- Date: 2026-11-16
- Refines: [0005](0005-postgres-only-data-infrastructure.md)

## Context

The grid shows a type's entities a page at a time (at most 100 rows), by
cursor, and never counts them (it says "100+"). A type's entities are a
join: the type's table, its parents' (a protein's is Sequence's, as a
DNA sequence's is: they're siblings), Entity's, the projects it's in, and
what its caller may read.

A load test filled a project with 100M proteins and opened the grid's
pages as a Viewer. At 1M rows, three kinds of page already took time in
proportion to the table, so they would have taken minutes at 100M:

- **A page deep into the table.** Postgres joined the type's tables with
  merge joins. The cursor's bound applied to the type's own table, but
  Postgres doesn't carry a bound on one table's key over to the tables
  joined by that key. So each parent's index was read from its start:
  0.9M rows of each, for a page 90% of the way in.
- **Sorted descending by a field.** Values come first and blanks last, and
  a plain index read backwards gives blanks first. So no index served the
  order, and every row was sorted.
- **A text search (`q`).** The trigram index found the one match in
  milliseconds. But the query joins more tables than Postgres reorders by
  default (8), so it joined them as written, matches last, and read every
  row first.

Searching for an HRID (`q`, such as `PRT-033333333`) slowed as the table
grew: 91 ms at 1M, 138 ms at 10M, 837 ms at 100M. Its trigram index reads
every HRID that has each of its trigrams, and an HRID's digits' trigrams
are in nearly every one.

Sorting by when entities last changed sorted every row too. Its index
leads with the type, which the query didn't name. Ties were also a
problem: a bulk import writes its rows at once, so millions share one
time, and their order didn't match the index's.

## Decision

**Searches plan for a page, in their own transaction.** Every search
already runs in one with a time limit. In it:

- merge joins are off, so each row's other tables are found by key, a
  page's worth wherever the page is;
- Postgres reorders up to 12 joins (`join_collapse_limit`,
  `from_collapse_limit`), which covers a type's tables, its projects and
  its caller's roles.

**Sorted pages read values, then blanks.** Entities with a value come
first, in an order the field's index reads. Descending, that's backwards,
with ties newest first: descending reverses ascending exactly, ties too.
Entities without a value come next, oldest first. A cursor in the blanks
goes on among them.

**Text shaped like the start of an HRID finds the HRIDs it starts.** A
prefix, a hyphen and some digits (`prt-0333`, in any case) is matched by
the HRIDs' own index, which reads only those. Other text still finds the
HRIDs it's in, and titles' text either way. An exact ID still leads the first
page. To fill the page, search by ID prefix and by title or notebook text
separately. Each branch applies the same visibility, conditions, cursor
and order before taking the page plus one row. A later row already has a
full page and the extra row ahead of it in that branch alone. The outer
query selects the combined keys once each and uses the same order. A
broad prefix can stop early, and a single match needs no scan of other
records' titles. Grid pages, counts and exports all use the same
half-open range for an ID prefix. In the column's
C collation, incrementing the last byte of the uppercase prefix gives
the exclusive end. A shaped prefix ends in a hyphen or a digit, so
`ZZ-` stops before `ZZ.` and `PRT-09` before `PRT-0:`. A literal
`LIKE` could choose the trigram index even for a million matching IDs.
A prepared `LIKE $1` could lose the range altogether.

**Start an ID search with keys.** After a first large import, the
planner can still expect four records. Joining the type's tables and
project links before checking even one exact ID timed out at 20,000
proteins. Read exact keys first. For a prefix ordered by HRID, seek
to the range and cursor in `(hrid, uuid_send(id))` order, using the same 32,768
key window as the name search below. For a cursor inside the
range, the strict comparison on the pair replaces the starting bound
in either direction. Keep only the opposite end of the range. This
seeks within ties and avoids starting a backward scan at the prefix
ceiling. Repeating the cursor HRID as a scalar bound made PostgreSQL
multiply two estimates of the same restriction. Halfway through a
million IDs of one type in 10M rows, it estimated 29,643 keys and
sorted a bitmap of 500,000. With one start it estimated 497,674,
read the first 32,768 in order and took 13 ms instead of 127 ms.
Check the type and links of each candidate by key. Only a full
window with too few visible hits continues
from the reader's project links, beyond the last pair and inside the same
range. A reader with 25 records can finish without walking millions of
invisible IDs. A common sort column needs no inherited fields. Load the
page by key and fetch its creators separately so the creator index
cannot drive the search either.

Bound the permission check to the candidate keys too. A second session
can analyze a project's links during a first import and see two committed
links in thousands of new pages. A correlated lookup then scanned 10,002
links per key. Hashing the whole project instead took 676 MiB of private
backend memory at five million links. A hashed subplan cannot spill to
disk. Keep the key membership test inside the link lookup, as
`= ANY (SELECT ...)`, so a sequential scan can check each link against
one hash of the window and only matching keys enter the permission set.
With current estimates the database can probe the unique index directly.
Check each branch before its limit and load only those authorized keys
in the same statement. Sort the final HRID page by the non-null pair
`ROW(hrid, uuid_send(id))`. With separate order columns, PostgreSQL walked 103
index buffers to fetch a single UUID in the tied-cursor test.

For a small scope, start the window from the reader's links instead.
For a large one, the window bounds visibility checks but an obsolete
estimate of four rows can still turn the range into a bitmap scan and
sort. On PostgreSQL 17 and 18 even a one-key limit read all 40,000
matching keys. Following [PostgreSQL's guidance on bulk loads](https://www.postgresql.org/docs/17/populate.html#POPULATE-ANALYZE),
the importer refreshes the affected tables after commit (ADR 0056).
Until then the cost can grow with the range. Title matches start from
the title fields and check the concrete type on a hit, so this work
doesn't multiply by the number of records of a type. At one million
proteins on a shared runner, a reader of every record searching
`PRT-0` waited 1.2 to 2.0 seconds for the HTTP response with estimates
from four rows, in both orders and scopes. After analysis those same
requests took 120 to 180 ms. A successful post-commit analysis closes
that window without waiting for autovacuum.

**Keep the same bound when preparing the page.** Look up child notebook
entries by `part_of_id` and compare both owners by primary key. With
statistics from five records, even joining one owner column to the other
owner's scalar lookup walked 500,009 records for one child. Looking up
both owners by key visited 11 rows across the plan.

Check signature evidence and excerpts against the links of the records
on the page. Supply known keys as one UUID array at execution. When the
page is larger than the estimated table, a literal list of 200 keys can
make PostgreSQL scan every record. The same permission checks apply,
including access to the specific project for a scoped excerpt.

For an explicit set of keys, use `CASE` to test project membership as
a filter on the links for each entity. With 102 readable projects,
200 evidence keys took 15,275 searches of the project-leading index.
With 1,000 projects the plan switched to a scan of the whole link
table. Filtering by project after the key lookup took 200 searches in
both cases and with all 10,001 projects. When the planner saw just two
committed links during a load of five million, it scanned the links
once and kept only the 200 keys. The backend had 17 MiB allocated
while that hash was live.

Start the text branch from the distinct matching keys, including when
searching one project. A lateral lookup checks each key against the
filtered records. Its one-row limit keeps PostgreSQL from reversing the
join and walking the ID index in the hope of finding enough matches.
The lookup returns whether its row is past the cursor. Filtering on that
answer before taking the page avoids a range scan per matching key.
Allow hash joins inside the search for notebook hits even in one project.
Otherwise joining two lists of hits can compare every pair.

**Page notebook hits separately in wide searches ordered by ID or HRID.**
When the search includes notebooks, apply the cursor to the document
hits too. A deep page used to compare 90,051 hits with 10,001 visible
keys and reject 900 million pairs. Carry the HRID from the entry read
when checking notebook access. Order the distinct document hits past
the cursor and number them in batches of 128. Check project links,
including shares, to skip keys without a readable project. The usual
access and filter query decides which records in each batch qualify.
Keep their order across batches and within each batch.

Check each batch's documents for a newer numbered edit before taking
the page. Checking every matching passage first meant probing both the
document and edit indexes 100,001 times for a common phrase, even if
the first batch supplied the whole page. A matching note stands on its
own when the document is out of date. Keep that fact when combining hits
for the same entry, after checking access to the note's source. The
checks on files and captured results still apply to their own hits.

Each query takes a page and one extra row in the same order. Collect
both sets of keys in one UUID array. Fetch records by primary key with
`= ANY`, then take the page and extra row in order. An entry matching
both its name and a passage occupies only one place.

With `IN (subquery)`, PostgreSQL could walk the HRID index and compare
each preceding row with the combined keys. On the performance seed,
the globulin search rescanned 104 keys for 21,068 rows. With autovacuum
off, eleven samples from `ANALYZE` all gave 4,524,742 row visits and
14,477 buffers. Vacuuming the project links reduced that to 13,071
buffers but left the visits unchanged. Two further samples on the
same rows and visibility map gave different plans. The first kept
the nested loop. The second used a hash join with 198,551 visits and
13,276 buffers. Vacuuming the entities then gave 178,465 visits and
12,587 buffers. The array makes the final lookup independent of that
join choice.

Use the readable project IDs already resolved for the request in the
visibility predicate. Looking them up again through the projects table
hid the link counts from the planner. In a project with ten million
records it estimated 200,000 links and grouped all ten million before
checking the one matching key.

**Start a plain text search from links when there are at most 50,000.**
Look for link 50,001 in the requested readable project or, without a
project, across the reader's projects. Count shares too. The probe only
chooses how to find candidates. The search reads the links again and
applies the usual visibility, filters and text checks. A record linked
twice appears once. Every sort and the count in search use this rule.

Resolve the reader’s projects once when building a text search, including
one inside a collection. Otherwise the database can scan every link for
the probe and again for the page and count. A CSV download takes a new
snapshot for each page, so it resolves access again at each cursor.
Checking a search for later use validates the input without looking for
matches or probing links.

At most 50,000 links, look up the linked keys and check their titles.
Above that, keep the existing search starting from indexed hits or the
requested project and type. Starting from links everywhere would read
millions of records to find one rare word. Starting from hits everywhere
timed out on a word in every name for a reader with just 10,121 links.

On ten million proteins the first page in record ID order took these
times in milliseconds in the link-first trial, including the probe
(about 5 ms at 50,000 links). These measurements used 64 MiB of
PostgreSQL work memory. The same threshold held at 4 MiB.

|   Links | Aldolase (10 hits) | Kinase (1%) | Globulin (10%) | Protein (all) |
| ------: | -----------------: | ----------: | -------------: | ------------: |
|   1,000 |                 45 |          47 |             63 |            81 |
|  10,000 |                 84 |         105 |            124 |           135 |
|  50,000 |                328 |         366 |            379 |           488 |
| 100,000 |                681 |         719 |            753 |           991 |
| 300,000 |              2,090 |       2,140 |          2,251 |         3,040 |

At 50,000 links starting from names took 75 ms for aldolase, 763 ms
for kinase and 2,837 ms for globulin. The fixed limit leaves half the
one-second page budget even for the most common word in the trial.
It needs no estimate of the number of matches.

For a general predicate with one type in a given project, reuse the
existing `scoped_type` query. It already joins the project's links and checks each title by
key. Adding a second link check through an array made PostgreSQL
estimate ten keys and one matching record. It joined the inherited
tables for all 10,000 proteins before sorting, using 350,179 buffers.
Starting at the project link index let it sort before those joins,
using 82,744 buffers. Across types the array wins. Without it a walk
in record ID order passed too many unrelated records.

These are medians in milliseconds for the first 100 results for
`protein` in ascending record ID order, in a project with 10,121
links. The reader could also open the project with ten million rows.
Each cell gives five interleaved runs at each of 4 and 64 MiB.

| Types                     | Project join only | Join and array |
| ------------------------- | ----------------: | -------------: |
| Protein                   |         136 / 142 |      445 / 447 |
| Protein and NotebookEntry |         872 / 873 |      298 / 362 |
| All                       |     1,059 / 1,063 |      347 / 355 |

**Read a small project's keys, title matches and records in one snapshot.**
For the grid of one type, read up to 50,001 links. If the project fits,
bind those IDs to the title tables in one statement, then to the
record and permission lookup in another. The title tables hold fields
inherited from parent types. The final lookup checks the requested
type, filters and current access before cutting the page. Materialize
those rows before sorting. A limit on the lookup itself can make
PostgreSQL walk the record ID index for a predicate on UUID alone.
The array holds at most 50,000 keys (800,024 bytes in PostgreSQL).
Above that limit the single-type project join suits common words. On a project
with 60,000 links and ten million matching titles elsewhere it
answered in a median of 411 ms over three runs. Collecting all those
hits first timed out.

Bind the hexadecimal UUIDs as one array parameter with a `::uuid[]`
cast. Reuse the encoded value for the record and access checks.
With 10,121 links the driver spent 48 ms formatting lists of UUIDs.
The page took 256 ms with lists and 213 ms with hexadecimal text.
Binary binding took 200 ms but required replacing Django's cursor.
The text parameter keeps the ordinary ORM and tracing path.

**Count text hits only when the project overflows the link limit.**
For one type in one project, a rare word can leave a page short even
after the last match. Looking for another record by testing each
linked title took over 15 seconds for ten matches in ten million
proteins. Starting from titles for every word also timed out when the
ten million matches were in other projects.

Keep the link probe first. Only above 50,000 links, count up to 1,001
distinct candidate IDs for a word of at least three characters. Limit
each source before combining them. The same record can match its title
and its record ID. Each source supplies unique IDs, so if one reaches
the cap the union must also reach it. At the cap keep the project join.
Below it, look up the hits by key. A limit can bound the rows returned
by a trigram scan without bounding the work to build its bitmap.

On ten million proteins, the median time in milliseconds for both
probes over five warm runs was as follows. Limiting each side to
50,001 had taken 1,103 ms for kinase at 4 MiB. The smaller hit cap
leaves room for the page itself within a second.

| Word     | Candidate IDs | 4 MiB | 64 MiB |
| -------- | ------------: | ----: | -----: |
| Aldolase |            10 |   8.4 |    8.3 |
| Kinase   |        ≥1,001 |  51.2 |   35.4 |
| Globulin |        ≥1,001 |  11.2 |   11.1 |

The kinase page took 121 ms before the change and 165 ms after it
at 4 MiB, including 43 ms for the hit probe. At 64 MiB the page
went from 120 to 151 ms. The GIN trigram index only supports
bitmap scans. It built the bitmap for all 100,000 kinase matches,
then the heap scan stopped after finding 1,001. Ordering the probe
by name or by UUID made PostgreSQL fetch and sort all the matches
first, taking 1,739 or 1,936 ms. Neither B-tree can seek a substring
in the middle of a name.

A warm page of all ten aldolase matches took 58–59 ms and the CSV
took 46–48 ms. The first request in the test process took 1,495 ms.
Loading the URL configuration accounted for about 1,400 ms in a
repeat. The web server loads it at startup.

With 60,000 links and ten million matching titles elsewhere, the
median of five empty pages rose from 371 to 373 ms at 4 MiB and
from 367 to 369 ms at 64 MiB. The hit probe took 1.3 ms. With
10,121 links neither version counted hits and both took 214 ms.

The count chooses a plan. It is never shown as a total. The search
reads the matches again with its own filters and access checks before
sorting or cutting a page. This includes CSV pages, which take a new
snapshot at every cursor. Across types or projects the existing wide
search already uses indexed hits or an ordered window. It needs no
extra count. Searches for record IDs and short substrings keep their
existing plans.

Start the repeatable-read snapshot before resolving projects. A later
page takes a new snapshot. Read the displayed records' project links
once for all their readable shares and keep the owner first.

During a first large publication another connection can measure a large
physical table with almost no committed rows. PostgreSQL can price every
index at a page, even for an ID lookup on an index starting with HRID.
A correlated lookup may then walk that index once per key. A bound
array lets one pass answer the whole statement.

For a page of known IDs, `access.by_ids` takes the keys as rows and
builds one UUID array for the primary key. The grid, its registry
entries and both signature revision checks use this predicate. Read
each registry reference only after finding the entry. With zero
estimated rows on PostgreSQL 17, joining the registry first could
walk the registry index even with an explicit order by ID. On 100,000
records and their entries the join read 5,238 blocks for two IDs. The
primary key needed four for the entries.

A page of keys for a single type can read Entity without joining the
type's own table. Apply that type constraint in the access query. Plan
the check on a saved view's targets only if the page can contain a view,
including a subtype. Keep the project and sharing checks on every page.

During a first publication, sampling the project links can miss the one
committed link or count it as four. With four estimated links and zero
estimated entities, PostgreSQL 17 and 18 both priced the target check
into a protein page even though no protein is a view. The page scanned
507,937 Entity blocks. The grid touched 691,756 blocks in total, up from
55,229 at one million records. Restricting the type alongside the access
check restored the primary-key lookup. The page statement touched ten
blocks at ten million records, including five for the link check.

For the grid’s correction rules, find signatures by active users on the
page’s records, their entries and other holders of those entries.
Exclude withdrawn signatures. Only then read the signed records
and their entries by key to check both revisions. With no signatures,
neither revision lookup runs. A join starting from records read 584,771
shared blocks for this check alone during a first 10M publication.

The publication Scale test keeps the writer transaction open on
PostgreSQL 17 and 18. For a tenfold load increase it allows 12.5 times
the median shared blocks
(hits plus reads). Runner load affects elapsed time, so the median
wall-time ratio has a looser limit of 15. Every 10M request must
still take less than 15 seconds. The test also
checks index work because a single search can still walk an index.
Allow one linear pass for the range at near-zero estimates. A lookup
by an array of record IDs must use the primary key. Multiple probes
must use a leading equality and stay within eight blocks per key.
PostgreSQL 18 can count an index search for each element of an array.
The same batch lookup checks all the hits and their permissions. On
the performance seed this reduced the Entity probes for 1,301 globulin
hits from 1,301 to 101 across 11 batches and their block reads from
3,903 to 478.

The wide continuation can still read a secondary index once per
128-key batch at a zero estimate. In a forced two-batch lookup
during publication of 100,000 records, PostgreSQL 17 read 3,618
index blocks and PostgreSQL 18 read 4,962. The continuation test
bounds these two batches separately from the real single-array
requests. Stopping after a fixed number of batches would break
the total and could require a cursor containing an unreadable key.
Sorting every candidate together spilled several GiB and timed
out on ten million matches.

**Bound the ordered name search across types.** Above the link limit,
a plain word ordered by record ID across types including notebooks
can match millions of names. A nested loop rescanned a materialized
list of a million matches for each preceding notebook. Sorting every
hit up front also timed out. A hashed lookup depended on both an
accurate row estimate and enough memory to hold the full set.

In the same snapshot as the notebook search, read the first
32,768 ordered keys past the cursor. Use (record ID, ID) for record
ID order and ID for creation order or the default order. Check each name
and record ID by key, applying the usual visibility and filters.
If a full window yields too few rows, take indexed name and record ID
hits strictly beyond its last pair. Check those in batches and order
the visible results. An empty or short window already reached the end.
Ties use the same ID direction on both sides of the boundary.

With 4,096 keys, globulin timed out. With 16,384, kinase still took
2.7 to 4.5 seconds. At 32,768 all 60 wide requests in this order
answered in 156 to 490 ms. The window depends only on the requested
order and types once the link probe has ruled out a small scope.
PostgreSQL work memory stays at the deployment setting.

**Bound the work beyond the window.** A two-character substring has
no trigram for the index to seek. For fewer than three characters and
more than 500,000 readable project links, use the window alone. Probe
for one link past the cap, including shares. A short window has reached
the end. A full one must supply the page and its look-ahead to prove
the answer. Otherwise ask for a narrower search.

The same rule applies in either direction. What matters is where the
matches sit relative to the cursor. On the ten million protein grid,
record IDs have leading zeros and names run from `P1` to `P10000000`
without padding. Searching for `P1` in ascending record ID order finds
the 101st match at `P189`. Descending, the first name matches but the
next is `P1999999`. Reaching the 101st at `P1999900` would visit
8,000,101 proteins and their registry entries, about 16 million keys.
Before the bound the first page took 82–83 ms ascending and reached
the 15-second limit descending. The bounded read kept the ascending
page and refused the descending one in 193 ms. Refusing both would
discard an answer the window can prove.

For a word across projects, the window can fall short when almost
every hit is hidden. Only then read up to 250,001 name and ID hits.
Count the work before deduplication so a union cannot collect millions
of rows first. At most 250,000 hits proceed to the batch permission
checks. This includes a word matching one protein in a hundred on
the ten million record grid. These limits use actual rows. They apply
to plain pages in ID, creation or record ID order. Project-scoped
words, HRID prefixes, field conditions, runs and collections retain
their own plans.

On overflow, return no rows or cursor. The list and search endpoints
return HTTP 422 `search_too_broad` with `narrow_by` set to `term` for
short or project-scoped searches and `project` otherwise. The hint
depends only on the request. It reveals no counts, matches or project
identities. A text page that reaches the statement limit receives the
same problem. A predicted unindexed sort remains `search_too_slow`.
Searching everything (ADR 0176) reads its groups with the same bounds.
A group past them shows no count, as one that runs out of time does.

On the same ten million proteins and 12,001 notebook entries, the
replay checked IDs, order and continuation. The last two columns
count pages answered by neither earlier query that now returned,
and pages answered by either earlier query that stopped returning.
No page under the one-second budget crossed it.

| Work memory | Scope                      | Requests | Before #777 | #777 | New | Gained | Lost |
| ----------- | -------------------------- | -------: | ----------: | ---: | --: | -----: | ---: |
| 4 MiB       | Wide, across types by HRID |       30 |          20 |   22 |  30 |      8 |    0 |
| 4 MiB       | Small scopes               |      108 |          94 |   92 | 108 |     14 |    0 |
| 4 MiB       | Other wide requests        |       76 |          60 |   60 |  60 |      0 |    0 |
| 4 MiB       | Total                      |      214 |         174 |  174 | 198 |     22 |    0 |
| 64 MiB      | Wide, across types by HRID |       30 |          20 |   22 |  30 |      8 |    0 |
| 64 MiB      | Small scopes               |      108 |          92 |   92 | 108 |     16 |    0 |
| 64 MiB      | Other wide requests        |       76 |          59 |   59 |  59 |      0 |    0 |
| 64 MiB      | Total                      |      214 |         171 |  173 | 197 |     24 |    0 |

The previous embedded collection query evaluated membership separately. With three shared aldolase records, freezing the
collection took 322 ms. After granting access to the large project,
freezing took 4,129 ms and preserved the same three members. Reading
the embedded collection then hit the 15-second limit on both versions
of the link probe comparison. PostgreSQL sorted 10,021,801 links
and checked the materialized matches during an ordered table walk.

For a wide dynamic collection with a search term, start from distinct
hits of the saved search. Check the saved and outer filters and both
project scopes on each batch before ordering and limiting. When the
outer type restriction already determines which types use the field,
a name hit needs no second join back to the parent type. Freezing the
collection still uses the saved search in its own order.

**Sorting by an entity's own columns names the type** (and its subtypes),
so the index on the type and the time serves it. When no type is
specified, the index on `(hrid, uuid_send(id))` orders records from every type in
either direction. It replaces the partial index on hrid for records
linked to entries. It serves the same equality lookups and breaks ties
between records of a shared entry. In byte order (see the amendment) the
same indexes serve a prefix too, as one range of each.

**A sort no index serves is refused at once when it's too long for a
page.** Before running one, the search asks Postgres for its estimate.
If the sort would take more than 1M rows (about half a second), the
search answers straight away. It doesn't wait out its 15 seconds. The
answer names the field:

> Sorting about 100 million proteins by Temperature optimum would take
> too long: it isn't indexed. Narrow the search with conditions on
> indexed fields, or sort by an indexed field.

Narrowed by an indexed condition, the same sort is fine, and runs.

**A load test proves it** (`test_scale_grid`: `make check-scale-grid`). A
project gets 100M proteins:

- one is made through Iki and copied in bulk, as a restore loads a
  database: each copy is a registry entry of its own, with the identity
  hash Iki would give it, and the project's record of it (ADR 0115);
- its indexes and unique constraints are built afterwards.

A small version, of 1,000 proteins, runs in every check, so the copying
keeps up with the schema before the nightly run needs it.

A Viewer then opens each kind of page, and each page has a budget of one
second (the median of five tries):

- the first page, the next, and one 90% of the way in;
- newest first;
- sorted by ID, last changed, and an indexed field, each with its next
  page;
- filtered by an indexed field and by name;
- searched by HRID;
- sorted by an unindexed field, which is refused at once.

The database is then 119 GB, more than CI's runners have, so CI runs the
test nightly at 10M rows (`.github/workflows/scale.yml`), and 100M runs
before a release, on a machine with the disk.

## Consequences

- A page takes about the same time at 1M, 10M and 100M rows. At 100M,
  locally (median of five, milliseconds):

  | Page                                  | 100M rows |
  | ------------------------------------- | --------- |
  | First, next, and 90% of the way in    | 30–33     |
  | Newest first, and its next page       | 31–32     |
  | By ID, either way, and the next pages | 61–70     |
  | Last changed first, and its next page | 54–86     |
  | Heaviest and lightest, and next pages | 52–66     |
  | A LIMS ID; a narrow weight range      | 22; 83    |
  | Names containing some text            | 84        |
  | An unindexed sort, refused            | 33        |

  Searching for an HRID by its start takes 55 ms at 10M rows, where the
  trigram search took 138 ms.

- Text like `RT-0333` finds HRIDs that start with it, not PRT-033333333:
  people type an HRID from its start.
- Descending sorts order ties newest first.
- An unindexed field can't sort a large type's grid, only a narrowed one.
  A plugin indexes the fields people sort by (`indexed: true`).
- A field's index is on the field alone. Ties among equal values are
  sorted within each value, so a field with millions of rows sharing one
  value sorts those millions. The time Iki keeps (when an entity changed)
  is indexed with the ID, so it doesn't.
- The tests' Postgres has 1GB of shared memory (`/dev/shm`), not Docker's
  64MB: a parallel search over millions of rows needs more. A
  deployment's database (RDS, or CloudNativePG's in development) has its
  own.

## Amendment of 2026-12-22 — HRIDs are in byte order

**Context.** The HRID column sorted in the database's collation, which is
an operating system's locale (`en_US.utf8` in the tests). A locale's
rules change with its C library, so an operating system update can
reorder the same HRIDs. Every index on them is then wrong until
rebuilt. Locales also ignore punctuation at first: `AA1-000` sorted
between `AA-100` and `AA-200`, so a prefix's IDs weren't one range
of the ordered indexes. A separate pattern index (`varchar_pattern_ops`)
answered prefix searches, beside the three ordered ones.

**Decision.**

- **The HRID column has the C collation**: bytes compared as bytes, the
  same on every machine and through every update. HRIDs are ASCII
  (`^[A-Z0-9]{2,8}-[0-9]{3,}$`), so this is also code-point order. A
  hyphen sorts before every digit and letter, so `AA-` IDs all come
  before `AA0-` and `AA1-` ones, and each prefix's IDs are together.
- **The ordinary indexes serve prefixes.** In byte order, what starts
  with `PRT-00` is one range of the IDs' index and of the type's, so the
  pattern index is dropped, in the same migration and before the column's
  indexes are rebuilt.
- **Numbers past their padding sort as text.** `PRT-1000000` comes before
  `PRT-999999`. The order is lexical by design, as it was before: IDs
  sort as the text they are, in the grid, exports and cursors alike.
- **Cursors that carry an HRID are signed anew.** A cursor names a place
  in the order it was made in. Search pages sorted or tied by HRID, graph
  pages, and API lists keyed on one (storage places, file samples, apps)
  sign with new salts, so a cursor from before is refused as any foreign
  cursor is, and the list starts again. Cursors of other orders go on.
- **Folder names keep the database's collation.** A project's contents
  list folders and records together. The folders' names and the records'
  HRIDs are now separate sort columns, so names still sort as words and
  HRIDs by bytes, and neither decides the other's collation.
- **Only the column changes collation.** Text compared with HRIDs (an
  import's staging rows, a temporary table) takes the column's collation,
  since an explicit one outranks the default. Sequences start past
  existing HRIDs by their numbers, not their order (ADR 0033), and an
  import keeps a free foreign HRID as it is (ADR 0096): neither depends on
  the collation.

**Consequences.**

- Positive: the order of HRIDs doesn't move with the operating system, and
  no index on them can silently go stale.
- Positive: one index fewer to write. At 10M records the HRID indexes are
  479 MB smaller (the pattern index's 474 MB), and inserting 50,000 entity
  rows took 3,244 ms where it took 3,834 ms.
- Positive: pages are as fast or faster, with the same answers. On a copy
  of 10M records, before and after the change, through the API (median of
  interleaved rounds, milliseconds):

  | Page                                                  | Before      | After   |
  | ----------------------------------------------------- | ----------- | ------- |
  | An exact ID, every type                               | 294         | 293     |
  | `PRT-003` by ID, the grid, either way                 | 116         | 116     |
  | `PRT-0` by ID, every type, up and down                | 377/302     | 374/283 |
  | `PRT-0` by ID, a reader of 400 records, up and down   | 634/521     | 358/266 |
  | `PRT-003` by ID, a reader of 400 records, up and down | 2,269/2,176 | 361/269 |
  | `PRT-999` (no IDs) by ID                              | 89          | 88      |
  | By ID, the grid, first and 90% of the way in          | 88–89       | 88–89   |
  | A word (kinase, globulin, aldolase) by ID             | 99–495      | 99–489  |
  | Notebook text by ID, every type                       | 689         | 668     |

  For the reader of 400 records the page's queries read 236,000 buffers,
  where they read up to 1,165,000.

- Negative: the migration rebuilds the column's four indexes while it holds
  the entity table's exclusive lock. On a copy of 10M records (20M entity
  rows) the change took 75.5 s, during which reads and writes of records
  waited. It wrote 5.9 GB of WAL and 5.3 GB of temporary files. That only
  applies to a database made before M1. A new installation makes the column
  in byte order on an empty table.
- Negative: an open page in HRID order, and a link that carries its cursor,
  starts again from its first page once.

**Alternatives considered.**

- **Rebuild the indexes concurrently in byte order first**, so the
  column's change reuses them. Rejected: the partial unique index is always
  rebuilt (PostgreSQL never reuses an index with a predicate) and the check
  constraint is read again, so it would shorten the lock, not remove it, by
  a second, non-atomic path for databases that exist only before M1.
- **An ICU collation.** Rejected: ICU's rules change between its versions
  too. Only byte order is fixed.
- **Keep the pattern index.** Rejected: in byte order it duplicates the
  ordinary indexes.

## Amendment of 2026-12-24 — Seek within ties and keep UUID lookups on the primary key

A first import can put millions of rows into the indexes before another
session can see even one of those rows. An ANALYZE from that session
can report zero visible rows. PostgreSQL 17 and 18 then priced a UUID
lookup on the last column of an ordered index like a primary key lookup.
Looking for two IDs, one missing, read 18,076 shared blocks during a
publication of a million proteins and their registry entries. Looking
up each ID separately doubled the work. A statistics refresh after commit
cannot help a reader during the import.

**Keep the public order and express the last key as UUID bytes.** The four
B-trees order by HRID or modification time, each with and without a leading
type. Each ends in `uuid_send(id)`. PostgreSQL compares UUIDs in that same
16-byte order. The HRID indexes also include the raw ID as payload so a
32,768-key window can read IDs from the index. Without the payload that
window touched 32,968 blocks instead of 273 on 100,000 proteins. Neither
the expression nor the payload gives a plain `id = ANY(...)` lookup a
search key. The two-ID lookup used the primary key and read seven blocks
on both versions.

`RecordOrder` supplies the order and the strict pair comparison to the
grid, its HRID window, storage and plugin preflight. The signed cursor
still carries the value and UUID. A page of 50 in the middle of 100,000
records modified at once used to visit 50,051 rows including look-ahead.
Seeking on the pair visited 51 and read six blocks in place of 1,918.
Dropping the last key would make a page sort the whole tie.

**Keep the type first for one type.** With an equality on type, PostgreSQL
can drop it from the requested order. At a zero estimate both versions
then read 50,000 rows of the type and sorted them to supply 51. A closed
range with the same type at both ends keeps the type in the order.
The strict cursor compares the whole triple, including the type supplied
by the search. Keep just the opposite type bound beside that comparison.
A second start at the type boundary took 527 blocks to read 51 rows
backwards. With one start it took seven. Across types the cursor
compares only the value and UUID bytes.

**What the plan tests cover.** The reader runs on a separate connection
during publication. At a zero estimate it may read the range once,
including via a bitmap. It must preserve the ordering and cursor and
cannot see the new rows. After commit and ANALYZE the tests require a
direct ordered seek with bounded visits and blocks. No import pages
these lists inside its own transaction. A diagnostic there can see all
100,000 rows with zero estimated and can sort a bitmap of the range.

**Cost.** At 10 million proteins plus their 10 million registry entries
on PostgreSQL 18 the four indexes grew from 4.38 to 5.39 GiB, an extra
1.01 GiB (23%). Rebuilding them took 55 seconds. The schema migration
needs room for both sets and holds a table lock until commit.

Inserting a record and its entry went from 68.4 to 69.4 microseconds per
pair, about 1.5% more. These are medians of ten 10,000-pair batches per
layout on the same database, excluding commit and foreign key checks.
The ascending 32,768-key HRID window went from 3.7 to 4.4 ms and
retained its index-only scan.

## Amendment of 2026-12-29 — Notebook text starts from the next entries

Searching everything asks each group for 1,001 keys in creation order,
to count up to 1,000. On the performance seed with a 100,000-record
project, 209,097 records in all, `aliquot` is in every one of the
101,013 notebook entries. The records group took 1,679 ms of the
search's 1,771 ms in the database. Two parts did most of the work:

- The name window looked each of its 32,768 keys up in every
  registry's entry table, whatever the key's type: 843 ms for two hits.
- The notebook part read all 303,232 matching passages and grouped them
  into 101,013 entries, to keep the first 1,001: 807 ms.

**A key looks up only its own type's entries.** A registry entry's title
is checked only for records of that type, as a record's own title
fields are. The window took 223 ms for the same keys.

**Check the next notebook entries by key before reading every hit.** In
creation or ID order, take the next 4,096 indexed entries past the
cursor, and find their hits as a small scope finds its own. Each hit's
document is checked for being current in the page's batches, as a wide
page checks it. If the window yields the page and its look-ahead, or
holds every entry left, it is the answer. Otherwise read the indexed
hits beyond its last entry, and take the rest of the page from them.
Both parts run in the page's snapshot. A phrase in a quarter of the entries fills
1,001 keys from the window. Rarer text reads at most 4,096 entries by
key before its indexed hits. HRID order still reads every hit.

On the same seed (test VM, one slot, median of three warm calls, in the
database):

| Search                                   | Before (ms) | After (ms) |
| ---------------------------------------- | ----------: | ---------: |
| Everything, `aliquot`                    |       1,771 |        497 |
| Everything, `development`                |         654 |        262 |
| Everything, `kinase`                     |       1,011 |        483 |
| Everything, `globulin`                   |       1,079 |        557 |
| Everything, `retain` (no match)          |       1,001 |        469 |
| Records of every type, `aliquot`, 1 page |         794 |        138 |

The groups, their counts, their first results and their order were the
same. With a 121,000-record project, 251,097 records in all, searching
everything for `aliquot` took 511 ms. A window of 8,192 entries took 40
to 70 ms more on each search. The Scale workflow's first pages check
holds searching everything for a word in every entry at one second, with
its records counted as "1,000+" (`make check-scale-first-pages`).

**Searching everything shares the name budget.** Its groups read at most
250,000 hits beyond the name window, as the grid does. A word in
millions of names hidden from the reader answers at once, without a
count, rather than reading them until the time limit.
