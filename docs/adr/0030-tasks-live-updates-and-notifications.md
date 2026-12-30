# 0030. Background tasks on Postgres, live updates over SSE, and notifications

- Status: Accepted (email choices amended by [0129](0129-types-declare-their-notifications.md))
- Date: 2026-11-10
- Refines: [0004](0004-backend-stack-django.md),
  [0027](0027-rest-api-conventions-and-service-accounts.md),
  [0029](0029-react-web-app.md)

## Context

Iki now needs to tell people things: that they've been added to a project,
that an app awaits approval. Later it will need to tell them that a run has
finished. Some of this happens away from requests: sending email, calling
webhooks, and later, scheduling runs. Pages should update without a reload.

Pharma and life-science customers run Iki themselves, often in validated
(GxP) environments, and every component they run is one more to qualify,
patch and back up. They expect email to be encrypted. They expect a
notification never to reveal what the person can no longer see. And they
expect the audit trail to show who changed their own email choices.

## Decision

**Tasks run on Django's Tasks framework, stored in Postgres.** Code declares
work with `iki_server.tasks.task()` (Django's `@task`, plus `max_attempts`
and `long`) and calls `.enqueue()`. Our backend writes a row to `iki_task`, and
`iki-server tasks` runs it. There's no Redis, RabbitMQ or Celery: Postgres
is already backed up, monitored and qualified.

- **Enqueueing is transactional.** The task's row is written in the
  change's transaction, so it exists exactly when the change does. That's
  the transactional-outbox guarantee without a separate outbox.
- **Runners wake at once.** Enqueueing sends `NOTIFY iki_tasks`. Runners
  `LISTEN`. Each idle thread remembers the notification generation before
  checking for work. A change during the check sends it straight back to
  the queue. Idle threads share a ten-second check per runner for scheduled
  tasks and work missed while disconnected. One thread checks whether
  anything is due, including work only a long-task slot can take. A positive
  result wakes every slot through the same generation counter. Notifications
  keep waking threads while that query runs.
- **Each runner checks for recovery work every 15 seconds.** It checks for
  expired task leases and reads the other sweeps' candidate flags together,
  including the minute checks when due. Each selected sweep takes its own
  write permissions and locks and checks its rows again. A failed candidate
  read leaves every sweep to check for itself. Backup health is checked each
  minute because a reading can expire as time passes. Two runners can check
  at different times and each pick up newly due work.
- **Claims never collide.** Runners claim rows with `FOR UPDATE SKIP LOCKED`,
  so any number of runners share the queue. The highest priority goes first,
  then what was due first.
- **Long tasks leave room for short ones.** Tasks that can run for more
  than about a minute and webhook deliveries (ADR 0435) are declared `long`.
  At most half of a runner's threads, rounded down but at least one, take
  long tasks. The others stay free for email and small file checks while
  exports, imports and webhook sends run. Any thread takes a short task.
  - The length is settled when the task is enqueued, from its declaration.
    Nothing that enqueues it has to say. When the length depends on the input,
    the declaration is a rule on a size the server knows. A file of 1 GiB or
    more is long to check or scan. So is an import whose creates file is
    16 MiB or more.
  - Runners apply it as they claim, so a long task that waits holds no thread
    and no lease. `iki_task.long_running` keeps it, and a partial index of the
    short tasks that are ready keeps that claim an index scan, however many
    long ones wait. Filtering by the tasks' names instead read every waiting
    long task: 16 ms with 100,000 of them, against 0.05 ms.
  - Priority and due time still order what each thread may take. A long task
    at the head of the queue starts as soon as one of the threads that take
    long tasks is free, however much short work keeps arriving.
  - By default a runner has four threads, so at most two long tasks run at
    once. The chart requests 512 MiB for the pod and limits it to 1 GiB.
    On the test VM two 100 MiB notebook imports and four short uploads
    peaked at 419 MiB with swap off. Issuing an owner invitation alongside
    the imports brought the peak to 673 MiB. The installer inherits the
    chart's settings so there is room for that second Django process.
  - A runner with one thread runs everything, in order. A long task there
    holds up what's behind it.
