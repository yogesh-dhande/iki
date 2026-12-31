# 0381. The web app has fixed responsiveness and load budgets

- Status: Accepted (the type catalogue's budgets added by [0438](0438-the-type-catalogue-is-read-once-and-revalidated.md), the record list's by [0445](0445-the-record-list-asks-for-its-first-page-once-it-knows-the-project.md))
- Date: 2026-12-11

## Context

A lab's records, runs and notebook entries pile up for years. Pages that were
quick on a test project can lag on a real one: a grid that draws every row it
has loaded, a document that redraws all of its blocks for each keystroke, a
request that waits on something no one is looking at. ADR 0379 holds the server's
queries and the science to fixed budgets. This decision does the same for what people
see in the browser: how soon the page answers what they do, how soon it is
there, and whether anything holds the main thread. Each check uses a fixed
reference budget. The load checks adjust it
for the speed of the machine running them.

## Decision

The checks run against the shared large seed (`iki-server
load_performance_seed`), in a deployment of first-party plugins, served by the
real server with its least-privileged role. The seed has a project of 33,000
records (12,000 tubes and 12,000 notebook entries), a notebook entry of 200
blocks at its 121st revision, a 384-well plate with every well assigned, a
request that sent 1,000 samples in ten boxes, 12,000 runs and an 8,835 bp
plasmid with 27 features. `server/tests/ui_flows.py` has what a person does on
each page:

- the record list: scrolling it past its 250th row, typing a tube's ID into
  its search, and opening the tube from the results;
- the long notebook entry: clicking into a block, writing in it until its
  draft is saved, and switching to its History and Audit trail tabs;
- the record's history and audit trail, each opened as a page;
- the plate's values, then its Plate map tab;
- the request: checking and unchecking five of its sample rows;
- the run list, then its next page;
- the plasmid's record, its sequence's record and the Sequence tab;
- the search dialog and a record's menu, each opened and closed from the
  keyboard or the mouse.

The browser measures itself. An init script observes Event Timing (`event`
entries with `durationThreshold: 16`), Long Tasks and Long Animation Frames
before the page's own scripts run. Chromium has all three. Each flow runs once
unmeasured first. Its measured runs each open a fresh page in that browser
context, so each fetches page data while reusing the app's static assets, as for
anyone who has opened Iki before.

| Budget         | What is measured                                                                                                                                                                                |    Limit |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------: |
| Responsiveness | Each interaction's slowest Event Timing duration: from the input to the next paint after its handlers ran. This is what INP takes. An interaction painted within 16 ms has no entry and passes. |   200 ms |
| Time to usable | From the start of the navigation, or of the interaction that brought new content, until the content is painted and the main thread is free to answer.                                           | 1,000 ms |
| Main thread    | The longest task that starts or ends during an interaction.                                                                                                                                     |   200 ms |
| Rendered rows  | Rows a virtualised grid or paged list renders, whatever it holds: 60 for the record grid and the sequence viewer, 100 for request lines, runs and audit trail entries.                          |    Exact |

Time to usable has one definition everywhere. Each page or new content has a
predicate for its main content, such as "the grid has drawn its first record"
or "the 200th block is drawn". It is checked in each animation frame, and the
page's clock then is when the content was painted. The page is usable at the
end of the last long task that starts before its main thread then stays quiet
for 300 ms. In an engine without Long Tasks, it is usable once it is painted.

On every pull request, the test suite runs what is exact. In Chromium, no task
holds the main thread past its budget during the interactions, and each grid
and list renders no more than its bound. Firefox and WebKit run the same flows
and must complete them. Their timings are not held to a budget, because WebKit
has no Event Timing and Firefox's Long Tasks support is incomplete. Nightly,
`make check-ui-timing` runs each flow three times in Chromium after its warm-up
run, and holds the median of each measurement to its budget. A failure names
the page or interaction, the budget and the measurement, and lists the three
runs.

Both browser checks measure the runner with the same fixed JavaScript
work on a blank Chromium page. Each sample takes the median of five
rounds after a warm-up.

**Page loads.** The test VM takes 25 ms per round at native speed.
Nightly, sample the CPU before each flow and use the median across
flows. On slower runners, multiply the page load budgets by that time
divided by 25 ms. Faster runners keep the reference budgets.
The reference budgets are 1,000 ms for a page and 660 ms for the
[record list](0445-the-record-list-asks-for-its-first-page-once-it-knows-the-project.md).
For a [first visit over a slow link](0438-the-type-catalogue-is-read-once-and-revalidated.md),
sample before each timed visit and take the median of those samples.
Allow the full page budget for loading and running the app, plus a
fixed 1,000 ms for the emulated link. The browser runs at native speed.
The report gives the samples, the resulting budgets and the actual page
times. The 200 ms interaction and main-thread limits stay fixed.

**Notebook editing.** The slow-CPU check targets 104 ms per round,
the duration measured at the original 4×
slowdown on the test VM. Chromium's slowdown is nominal, and some machines slow
down by less than it says, so the check measures each rate it tries and
corrects it until a round is within 10% of the target. It runs at native speed
when the machine already takes that long. The speed of a shared machine can
also change while the notebook is open, so the check measures it again
afterwards. An edit counts only if the CPU was at least as slow as the target
both times. If the edit is over its budget, it counts only if the CPU wasn't
slower than the target either time. The check tries six times, then skips.
The skip is allowed only on GitHub's hosted runners. The local gate, which every
pull request passes before it merges, fails on it, so the check can't quietly
stop running. A failure message gives each measurement. The main-thread budget
is still 200 ms.

## Changing a budget

A budget is changed only when the work has legitimately changed: the page
shows more, or the seed holds more. First investigate the failure on the same
seed. A Chrome trace of the flow shows what the main thread did. The page's
requests show what it waited for. Fix a regression. To change a limit, put the
old and the proposed limit in the pull request with the measurements from three
nightly runs. The limits are in `server/tests/browser_performance.py`.
Responsiveness stays at or under INP's 200 ms "good" threshold. Record a change
to this decision in a superseding ADR.

## Consequences

The first runs found four problems, and each is fixed in the pull request that
added the checks:

- Postgres compiled plans just in time. The unread count that every page's
  `/api/v1/me` asks for touches no rows. Its permission subqueries put its
  estimated cost in the millions, and compiling took 3 s. Every connection now
  runs with `jit=off`.
- A record's page drew its tabs and body from a component that was loaded
  only when it was first drawn. It suspended, and React reveals what a fallback
  stood for no sooner than 300 ms after showing it. The record route now loads
  that component with its data. It also loads the parts its Overview draws for
  the record's type, such as a notebook entry's document.
- Each of a notebook entry's blocks read the entry's whole body to find
  itself. With 200 blocks, this made 40,000 block copies on each draw. The body
  is now read once per revision, with an index by block.
- Each section date made a new date formatter. One formatter is now made and
  reused.

The request overview needs record links for what it sent. The request response
returns their titles, IDs and link metadata in shipment order. Opening a link
loads its record. The request line table has its own paged reads.
