# 0336. A write declares the reads it refreshes

- Status: Accepted
- Date: 2026-11-30

## Context

The web app (ADR 0029) keeps what it reads in TanStack Query's cache. Each change
listed the cached reads to refresh where it was made: about a hundred lists, one per
call site. The same write named different reads in different places, writes made
outside a mutation refreshed by hand or not at all, and a read added later (a
project's dashboard choices, a derived record's hold banner) wasn't refreshed by the
writes made elsewhere that change it. People saw stale counts and lists until they
reloaded.

## Decision

Every write the app makes is declared once, in `web/app/src/refreshes.ts`, with the
cached reads it can make stale. The map is keyed by the API's own operations
(`"POST /api/v1/entities/{ref}/hold/lift"`), typed from the OpenAPI document, and each
entry works out its keys from the write's path parameters. A write that changes
nothing the app has cached says so (`NOTHING`).

The app's API client refreshes those reads when a write succeeds, whoever made it: a
page, a dialog or a helper. A mutation (`useApiMutation`) waits for them before its
`onSuccess`, so a "Saved" message shows beside what was saved. A write that fails
refreshes nothing. The client loads the map with the first write rather than with the
app. The map gets its query keys from domain modules, so the first write can
load those keys without loading pages.

What the app watches end (a run, a batch, an import applied, a spreadsheet's rows
written, files checked) is declared beside it, in `REFRESHED_WHEN`
(`web/app/src/refreshed-when.ts`), and pages refresh it with `useRefreshWhenDone` or
`refreshFor`.

A test reads every write in the app's source and fails for one the map doesn't name,
or for an entry no code makes. Tests check the pairs that matter across pages: an app
saved and the dashboard's choices, a hold lifted and every record's banner, an import
or a run ending and the project's counts and lists.

## Composed record reads

The record route reads `GET /entities/{ref}/page` for the record, its type,
permissions, watch state, tab labels and counts, folder paths and filing projects, and a
reviewed record's pinned flow, so its states and header badges are drawn with their
labels rather than moving the page as they arrive.
Folder renames, moves, deletions and placement changes refresh the record header.
Opening the folder picker loads its available destinations. Overview loads its details
from `GET /entities/{ref}/overview`. The other tabs request their contents
when opened, with the shell still in place, as on a
[GitHub pull request](https://docs.github.com/en/pull-requests/get-started/about-pull-requests).
The record stays under the same query key as the reader switches tabs, using
the ref and any explicit project slug in the address.

Both reads are under `ENTITIES`. Their inputs include record and registry
changes, linked records, apps, project membership and signature state. A
watch change refreshes the narrower record-page prefix along with the watch
resource. Run and import completion use the existing `ENTITIES` refresh
rules. The overview uses the existing source-list cursors for additional
pages.

The project header combines the project, role, tab counts and request
directions. Overview reads its cards together, while opening Plugin panels
or the notification dialog loads its contents. Entities loads the grid's
types, saved searches and other views together. The filtered rows keep their
own cursor. These reads use the entities prefix, with targeted refreshes for
settings such as intake, the dashboard, saved searches and automation.

A run's page uses the runs prefix for its run, action, project and first
pages of attempts and artifacts. It subscribes before taking the first
snapshot so opening a live run needs no startup reread. After a slow or
failed stream handshake the page can read on its own and catch up on a
connection or reconnection. Attempt logs are read only while open and when
the attempt has printed something.

## Consequences

- Positive: a page that shows something no longer depends on every writer
  remembering it. Adding a read means checking one map, and the test names a write
  whose refreshes nobody declared.
- Positive: a write's refreshes are the same wherever it's made.
- Negative / trade-offs: an entry covers every place the write is made, so some call
  sites refresh slightly more than they did. Keys stay prefixes, so a read must be
  kept under the prefix its writers refresh (as a project's dashboard is under the
  entities' key).

## Alternatives considered

- Keep the lists at the call sites, with a lint rule that each mutation has one: it
  can't catch a list that misses a read kept elsewhere, and it doesn't cover writes
  made outside a mutation.
- Refresh everything after every write: correct, but every open page would read all
  of its data again on each scan and keystroke-saved edit.