- **At least once.** Each attempt holds a 60-second lease, renewed every 15
  seconds and checked with a fencing token. Renewal has its own thread and
  continues during housekeeping. An attempt that finishes releases only
  its own token, even if this runner has already reclaimed the task.
  When a runner dies, the lease
  runs out and another runner retries the attempt. Its late result is
  ignored, because the token no longer matches. Tasks must allow for retries.
  Notification mail locks the notification and skips a send already recorded.
  If the mail server accepts a message and the transaction then rolls back,
  a retry can deliver another copy with the same Message-ID.
- **Retries back off.** Retries back off exponentially from 30 seconds,
  doubling to at most an hour, with jitter. A task can raise `Retry(after=…)`
  to choose its own delay, or `GiveUp` to fail at once (a 5xx from the mail
  server, say).
- **A database failure has a fixed description.** Logs, the task's span
  and its saved errors use it even when another exception wraps the failure.
  Retry decisions still use the original exception.
- **Only declared tasks run.** The runner imports a task by its path, and
  refuses anything at that path that isn't a declared task.
- **Runners stop gracefully.** SIGTERM or SIGINT wakes even an idle runner.
  It takes no new tasks and gives running ones their grace period. It has its
  own liveness and readiness probes, and runs as its own Deployment under
  its own service account.

**Live updates are Server-Sent Events on `/api/v1/events`.** One async
view, served by the same uvicorn processes as the rest of Iki.

- **One database connection per process.** Changes call
  `pg_notify('iki_events', …)` in their transaction, so an event is only
  sent once the change commits. Each web process holds a single `LISTEN`
  and fans events out to its open streams. A stream holds no database
  connection while it waits. After 30 seconds without events, the listener
  checks its connection with a query. If PostgreSQL takes more than five
  seconds to answer, the hub reconnects and tells streams to resync.
- **Events carry identifiers, never content.** They say _that_ something
  changed, and each one is checked against the caller's access before it's
  sent. The client then reads the change through the API, with the API's
  authorization.
- **Credentials are checked again every 20 seconds.** Each heartbeat checks
  that the session or token is still valid. When it isn't (signed out,
  deactivated, or a token revoked), the stream sends `signed_out` and ends.
  Streams end after 30 minutes anyway, so they spread across pods. Holding a
  stream open isn't activity, so it doesn't extend the session's idle
  timeout (21 CFR Part 11 §11.10(d)).
- **Streams share the web container's memory.** At startup each process
  takes an equal share of the cgroup v2 memory limit, reserves 450 MiB for
  the application and ordinary requests and allows 0.3 MiB per stream,
  rounding the count down. A process with only enough room for the reserve
  serves ordinary HTTP and refuses streams. Each process holds at most
  2,000 streams, including where the system reports no limit. At capacity,
  a new stream gets 503 with `Retry-After: 5`. A person can have 20 streams
  at once on each process. Hidden browser tabs close theirs after five
  minutes. The meter reports the number open in `iki.realtime.streams.open`
  and refusals by reason in `iki.realtime.streams.refused`.
- **A page can follow one thing.** `/api/v1/runs/{ref}/events` streams one
  run's changes (its status, attempts and progress, and how far its log has
  grown) to whoever can read it, checked at each event, so a run's page
  follows it as it runs. Each stream queues only the latest log size for
  each attempt. The page reads every byte from its own offset. Status
  and progress events keep their order, and each update still needs a
  fresh access check before delivery. These streams count toward the same
  limits. Later things worth following get a stream of their own the same way.

Production uses at least four web pods in AWS and Google Cloud, with at
least three available during a voluntary disruption. At 5,000 signed-in
users with one stream each, a balanced load uses 1,250 streams per pod or
about 1,667 per pod after one pod stops. The 20-second heartbeat asks for
about 250 session checks per second at that load. Each web process reads
the browser sessions waiting together in one database statement. An event
or heartbeat requests a fresh check, and each event still checks its current
record permissions. Established streams share a bounded executor sized to
half the database pool, leaving capacity for incoming requests.
`make check-scale-realtime` opens 5,000 authenticated HTTP streams against
four production-settings server processes and PostgreSQL. It sends 90 My
work invalidations and 10 resync updates per second, with one update per
client. It requires each update within one heartbeat interval,
recording the longest delivery and how many exceed five seconds. It checks
two heartbeats on every stream both before and after redistributing the
stopped process's clients. The mixed workload measured 841.6 MiB peak
resident memory per web process across both phases. The cloud production
overlays request 896 MiB and limit each web pod to 1 GiB. The test checks
the peak against that limit. Additional tabs and record-specific streams
count toward the same budget.

