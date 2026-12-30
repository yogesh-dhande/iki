# 0441. Every worker renews and watches its jobs in one request each, and speaks one protocol version

- Status: Accepted
- Date: 2026-12-30
- Amends: [0043](0043-workers-lease-jobs.md),
  [0060](0060-workers-update-themselves-to-signed-releases.md),
  [0167](0167-a-clusters-worker-watches-its-jobs-in-one-request.md),
  [0440](0440-a-clusters-worker-renews-its-jobs-leases-in-one-heartbeat.md)

## Context

A worker keeps each job it holds by renewing its lease, and hears that a
run was cancelled from a long-poll that answers at once (ADR 0043). A Slurm
cluster's worker holds up to 1,000 jobs, so it renews them all with one
heartbeat (`POST /worker/v1/heartbeat`, ADR 0440) and watches them all with
one long-poll (`POST /worker/v1/watch`, ADR 0167). Every other worker holds
one job at a time, and renewed and watched it through routes of the job's
own (`POST /worker/v1/jobs/{id}/heartbeat` and `…/watch`). The server ran the
same code for both; the worker had two ways of doing the same thing, and
each was tested on its own.

The worker protocol becomes a contract at M1, and workers and servers
aren't upgraded together. Self-hosted workers update themselves when idle
(ADR 0060), Slurm clusters' workers when they hold no jobs, and IT may
install a release ahead of the server. ADR 0060 accepts a worker newer than
its server; ADR 0167 had a worker without the watch of several jobs leave
cancels to heartbeats. Neither said what happens when a worker needs a
route its server doesn't have. A worker that renewed its leases through a
route missing from its server would have each heartbeat refused, warn, and
carry on running its command until the lease lapsed and the job went to
another worker: work lost, with nothing to say why until it was.

The protocol already has a version: its routes are under `/worker/v1/`,
and `iki-protocol` carries the version its paths are under.

## Decision

**One path for every worker.** A worker renews every job it holds with one
`POST /worker/v2/heartbeat` every 20 seconds, and holds one
`POST /worker/v2/watch` for all of them, however many it holds: one for a
backend pod, up to 1,000 for a Slurm cluster's worker. The per-job routes
are gone. Each job still gets its own answer, as before:

- renewed, with when its lease ends, whether its run was cancelled, and how
  much of its log the server has;
- `stale`: the worker doesn't hold it, or no longer runs runs in its
  project (409 `stale_lease` on its other reports);
- `refused`, with why: it can't go to the state given. Its lease isn't
  renewed. Only a heartbeat moves a job's state, so the `wrong_state` code
  that a job's own heartbeat answered with is retired.

The other reports on a job (`logs`, `progress`, `slurm`, `fail`,
`complete`, uploads) keep their routes and codes. A setup build's machine
holds nothing else, and its lease stays `POST /setups/{id}/heartbeat`.

A job's attempt ending, as its worker reports how it ended, wakes that
worker's watch, which answers that the job is no longer held. So a worker
that runs one job after another watches each from its start, as when every
job had a watch of its own.

The request count is unchanged for a worker holding one job: in each
20-second round, one heartbeat and one watch held open (at most 25 seconds,
or until something happens), as each job's own did. A cluster's worker
makes the same two for its 1,000 jobs.

**The protocol's version is its prefix, and a worker speaks exactly one.**
Removing routes is a change a worker of the version before can't work
with, so this is version 2: every route is under `/worker/v2/`. The server
says it in `PROTOCOL` (`iki_server.api.worker`), its OpenAPI document's
version, and each path's prefix; `make protocol` generates
`iki_protocol::PROTOCOL_VERSION` and the worker's paths from that document,
so the two can't drift apart. Within a version the server only adds: a
field a worker can do without, or a route a worker of that version doesn't
need. Anything a worker can't do without, and anything taken away, is a new
version. Fields every server of a version gives are required in it: a
heartbeat's `log_offset` is, in version 2.

**A worker that meets another version stops before it leases anything.**
The server answers everything under another version's prefix with what
it speaks:

- An older worker gets 409 `worker_outdated`, as ADR 0060 refuses a worker
  too old for the server, with the version the server speaks
  (`protocol`), and the release to update to when it can update itself:
  "This server speaks version 2 of the worker protocol, and this
  iki-worker speaks version 1. Update iki-worker to the server's release,
  0.6.0."
- A newer worker gets 409 `server_outdated`: "This server speaks version 2
  of the worker protocol, and this iki-worker speaks version 3: it's newer
  than the server. Upgrade the server, or run the iki-worker release the
  server comes with."

The first thing a worker does is register or sign in, so that is where it
hears it. It exits with the server's words, before it has leased a job, and
its service manager or pod shows it stopping: "Couldn't sign in to
https://iki.example.com: This server speaks version 2 …". A server from
before it said so answers 404 at the new prefix; a worker
reads a 404 at registration or sign-in the same way, and says: "it has no
version 2 of the worker protocol, which iki-worker 0.6.0 speaks. It's an
Iki server older than this worker, or not an Iki server: upgrade the
server, or run the iki-worker release it comes with."
`iki-worker --version` says which version it speaks, as
`iki-worker 0.6.0 (protocol v2)`.

A worker already running when its server is upgraded to a new version
hears the same at its next request. Its jobs' leases can't be renewed, so
it stops their commands (a cluster's worker `scancel`s their Slurm jobs),
and they're retried elsewhere once the leases lapse, as when a worker
stops. Its next lease is refused the same way: it stops, saying why, or a
self-hosted worker that can update itself updates to the release it's
told. A deployment's own workers come with it, so only self-hosted and
cluster workers ever meet this. ADR 0060's window
(the server's release and the minor release before it, and anything newer)
still decides which releases get jobs, among those that speak the server's
version.

This follows how HTTP APIs that clients can't upgrade in step version
themselves (GitHub's REST API, Kubernetes' API groups): the version is in
the path, a client asks for the one it speaks, and an unknown version is
an error the client can read, not a missing route it guesses at.

## Consequences

- One heartbeat and one watch, tested once, for every worker. `Held`
  takes the worker's `Renewals`; there is no per-job heartbeat thread or
  watch thread.
- A worker never loses a lease to a route its server doesn't have: a
  worker and a server of different protocol versions stop at sign-in, and
  say why. A watch the server refuses for a while, as while it drains, is
  asked again after a second, then two, and so on up to 30; heartbeats
  carry a cancel meanwhile.
- A protocol version change needs the worker release that speaks it.
  Self-hosted workers that can update themselves are told the release when
  they're refused; the rest are reinstalled by whoever installed them.
- `test_worker_updates.py` checks what an older and a newer worker are
  told; the worker's `protocol_version` tests check that it stops at
  registration against a server that answers 404 or `server_outdated`; its
  job tests check that a job held alone is renewed and watched by the same
  heartbeat and watch as a cluster's many, and that a job whose heartbeat
  hears another protocol version stops.

## Alternatives considered

- **Keeping both routes.** Two ways to renew a lease, one used by one kind
  of worker, each needing its own tests and its own rules for a refusal.
- **The server listing its routes, or a capability list, at registration.**
  A second versioning scheme beside the prefix, and a worker would still
  have to decide what to do without a route it needs. A version in the
  prefix makes that decision once, for every route.
- **Serving version 1 beside version 2.** Pre-M1 there are no version 1
  workers outside development. A later version decides, when it comes,
  whether its server also serves the version before for the minor release
  ADR 0060 accepts.
