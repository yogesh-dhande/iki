# 0395. PostgreSQL's server log keeps record values out

- Status: Accepted
- Date: 2026-12-24
- Builds on [0025](0025-append-only-audit-log-and-database-roles.md),
  [0097](0097-reference-aws-infrastructure-in-opentofu.md) and
  [0107](0107-reference-gcp-infrastructure-in-opentofu.md)

## Context

Iki's audit trail is where record content and its changes live: attributed,
append-only, and corrected only by later events
([ADR 0025](0025-append-only-audit-log-and-database-roles.md)). PostgreSQL
keeps a server log beside it, which the cloud or the cluster retains, often
for a year in a locked bucket. Nothing in Iki can amend or retract a line
there, so for a regulated lab that log must hold no record content.

PostgreSQL can write submitted values into its log in several ways:

- An error's `DETAIL` quotes them: `Key (id)=(…) already exists` for a unique
  violation, `Failing row contains (…)` for a check or not-null violation.
- Its `CONTEXT` quotes a `COPY` line, the JSON it couldn't read, or a
  statement's bound parameters.
- `log_min_error_statement` adds the failing statement. Django sends values
  inlined in the statement text, so the statement holds them.
- `log_min_duration_statement`, `auto_explain` and `log_statement = mod` or
  `all` log statements that ran, with their values.

## Decision

No PostgreSQL that Iki sets up writes a record value to its server log. The
log carries what happened, such as checkpoints, connections and schema and
role changes where they're logged, and errors by their message, which names
the constraint, column or type. It never carries an error's `DETAIL` or
`CONTEXT`, a statement's text or parameters, or a statement logged for how
long it ran.

Five settings do this wherever PostgreSQL writes its own text log, as Cloud
SQL and RDS do:

| Parameter                           | Value   | What it keeps out                                       |
| ----------------------------------- | ------- | ------------------------------------------------------- |
| `log_error_verbosity`               | `terse` | `DETAIL`, `HINT`, `QUERY` and `CONTEXT` of every error  |
| `log_min_error_statement`           | `panic` | the text of the statement that failed                   |
| `log_min_duration_statement`        | `-1`    | statements logged for their duration                    |
| `log_parameter_max_length`          | `0`     | bound parameters of statements logged for other reasons |
| `log_parameter_max_length_on_error` | `0`     | bound parameters of failing statements                  |

CloudNativePG, which runs the installer's and the dev cluster's PostgreSQL,
always has PostgreSQL write its CSV log, and the CSV and JSON logs keep an
error's `DETAIL`, `HINT` and `CONTEXT` whatever `log_error_verbosity` says:
it governs only their source location. So those setups also set
`log_min_messages = log`. They log from `LOG` up: connections, checkpoints,
lock waits, `FATAL` and `PANIC`, and no `ERROR` or `WARNING` at all. The
guarantee is the same everywhere; only the mapping follows the log format.

