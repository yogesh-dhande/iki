# 0393. One command changes the settings of external services

- Status: Accepted
- Date: 2026-12-21
- Refines: [ADR 0360](0360-a-signed-installer-runs-iki-on-one-machine.md)

## Context

A lab's server can use the institution's PostgreSQL, its S3 store and a
certificate it issued. Passwords are rotated, certificates end, and servers
move. The installer read those settings once, and refused a rerun with
others. The way to change one was to edit Secrets by hand, which the next
upgrade would undo or refuse, and which nothing checked or recorded.

The old settings may already be dead when the change is made. A DBA rotates
a password, and Iki's administrator hears about it from the outage.

## Decision

`install.py change-settings` changes any of them: the external database's
address, three logins, CA and networks, the external store's endpoint,
region, key, CA and networks, the mail server, Iki's own HTTPS
certificate and its CA, and how ClamAV scans Iki's files. It
takes the install's own options, any number together, and runs from the
installed release's package. `--check` stops after the checks. Role names
and the bucket stay as installed.

There is one path for every setting. The installer changes a copy of the
installation record, puts changed credentials in new Secrets beside the ones
in use, checks the copy, and gives Helm the chart values that the copy
produces. Upgrades, backups and restore tests read the same record, so they
follow without steps of their own. A new service adds options, what they
change in the record, and its checks.

### New Secrets, then one Helm upgrade

A changed Secret gets a name of its own, `iki-db-runtime-<change>`. The
record maps the name an install gives to the current one. Nothing overwrites
a Secret that Iki uses, so going back never needs a password: Helm returns
to the previous revision, whose Secrets still exist. The old Secrets are
deleted last, after the new settings are recorded and a recovery point has
been attempted with them.

The switch is one `helm upgrade` of the same chart without its hooks, since
there is nothing to migrate. It changes the web pods, the task runner and
the network policies together. The bundled store's Ingress is the
installer's own, so the installer gives it a new HTTPS certificate just
before.

New pods start before the old ones stop, as in the chart, so both run for a
moment. That fits the smallest server the installer accepts: with 4
processors and 9 GiB of memory, the installer's drill had at least 4.3 GiB
left during every change. The command needs no other rollout there.

Whether Iki stops depends on the old settings. When both work, as with a new
address, CA or certificate, it kept answering in the drill. When a password
is already dead, Iki answered 10 to 13 seconds after the switch began, about
half a minute after the command was started.

### The checks

Before Iki changes, a pod built like Iki's web pod runs with the new
settings, under the network policies they produce. The installer's database
check confirms the connection, the certificate, all three logins, a
supported PostgreSQL version, and a server that accepts writes. Then
`iki-server check_settings` confirms the schema's release, the extension,
what each role may do, and that the store keeps versions, can be written and
holds the latest files at the versions Iki recorded. It answers with codes,
never a server's own message.

A pooler has to keep one server session for each connection. Iki listens for
notifications and holds session locks, and a pooler in transaction mode
breaks both without an error. The check takes a session lock and looks for
it after another connection has held a transaction open. PgBouncer in
session mode passes. Transaction and statement modes are refused, in the
install and upgrades as well.

The certificate for Iki's own addresses is checked on the machine first: its
key, chain, names and dates. One that ends within 30 days is accepted with a
warning.

### The same database

A change of address must reach the database Iki uses now. Pointing Iki at a
copy would lose what people write, without an error. The deployment ID in
the database can't tell, because a copy has it too.

A second pod has Iki's present connections and network policies. If one of
the present logins works, or a new login works at the present address, it
takes an advisory lock in an open transaction, which also holds through a
pooler. The new connection has to see that lock. No copy or replica can show
it.

If none works, the old database can't be asked. The installer then uses two
other facts, and refuses when they don't settle it:

| Latest recovery point | New database                                             | Result   |
| --------------------- | -------------------------------------------------------- | -------- |
| Known                 | Has the point's marker                                   | Accepted |
| Known                 | Lacks it                                                 | Refused  |
| None                  | Same address, database, system identifier, deployment ID | Accepted |
| None                  | Anything else                                            | Refused  |

- The marker is a row that each recovery point writes. An older copy lacks
  it. A database moved by dump and restore has it, although its PostgreSQL
  system identifier is new, so a known marker decides alone.
- Without a recovery point, the system identifier decides, for an unchanged
  address only. A server started from a copy of the storage has the same
  identifier, so it proves nothing about another address. The install
  records the identifier, and hosted PostgreSQL that hides it is refused in
  this case.
- The deployment ID never decides alone.
- The old database also counts as gone when its server says that the
  database doesn't exist or takes no connections, or that the server is now
  a read-only replica. So does a pooler that can't sign in to its own
  server, as after a password rotation. On any other error the command
  refuses, and says to try again later.

What remains possible is a copy made after the latest recovery point, while
the old database runs but refuses every login Iki has. A lab with hourly
points has at most an hour of such copies. An operator who has made one
knows, and the runbook says to shut the old server down first.

