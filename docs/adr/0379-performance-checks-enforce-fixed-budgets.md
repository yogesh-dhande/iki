# 0379. Performance checks enforce fixed budgets

- Status: Accepted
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

The same check asks a project viewer to queue a FASTA file of 384 proteins
by UUID. Each request must use at most 50 SQL calls and queue all 384 in
the requested order. Median wall time over three distinct selections after
warm-up must be at most one second. The clock stops when the API answers
that the export is queued. The background task writes the file separately.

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
| Structure parse                 | 1EMA mmCIF                       |          50 ms |
| Molecule properties             | Four drug-like compounds         |          75 ms |
| HELM parse and canonicalization | Sixteen modified 21-mers         |          50 ms |

## Consequences

A failure identifies the request or computation, the limit and the measurement.
Investigate it on the same workload and runner class. Check the SQL and plan
for a server change, or the input and result for a science change. Fix the
regression when the work can stay within its budget. If the workload or useful
work has legitimately changed, put the old and proposed limits and representative
measurements in the pull request, leave headroom for ordinary runner variation,
and review the new limits with the maintainers. Record a change to the decision
in a superseding ADR.