All six are PostgreSQL settings that take effect on reload, with no restart
([PostgreSQL 18: when to log](https://www.postgresql.org/docs/18/runtime-config-logging.html#RUNTIME-CONFIG-LOGGING-WHEN),
[what to log](https://www.postgresql.org/docs/18/runtime-config-logging.html#RUNTIME-CONFIG-LOGGING-WHAT)).
None changes what the client receives. Iki's own error handling, such as an
import pointing at the failing line from a `COPY` error's `CONTEXT`, reads
every field from the connection as before, and Iki reads nothing from the
server log. When Iki logs a database error, its own log keeps the error's
SQLSTATE, a code that names the kind of error and never a value.

| Setup                                                         | Where                                                  | Log  | `log_min_messages`  | `log_statement`               |
| ------------------------------------------------------------- | ------------------------------------------------------ | ---- | ------------------- | ----------------------------- |
| Cloud SQL database (and an adopted restore of it)             | `deploy/gcp/modules/database`, database flags          | text | `warning` (default) | `ddl`, and pgaudit `ddl,role` |
| Cloud SQL recovery standby                                    | `deploy/gcp/recovery-standby`, database flags          | text | `warning` (default) | `ddl`, and pgaudit `ddl,role` |
| RDS database (its DR replica and restores use the same group) | `deploy/aws/modules/database`, DB parameter group      | text | `warning` (default) | `ddl`, and pgaudit `ddl,role` |
| RDS recovery standby                                          | `deploy/aws/recovery-standby`, DB parameter group      | text | `warning` (default) | `none` (default)              |
| Installer's bundled PostgreSQL and its restore test copy      | `deploy/installer/install.py`, CloudNativePG `Cluster` | CSV  | `log`               | `none` (default)              |
| Dev cluster PostgreSQL 17 and 18                              | `deploy/dev/manifests/postgres.yaml`                   | CSV  | `log`               | `none` (default)              |
| Dev standby and cutover drills' databases                     | `deploy/dev`                                           | text | `warning` (default) | `ddl` in the standby drill    |

Cloud SQL supports each setting as a database flag
([Cloud SQL for PostgreSQL: supported flags](https://docs.cloud.google.com/sql/docs/postgres/flags)),
and RDS as a dynamic parameter in a custom DB parameter group
([RDS for PostgreSQL parameters](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Appendix.PostgreSQL.CommonDBATasks.Parameters.html#Appendix.PostgreSQL.CommonDBATasks.Parameters.parameters-list)),
whose log is the text (`stderr`) format unless `log_destination` adds CSV or
JSON ([RDS for PostgreSQL logging parameters](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_LogAccess.Concepts.PostgreSQL.overview.parameter-groups.html)).
CloudNativePG lets a `Cluster` set all six; it reserves only where and how
the log is written. No setup loads `auto_explain` or turns on `log_duration`.

`log_statement = ddl` and pgaudit's `ddl,role` classes stay on the clouds:
DDL statements carry the schema, type names and record identifiers, not
field values.

The external database guide in [the installer docs](../installer.md#use-services-you-already-run)
asks the database's administrator for the same settings, since Iki doesn't
configure a database it doesn't run.

## Consequences

- Positive: the server log can be retained, locked and shared with
  infrastructure staff without holding record content. Record content stays
  in the audit trail, where corrections are possible.
- Positive: one guarantee on every cloud and cluster, checked by OpenTofu
  tests for each module and standby, an installer test, and a dev-cluster
  check on PostgreSQL 17 and 18. The check provokes unique, check, `COPY` and
  JSON errors with a marker value, inlined and bound, both through Iki's own
  connection to the CloudNativePG database and against a PostgreSQL with the
  clouds' settings and text log, and finds the marker in neither log.
- Trade-off: to see a failing statement or a violated key, a person
  reproduces the error with a client, which receives every field. On the
  clouds the error's message stays in the log, with its time, user and
  database, to find it by; on the bundled PostgreSQL, Iki's log has its
  SQLSTATE.
- Trade-off: the bundled PostgreSQL's log has no `ERROR` or `WARNING` lines,
  such as a disk that's full or a deadlock. Iki's log keeps their codes, and
  `FATAL` and `PANIC` stay in PostgreSQL's.
- Trade-off: on the clouds, the message of an input-syntax error quotes the
  text PostgreSQL couldn't read as its type. Iki converts each value to its
  column's type before sending it, so those errors are not part of its normal
  operation, and keeping them in the log keeps such defects visible.
- Trade-off: benchmark checks that expect `log_min_error_statement` at
  `error` or below, such as Checkov's `CKV_GCP_109`, are skipped on the
  Cloud SQL instances with this ADR as the reason.

## Alternatives considered

- No errors in the cloud databases' logs either (`log_min_messages = log`
  everywhere): their text log can drop the fields that quote values, so
  dropping the messages too would lose the record that something failed for
  nothing.
- Relying on log retention and access control alone: a value in a log that
  is kept a year under a retention lock can't be removed when a record is
  corrected or purged.