A planned move follows from the same rules. While the old server answers,
the new one is refused with the steps to take: stop Iki, finish the move,
shut the old server down, and run the command.

### Failure and interruption

The change's phase is written to the installation record before each step.
Whatever fails before the new settings are recorded puts the old ones back.
When Iki already didn't answer before the change, going back doesn't wait
for it to answer.

An interrupted change is settled by the next run. Before the new settings
are recorded, it's undone; after, it's finished. A run that brings settings
of its own doesn't wait for the old ones to work first, so a rerun recovers
even when neither the settings Iki had nor the ones it was getting work any
more. An upgrade refuses to start on an unfinished change.

### Secrets and records

Passwords and keys come from files that only root reads. They go to
Kubernetes on standard input, never on a command line, and no message quotes
what Kubernetes says about a Secret. The installation record, a receipt for
each change, and the audit events `deployment.settings_changed` and
`deployment.settings_change_rolled_back` say who changed which setting and
when, host names and networks before and after, certificates and CAs by
fingerprint, how the database was recognized, and how long Iki didn't
answer. A login or key is recorded only as there or not: `"set"` or null on
each side, never a hash or length of it. So a new login reads null → `"set"`,
a replaced one `"set"` → `"set"`, and a removed one `"set"` → null, and the
installer says set, replaced or removed. Any setting that is absent is null.

### Email

Iki sends its email notifications through one mail server
([ADR 0030](0030-tasks-live-updates-and-notifications.md)). The install sets
it, and `change-settings` changes or removes it, on the same path as the
other services. Its options are `--email-url-file`, `--email-from`,
`--email-ca-file`, `--email-network`, `--email-allow-plaintext` and, for the
change, `--no-email`.

- **The URL from a root-only file.** It is `smtp+tls://` (STARTTLS),
  `smtp+ssl://` (TLS from the start) or `smtp://`, with a login or without
  one. A relay that trusts Iki's address needs no login. The record, the
  receipt and the audit event keep the URL without its login, and say only
  whether there is one: set, replaced or removed.
- **A test message before anything changes.** `check_settings --email-to`
  runs in the check pod, under the email network policy the new settings
  produce. It sends one message through Iki's own mail settings and TLS
  context, to the address given with `--email-test-to`. The message names
  the deployment's address and the person running the installer, and says
  the installer sent it to check the email settings. It says nothing about
  the server or the login. A refused login, sender, recipient or message, a
  failed certificate check, no TLS, and no answer each have their own words.
  The report carries the server's reply code, never its text.
- **The sender is one address.** `--email-from` is a bare address or a name
  with one, checked before the installer connects. A relay that refuses it
  stops the change.
- **One way to trust a CA.** `--email-ca-file` works like the store's CA:
  the installer keeps it in a Secret of its own, Iki trusts only it for the
  mail server, and the receipt and audit event name it by SHA-256
  fingerprint. The installer handles both with the same code.
- **Unencrypted only inside a given network.** `--email-allow-plaintext`
  takes an `smtp://` URL, and only with `--email-network`. A URL with a login
  is refused then, so that a password never crosses the network in clear
  text. This is for an internal relay on port 25 that takes mail from
  allowed addresses. The receipt says that mail goes unencrypted inside that
  network.
- **Email off.** `--no-email` removes the settings, and the Secrets last as
  for the other services. The receipt and the audit event record the mail
  server changing to none. Notifications stay in Iki.

An email-only change touches neither the database nor the store, so it
needs no recognition of the database and asks it nothing.

### File scanning

The install's `--scan-max-bytes` and `--scan-oversize-policy` are a lab's
choice, and a lab's files outgrow it: a sequencing core starts producing BAM
files over the ceiling. The command takes both options, on the same path. The
copy of the record gets the new ceiling and policy, and the Helm upgrade
gives them to the scanner and to Iki's pods together. The scanner restarts
with its new limits, since its configuration is part of the pod template's
checksum. A change that leaves Iki unready goes back to the old values like
any other.

The scanner runs inside the cluster, so there is nothing outside it to check
first, and no Secret to make. The receipt and the audit event record the
ceiling in bytes and the policy, before and after, as `scanning.max_bytes`
and `scanning.oversize_policy`.

## Alternatives

- **Rerunning the install with other options.** It would have to tell a
  change from a mistake in every step, and it has no rollback.
- **Updating Secrets in place.** Running pods keep the old values until they
  restart, and going back would need a copy of the old password somewhere.
- **A maintenance pause around every change.** It makes each change an
  outage, and protects nothing that the lock and the checks don't.
- **An option to accept a database that can't be recognized.** Not added.
  The refusal names what would settle it: a login that works at the old
  address.

## Consequences

Moving the data to another database or bucket stays with the services' own
tools. The command only changes where Iki looks.

Sign-in through an identity provider and the backup target have commands of
their own already: `iki-server setup_link --recover` and
`install.py backup configure`.
