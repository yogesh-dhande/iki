# 0395. PostgreSQL's server log keeps record values out

- Status: Accepted (amended 2026-12-25: query monitoring keeps no record values)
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
- `log_min_error_statement` adds the failing statement, with any value
  written into its text.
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

## Amendment, 2026-12-25: query monitoring keeps no record values

Each cloud also keeps query text outside the server log. Cloud SQL Query
Insights and RDS Performance Insights (now the Standard mode of CloudWatch
Database Insights) sample the text PostgreSQL holds for each running
statement, the text `pg_stat_activity` shows. Iki keeps both on, for what
they give operators: load by wait event, and the timings and plans of each
query. Neither holds a record value, because no statement's text does:

- Every value Iki's server sends goes as a bind parameter. Its Django
  connection binds on the server (`server_side_binding`), as its own psycopg
  connections do, so the text carries `$1`, `$2`. Django keeps psycopg's
  prepared statements off, so each statement is still planned for its own
  values.
- A list for `__in` goes as one array parameter (`= ANY($1::uuid[])`), so a
  statement takes a list of any length: PostgreSQL allows 65,535 parameters
  in one. Iki already binds its own lists this way
  ([ADR 0103](0103-the-grid-answers-a-page-in-the-same-time-at-any-size.md)).
- `COPY` sends its rows as data, apart from its statement.
- Statement text written with literals carries schema and identifiers, never
  a field's value: triggers, constraints, functions and comments defined from
  types; plugin migrations' constants, such as state names, units and
  conversion factors; record and project IDs, and type names, in the graph
  walk and bulk imports.

|                | Cloud SQL Query Insights                                                          | RDS Performance Insights                                                                                               |
| -------------- | --------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| Text it keeps  | Normalized: `$1`, `$2` replace constants; plans keep no constants                 | Each running statement's text, up to `track_activity_query_size` (4,096 bytes), and its digest, with `?` for constants |
| Kept for       | 7 days (Enterprise edition), 30 (Enterprise Plus)                                 | 7 days                                                                                                                 |
| Read by        | `roles/databaseinsights.viewer` with `roles/cloudsql.viewer`                      | Performance Insights' read actions, with `kms:Decrypt` on the database's key                                           |
| Iki's settings | `query_string_length = 1024`, application tags (Iki sends none), client addresses | `performance_insights_retention_period = 7`, the database's own key                                                    |

Sources: [Cloud SQL: use Query Insights](https://docs.cloud.google.com/sql/docs/postgres/using-query-insights),
[Performance Insights dimensions](https://docs.aws.amazon.com/performance-insights/latest/APIReference/API_DimensionGroup.html),
[SQL statistics](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/sql-statistics.html),
[RDS for PostgreSQL SQL statistics](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_PerfInsights.UsingDashboard.AnalyzeDBLoad.AdditionalMetrics.PostgreSQL.html),
[retention](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_PerfInsights.Overview.cost.html) and
[access](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_PerfInsights.access-control.html).

One design on both clouds: the statement text carries no values, and each
cloud's tool keeps what it samples from it. Neither tool's text needs its own
setting, and normalization is not relied on: `pg_stat_statements`, for one,
may keep a constant when it drops entries
([PostgreSQL 18: pg_stat_statements](https://www.postgresql.org/docs/18/pgstatstatements.html)).
A server test reads `current_query()` back, the same text, and finds the
placeholder in place of a marker value, through the ORM, a cursor and a
connection of Iki's own, and a list of 70,000 values in one parameter.
OpenTofu tests pin each tool's settings on each cloud's database and its
recovery standby, which keeps the same settings for when it serves. Database Insights' Advanced mode, which needs 15 months'
retention and lists slow statements from the server log, stays off.
