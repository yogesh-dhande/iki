# 0442. Web sizing uses independent browser sessions

- Status: Accepted
- Date: 2026-12-30
- Refines: [0030](0030-tasks-live-updates-and-notifications.md),
  [0381](0381-the-web-app-has-fixed-responsiveness-and-load-budgets.md)

## Context

A web process handles several requests before someone can use a page.
The browser also waits for scripts, dependent reads and paint. A person
writing in a notebook waits for a save before moving on. Counting open
streams measures a different resource
([ADR 0030](0030-tasks-live-updates-and-notifications.md)).

## Decision

Size web pods against the time to usable in
[ADR 0381](0381-the-web-app-has-fixed-responsiveness-and-load-budgets.md).
Use the 95th percentile across page visits, with a one-second budget.
Report successful API requests per second and CPU alongside it.

Run `make setup` and `make check-scale-web` on Linux with Docker, cgroup
v2 and spare CPUs for Chromium. Two web pods and a four-thread task runner
share two or four logical CPUs, half the production replica counts on one
node. The chart's CPU requests set relative weights. Each container has a
1 GiB memory limit and zero swap. PostgreSQL and the browser run outside
these limits. The runner checks the active people's record assignments
once a second.

Each person has a separate account, browser context, session and 200-block
notebook. The browser opens three pages on the shared 33,000-record seed.
It searches the record list by tube ID, reads the first page of 12,000 runs
and edits a notebook block. Each visit waits for a personal event over the
app's own live stream. The test checks the search result and the save receipt.
People start at staggered times, stay on their web pod and read for six
seconds after each visit. This models someone moving quickly between tasks.

Warm each session through a complete cycle. For each load, take the median
of three 90-second rounds. Count completed API responses including conditional
reads. Each completed visit accounts for one received live update. Estimate requests
per active minute by multiplying the observed calls per cycle by 60 and
dividing by elapsed seconds per cycle, including the three reading intervals.

## Consequences

The table in [Deployment costs](../deployment-costs.md#web-capacity) gives
the measured range for this workload. Repeat it on the intended hardware
and allow for network delay, uneven routing, other pods and a node loss.
Use `IKI_SCALE_WEB_CPUS` and `IKI_SCALE_WEB_USERS` for comma-separated
lists of node CPU counts and sessions per pod. `IKI_SCALE_WEB_SECONDS`
sets the duration of each round. Larger loads show where queueing pushes
a page over budget. The test reports those timings and requires successful
reads, writes, live updates and background work throughout.
