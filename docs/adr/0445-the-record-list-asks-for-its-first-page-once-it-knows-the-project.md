# 0445. The record list asks for its first page once it knows the project

- Status: Accepted
- Date: 2026-12-30
- Builds on [0381](0381-the-web-app-has-fixed-responsiveness-and-load-budgets.md)
  and [0438](0438-the-type-catalogue-is-read-once-and-revalidated.md)

## Context

A project's Entities tab is where most people start their work: its grid
of records. Its first page is one search (`POST /api/v1/entities/search`,
100 records), and the grid is usable once those records are drawn. The
page reads the session, the project and the installed types, the
project's header (`/projects/{id}/page`), the tab's own views
(`/projects/{id}/entities-page`), and, beside them, the counts and the
sidebar's lists.

Of these, the first page needs only the project, to search in, and the
installed types, to say what it searches for. Each read it waits on
before it is asked for adds that read's time to the page. The search
also says, for each of its records, what the reader may do with it: who
may set each of its states, which for a request sent to a service is the
service's people, and what keeps it from being drawn from.

A web pod serves its requests from one Python process. A page's reads
run beside each other, but they share that process, so what the server
does for each one counts towards when the first page arrives.

## Decision

**The first page waits on the project and the installed types alone.**
The route starts reading the project and the types at once. As soon as
both are known, it asks for the grid's first page, beside the header and
the tab's views. The grid finds the page there, or on its way. A view that
a plugin draws in place of the grid reads its own records, so nothing is
asked for it. A first page that fails isn't asked for again when the grid
appears: the grid shows why it failed.

The grid's filter, sort and columns for an address come from one function,
which the route and the grid share. Both ask for the same page.

**A page of records is described with reads for the page.** The services
of the page's sent requests are read once, for all of them, and say who
may set each one's service states. Each type's draw guards are evaluated
once for all the page's records of that type, and for the records their
material came from. The signatures given on the page's records are read
with one query whose terms don't grow with the page. What the page says
of each record is unchanged, and so are the checks behind it.

**Budgets.** Every pull request checks, in Chromium, Firefox and WebKit,
that the record list asks for its first page while its header and its
tab's views are still unanswered. Each pull request also checks that a
page of sent requests takes as many queries however many it holds, and
that a page's draw refusals match each record's own. Nightly, the record
list's time to usable on the shared large seed is held to 660 ms at the
test VM's speed, the median of three in Chromium. ADR 0381 scales this
budget with the runner's measured time for a fixed amount of CPU work.

## Consequences

On the test VM, the record list of the 33,000-record project, opened
again with the app's assets cached, is usable in 467 ms, from 557 ms: the
nightly check's median of three runs after a warm-up. Over seven runs, it
is 461 ms from 572 ms. Each change helps the other. With either alone, the
list is usable in 540 ms (the server's reads) or about 570 ms (the
route's). The search for its first page of 100 records takes 161 ms of
the server's time, from 207 ms, and 79 queries, from 85.

Over five nights with the same code, the record list took between 717
and 949 ms on hosted runners. The slowest night would have exceeded
the fixed 800 ms limit. Its replacement gives every runner the same
reference budget, adjusted for CPU speed.

Across 20 warm timings on four hosted runners, the largest upward
difference from the CPU prediction was 27%, on the request with
1,000 sample lines. Allowing that much variation on the record list
and a further 10% on the paired VM run gives 468 ms × 1.27 × 1.10, rounded up to 660 ms.
That catches a slowdown of about 40% from the test VM's median.
Both orders of the page's requests fit this budget on the test VM
and on all four hosted runners. The three-engine test on every pull
request holds the order directly.

The other reads of the page still share the process with the first page.
The counts the page shows are among them.

## Alternatives considered

**A smaller first page.** The grid sizes its columns from its first page
and says "100+" when there's more. A smaller one would change what the
grid shows.

**Holding the sidebar's and the counts' reads until the first page has
arrived.** It would give the first page the process to itself, but on a
deployment with several web pods the reads would have run beside it, and
everything they show would arrive later.
