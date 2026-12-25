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

Every PostgreSQL that Iki sets up logs each error by its message alone,
with no `DETAIL`, `CONTEXT`, statement text or parameters, and logs no
statement for how long it ran. PostgreSQL's server log carries what
happened, such as checkpoints, connections and schema and role changes where
they're logged, and each error's message, which names the constraint,
column or type. It doesn't carry record values.

| Parameter                           | Value   | What it keeps out                                       |
| ----------------------------------- | ------- | ------------------------------------------------------- |
| `log_error_verbosity`               | `terse` | `DETAIL`, `HINT`, `QUERY` and `CONTEXT` of every error  |
| `log_min_error_statement`           | `panic` | the text of the statement that failed                   |
| `log_min_duration_statement`        | `-1`    | statements logged for their duration                    |
| `log_parameter_max_length`          | `0`     | bound parameters of statements logged for other reasons |
| `log_parameter_max_length_on_error` | `0`     | bound parameters of failing statements                  |

All five are PostgreSQL settings that take effect on reload, with no restart
([PostgreSQL 18: what to log](https://www.postgresql.org/docs/18/runtime-config-logging.html#RUNTIME-CONFIG-LOGGING-WHAT),
[when to log](https://www.postgresql.org/docs/18/runtime-config-logging.html#RUNTIME-CONFIG-LOGGING-WHEN)).
`log_error_verbosity` governs only what is written to the server log: the
client still receives every field, so Iki's own error handling, such as an
import pointing at the failing line from a `COPY` error's `CONTEXT`, reads
them from the connection as before. Iki reads nothing from the server log.

The settings are the same on every setup:

| Setup                                                                | Where                                                  | `log_statement`                       | Also kept                             |
| -------------------------------------------------------------------- | ------------------------------------------------------ | ------------------------------------- | ------------------------------------- |
| Cloud SQL database (and an adopted restore of it)                    | `deploy/gcp/modules/database`, database flags          | `ddl`                                 | pgaudit `ddl,role` without parameters |
| Cloud SQL recovery standby                                           | `deploy/gcp/recovery-standby`, database flags          | `ddl`                                 | pgaudit `ddl,role`, literals masked   |
| RDS database (its DR replica and restores use the same group)        | `deploy/aws/modules/database`, DB parameter group      | `ddl`                                 | pgaudit `ddl,role` without parameters |
| RDS recovery standby                                                 | `deploy/aws/recovery-standby`, DB parameter group      | `none` (default)                      |                                       |
| Installer's bundled PostgreSQL and its restore test copy             | `deploy/installer/install.py`, CloudNativePG `Cluster` | `none` (default)                      |                                       |
| Dev cluster PostgreSQL 17 and 18, and its standby and cutover drills | `deploy/dev`                                           | `none`, or `ddl` in the standby drill |                                       |

Cloud SQL supports each of the five as a database flag
([Cloud SQL for PostgreSQL: supported flags](https://docs.cloud.google.com/sql/docs/postgres/flags)),
and RDS as a dynamic parameter in a custom DB parameter group
([RDS for PostgreSQL parameters](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Appendix.PostgreSQL.CommonDBATasks.Parameters.html#Appendix.PostgreSQL.CommonDBATasks.Parameters.parameters-list)).
CloudNativePG lets a `Cluster` set all five; it reserves only where and how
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
- Positive: one set of five settings, the same on every cloud and cluster,
  checked by OpenTofu tests for each module, an installer test, and a
  dev-cluster check that provokes unique, check, `COPY` and JSON errors with a
  marker value and finds each error in the log by its code, with the marker
  nowhere, on PostgreSQL 17 and 18.
- Trade-off: to see a failing statement or a violated key, a person
  reproduces the error with a client, which receives every field. The
  error's message stays in the log, with its time, user and database, to
  find it by.
- Trade-off: the message of an input-syntax error quotes the text PostgreSQL
  couldn't read as its type, and no logging setting removes it short of
  dropping errors. Iki converts each value to its column's type before
  sending it, so those errors are not part of its normal operation, and
  keeping them in the log keeps such defects visible.

- Trade-off: benchmark checks that expect `log_min_error_statement` at
  `error` or below, such as Checkov's `CKV_GCP_109`, are skipped on the
  Cloud SQL instances with this ADR as the reason.

## Alternatives considered

- Logging no errors (`log_min_messages = fatal`): removes the remaining
  messages too, and with them the record that something failed.
- Relying on log retention and access control alone: a value in a log that
  is kept a year under a retention lock can't be removed when a record is
  corrected or purged.
