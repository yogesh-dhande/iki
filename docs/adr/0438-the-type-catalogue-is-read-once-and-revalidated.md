# 0438. The type catalogue is read once and revalidated

- Status: Accepted
- Date: 2026-12-29
- Builds on [0381](0381-the-web-app-has-fixed-responsiveness-and-load-budgets.md)
  and [0027](0027-rest-api-conventions-and-service-accounts.md)

## Context

The web app needs every installed type's description to draw most pages:
their fields, units, states, rules and viewers. `GET /api/v1/entity-types`
returns them all, a page of a hundred at a time. It grows with each plugin:
the first-party plugins of ADR 0381's seed, with their dependencies, define
57 types in 1,253,097 bytes of JSON.

The catalogue changes only when the deployment does. Each type's
description comes from the plugins' build (each plugin's manifest and the
deployment's settings for it, as `iki deploy build` writes them) and from
the release, never from the database. A new release, a plugin added,
upgraded, detached or removed, or a plugin's settings changed, is a new
build and a new rollout.

## Decision

**One source per route.** Pages take the installed types from the one
shared read of `/entity-types`, which the web app keeps while it runs. A
page's own response holds only what is that page's. The project's Entities
tab reads its views, saved searches and request services from
`/projects/{id}/entities-page`, and the types from the shared read. Its
route starts reading the types at once, beside the project's own reads,
without waiting for them.

**Read only when needed.** A part of a page that needs the types reads them
when it has something to draw with them. Home reads them only for work
assigned to the person or for a plugin section that found something.

**Revalidated, not sent again.** Each page of `/entity-types` has a strong
`ETag` and `Cache-Control: private, no-cache`:

- The ETag is a digest of the catalogue's whole description, the release's
  version and its build revision, the page asked for (its query), and the
  person or service account asking. Each process works out the catalogue's
  digest once, the first time it's asked. Every process of a release with
  the same plugins gives the same ETag.
- `private` keeps a copy out of shared caches. `no-cache` makes the browser
  check its copy with Iki before each use. Iki authenticates the request
  before it compares the ETag, so a signed-out browser gets 401, never a
  copy.
- A request with `If-None-Match` naming the current ETag gets 304 Not
  Modified, with no body. The server doesn't build the catalogue for it.
- Another reader's copy never matches, even in the same browser, though the
  descriptions are the same for everyone.

A test holds the catalogue to the build alone: working out its digest
reads nothing from the database. If a description ever depends on the
database, that test fails, and the ETag has to take that state in too.

**Budgets.** ADR 0381's checks add two on the same seed and flows, one in
`make check-ui-performance` and one in the nightly `make check-ui-timing`:

| Budget           | What is measured                                                                                                                                                                                                                                    |    Limit |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------: |
| Catalogue again  | On every pull request, in Chromium: the bytes on the wire of each response that lists type descriptions, for each page a flow opens in a browser that has opened Iki before.                                                                        |      0 B |
| Slow first visit | Nightly, in Chromium: the record list's time to usable on a first visit with nothing cached, over an emulated link of 20 Mbit/s down, 10 up and 40 ms latency. The median of three, each in a new browser context, after one that warms the server. | 2,000 ms |

The nightly first visit also checks that the catalogue comes once: its
responses that list types carry no more bytes than the catalogue itself.
The first visit gets ADR 0381's full page budget, scaled to the
runner's CPU speed, plus a fixed 1,000 ms for the link. The table gives
the total at the test VM's speed.

## Consequences

- A page opened again in a browser that holds the current catalogue spends
  one short request on it: a 304 with no body, in place of the seed's
  1,253,097 bytes.
- A first visit receives the whole catalogue, once. On the test VM, the
  record list's first visit over the slow link is usable in a median of
  1,947 ms.
- A reader's browser keeps a copy of the catalogue on disk between visits,
  as it does the app's scripts. It's the same for everyone who can sign in,
  and it says what kinds of records the deployment has, not what any record
  holds.
- An editable checkout has no build revision. A change to the code that
  describes types comes with a new process, which works out a new digest.
