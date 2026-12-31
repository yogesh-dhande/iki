# 0379. Performance checks enforce fixed budgets

- Status: Accepted (amended 2026-12-29: first pages are timed beside a 100,000-record project, and revision CSVs have a query budget; amended 2026-12-30: the short science budgets follow the hosted runners' medians, a timing failure reports its machine, and folder contents, project searches and notebook lists have fixed budgets)
- Date: 2026-12-11

## Context

A grid that waits on extra queries and a renderer that repeats a scientific
calculation both slow down everyday lab work. Fixed limits let a pull request or
nightly run fail when it makes those paths too slow. The requirements are about
the work that happens now. Each check reports its current measurement against a fixed limit.

## Decision

The server check loads the same synthetic assay-development projects that
development browsers can use. Run `make test-wasm` and `make check-performance`
on a test runner. The scope includes the record list and search, record page,
notebook draft, request lines, run list, assay plate, audit trail and the MCP
tools that search records or list runs and notebook entries.

Each route runs with 10 and 1,000 applicable rows. Lists use the API's 100-row
page cap in both calls. The tests assert the returned items and cursor so an
empty or failed request cannot pass. For detail routes the large cohort includes
the longer notebook and has a full 384-well plate. PostgreSQL statistics are
refreshed after the load. The test explains the real statements and parameters
from the large requests and permits zero sequential scans of tables with
10,000 or more estimated live rows.

The tests measure time inside the database cursor, including planning and
transfer back to the server. They warm each request before measuring and keep
the statement count fixed across the two cohort sizes. The limits live in
`server/tests/performance_queries.py`.

| Request           | SQL calls at most | Database time at most |
| ----------------- | ----------------: | --------------------: |
| Record list       |                40 |                150 ms |
| Record search     |                40 |                150 ms |
| Record page       |                90 |                300 ms |
| Notebook draft    |                35 |                100 ms |
| Request lines     |                35 |                100 ms |
| Run list          |                35 |                100 ms |
| Assay plate page  |                80 |                250 ms |
| Audit trail       |                25 |                100 ms |
| MCP record search |                45 |                150 ms |
| MCP run list      |                40 |                100 ms |
| MCP notebook list |                45 |                150 ms |

The grid also opens the archive's [first page](0445-the-record-list-asks-for-its-first-page-once-it-knows-the-project.md)
of 100 current records, most recently updated first, in at most 72
SQL calls. It includes a plate with 384 references, requests and
notebook entries with signed state changes available. The page reads
each type's values together and collects the IDs in each record once.
State, assignment and signature checks share the service projects and
use the review procedure and flow read with each record.

For counts, the reader's projects are read once. A link into a project
they can read establishes access to the record. In a project they can
only see, a record counts only through a link into a project they can
read. The checks on views and notebook templates apply in both cases.

The check also downloads two request histories of 100 revisions each. One
changes the title, the other alternates between two tubes. The CSV reader
checks every value in order. Both histories share lookups within each batch
of up to 200 revisions and 2 MiB of changed values, counting both sides of
each edit. A larger revision forms a batch of its own. The tube history may
use at most ten SQL calls more than the title history, with median database
time at most 300 ms over three downloads after warm-up.

The same check asks a project viewer to queue a FASTA file of 384 proteins
by UUID. Each request must use at most 50 SQL calls and queue all 384 in
the requested order. Median wall time over three distinct selections after
warm-up must be at most one second. The clock stops when the API answers
that the export is queued. The background task writes the file separately.

The server check gives two idle four-slot task runners staggered starts.
Each runner makes one queue query per idle poll and zero further claims
until work is available. Eight housekeeping passes over a simulated minute
make eight shared candidate queries. Each runner checks backup alerts once
in that minute. The daily storage check can also be due at midnight UTC.

Startup's objects are also kept out of the web process's garbage collections, which
stop every request, and a test checks this by counting objects.

A pull request also checks the exact computation count. A protein calculation
runs once for the inputs of a saved revision. Record-page renders and pinned
revision reads use its saved result. A new revision of a calculation's inputs
can schedule one new computation. The sequence viewer likewise reuses its DNA
melting temperature and CDS translation while rerendering unchanged inputs.
A HELM field parses again when its text changes.

The nightly science job takes the median of three invocations of each shipped
computation with local input. Plasmid annotation checks the whole plasmid against
the library, including the unseeded alignment fallback. It validates the result before comparing the time
with the budget in `scripts/ci/check_science_performance.py`.

| Computation                     | Workload                         | Median at most |
| ------------------------------- | -------------------------------- | -------------: |
| Plasmid annotation              | Public 2.7 kb pUC19 vector       |       1,500 ms |
| Pairwise DNA alignment          | Two 2.7 kb vectors, both strands |       1,000 ms |
| Structure parse                 | 1EMA mmCIF                       |          10 ms |
| Molecule properties             | Four drug-like compounds         |          15 ms |
| HELM parse and canonicalization | Sixteen modified 21-mers         |          25 ms |

## Consequences

A failure identifies the request or computation, the limit, the measurement and
the machine it ran on.
Investigate it on the same workload and runner class. Check the SQL and plan
for a server change, or the input and result for a science change. Fix the
regression when the work can stay within its budget. If the workload or useful
work has legitimately changed, put the old and proposed limits and representative
measurements in the pull request, leave headroom for ordinary runner variation,
and review the new limits with the maintainers. Record a change to the decision
in a superseding ADR.

## Amendment, 2026-12-29: first pages beside a 100,000-record project

The two cohorts show whether a read grows with the rows on its page. A
deployment also grows in ways they don't show: a project of 100,000 records, a
quiet project beside it, and one record that every tube refers to. The Scale
workflow's `first-pages` job (`make check-scale-first-pages`) loads the same
seed with its archive project at 100,000 records. Its copies are numbered with
five digits, or as many as they need, so a cohort can hold up to 999,999. In
that deployment the 10-record pilot project is the quiet project, and the
Myoglobin control protein, which about 100,000 tubes hold, is the shared
record.

Each first page a person opens is timed in the database, as the median of
three requests after a warm-up, and must take at most 300 ms. In the large
project that covers the record list, the Overview, the Entities tab, a tube,
the assay plate, the long notebook draft, request lines, runs, the audit trail,
the record counts and the MCP run list. In the quiet project it covers the
record list and its search, the folder contents, notebook entries, Entities
tab and runs. The entity types are timed once. The quiet project's audit
trail, its audit trail narrowed to one person and its Overview each have
a 100 ms budget ([0439](0439-revisions-keep-their-project.md)).

A project's header counts no records (ADR 0176), so it must take at most
50 ms in either project. The quiet project's record counts must take at most
100 ms and must be counted rather than left out. Postgres must also plan to
read at most a tenth of the million rows past which a count is left out, so
the quiet project would still be counted in a deployment ten times the size:
a plan that read every record in the deployment, rather than the project's,
would pass the million there. Beside the 100,000-record project it plans to
read a few dozen rows.

The same checks hold these reads to their budgets in
`server/tests/performance_first_pages.py`:

| Read                                             | Budget |
| ------------------------------------------------ | -----: |
| The shared protein's record page                 | 300 ms |
| The palette's search for a common word           |    1 s |
| The large project's folder contents              | 300 ms |
| A search for the name every tube has             | 300 ms |
| A search for a word in 1% of the tubes' names    | 300 ms |
| The MCP record search of the large project       | 300 ms |
| The large project's notebook list, API and MCP   | 300 ms |
| The MCP notebook list with a common title phrase | 300 ms |

Folders precede records. Each list contributes at most a page and one
look-ahead row to their combined order. For name and position the records
use the grid's HRID and UUID seek (ADR 0103). In a record search scoped to
one readable project and one type, the link to that project also establishes
membership. The page checks the type and the record's read rules before
taking any results.

The project notebook's [last edit index](0444-project-notebooks-keep-their-last-edit-order.md)
serves the first page through both the API and MCP. The MCP title search
uses a phrase in the archive's entry titles.

`make check-performance` runs the same reads on the seed's 12,000-record
archive with every pull request, so each is known to answer before the
nightly run times it.

## Amendment, 2026-12-30: short science budgets from the runners' medians

The nightly science job runs on GitHub's hosted runners, whose region and
processor change from night to night. Across 21 nightly runs from 2026-12-09
to 2026-12-29, the slowest medians were 3.3 ms for the structure parse, 4.8 ms
for molecule properties and 7.8 ms for HELM. Each of these budgets is three
times its slowest median, rounded up to the next 5 ms: 10, 15 and 25 ms, down
from 50, 75 and 50 ms. A computation that becomes about four times slower than
its usual hosted median fails, or about six times for HELM, whose medians vary
most. On the project's test runners the same computations take 4.1 to 4.7 ms,
4.9 to 6.6 ms and 3.8 to 5.8 ms, so they pass there too. Plasmid annotation
and pairwise alignment keep 1,500 and 1,000 ms, 2.4 and 3.8 times their
slowest hosted medians of 626 and 263 ms.

A timing check that fails also reports the machine: its processor, its logical
CPUs and how many the check could use, the load averages, the share of CPU time
the hypervisor gave to other guests while the check ran, and the calibration
the check used, where it uses one. The science check prints this after its
measurements. Its other computations' medians calibrate it: a slow runner slows
all five, a regression only the one it's in. A pytest test marked `timing`
(`make check-performance`, the web app's performance and timing checks, and
the Scale workflow's) adds a "Machine" section to its failure, and the slow-CPU
notebook check's failure also gives its CPU calibration. The budgets stay
fixed: these figures tell a slow runner from a regression, and a failure is
investigated with them rather than met with a lower bar.