The same test runs a single web process with swap disabled at the chart's
768 MiB limit (1,060 streams) and the production 1 GiB limit (1,913).
At each limit it checks the next stream gets 503 while signed-in HTTP
requests and heartbeats succeed. It closes and reconnects a group of
streams, repeats the checks and records peak container memory.

Plan on two busy editors per web pod for a one-second page-ready p95.
The browser workload measures 33 API calls per cycle of three pages.
With 5.71 seconds loading and acting and six seconds reading each page,
that gives about 84 calls per minute per editor. Production requests
250m CPU per web pod. The autoscaler targets 70% (175m), between the
loads for two and three busy editors. See the
[capacity table](../deployment-costs.md#web-capacity) and
[measurement method](0442-web-sizing-uses-independent-browser-sessions.md).

The browser's app-wide and page streams use the same connection hook. It
handles reconnects, hidden tabs, navigation and sign-out. Each caller names
the events it needs and the reads they refresh. When the app-wide stream is
refused, it checks the session before retrying.

We chose SSE over WebSockets because it's plain HTTP. It passes the proxies
and inspection appliances our customers run, it reconnects by itself, and
it needs no second protocol to secure. Live updates only flow from server to
browser; changes still go through the API.

**Notifications are rows, emails are tasks.** `notify()` runs in the
change's transaction. It writes one notification per recipient, publishes
the live event, and enqueues an email for those who want one.

- **Nobody is told about their own action.** Service accounts and
  deactivated people aren't told either. A notification links only to a
  path on this site, enforced by a database constraint.
- **What a person can't see, they can't read.** The inbox hides
  notifications about projects the person can no longer see. The one telling
  them they were removed stays. A token limited to some projects sees only
  notifications about those.
- **People choose email by kind.** The audit log records each change of
  choice. Org Admins can leave details out of emails, so they only say
  there's something new in Iki. Some organizations don't want project names
  in mail.
- **Email is encrypted, or explicitly not.** `IKI_EMAIL_URL` takes only
  `smtp+tls://` (STARTTLS) or `smtp+ssl://`, and verifies the server's
  certificate. Plain `smtp://` is refused while HTTPS is on, unless the
  operator says the relay is internal (`IKI_EMAIL_ALLOW_PLAINTEXT`). The
  ambiguous `smtps://` is refused.
- **Emails don't start loops.** They carry `Auto-Submitted: auto-generated`
  (RFC 3834) and Outlook's `X-Auto-Response-Suppress`, so out-of-office
  replies stay quiet. They also carry `List-Unsubscribe`, pointing at the
  person's email choices.
- **Only the pods that send mail can reach the mail server.** The chart lets
  web pods (for the Org Admin's test email) and task runners reach it, on
  public addresses by default. Nothing else can.

Signed webhooks come next. They follow the same pattern: deliveries are
tasks.

## Consequences

- There's no extra service to run, back up or qualify, and nothing is lost
  between a change and its consequences. Postgres takes the load. If a queue
  outgrows it, the Tasks framework lets us swap the backend without touching
  callers.
- Each web process keeps one more database connection, for `LISTEN`. Behind
  a proxy, `/api/v1/events` needs response buffering off (Iki sends
  `X-Accel-Buffering: no`) and idle reads of at least a minute.
- `NOTIFY` payloads must stay under 8000 bytes. Ours are ids, and
  `publish()` refuses anything larger.
- Tasks run at least once. Every task we write must say why running it
  twice is safe.
- The development cluster runs Mailpit, and the end-to-end checks read the
  email the task runner sent.
