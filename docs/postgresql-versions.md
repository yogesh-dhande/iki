# Supported PostgreSQL versions

Iki supports PostgreSQL **17 and 18**. Keep the minor release current within
the major you deploy. New Iki deployments provisioned by the AWS and Google
Cloud modules default to PostgreSQL 18.
[Amazon RDS release calendar](https://docs.aws.amazon.com/AmazonRDS/latest/PostgreSQLReleaseNotes/postgresql-release-calendar.html) ·
[Cloud SQL database versions](https://docs.cloud.google.com/sql/docs/postgres/db-versions)

When adopting new module defaults for an existing deployment, pin its
current major explicitly in the deployment configuration before applying.
Set `database.engine_version` for AWS or `database_engine_version` for Google
Cloud. Review the plan and schedule any major change as a database upgrade.

The server checks the version on the first connection and during readiness.
Liveness stays available while the database is unreachable. If readiness fails
its database check, the server log identifies an unsupported major and
names the supported ones. [Upgrade preflight](upgrade-preflight.md) reports
the source database major in `postgres_major` and gives a refusal with code
`unsupported_postgres_major` when it is outside the window.

## Move between majors

1. Run Iki upgrade preflight against the source database and rehearse the
   provider's upgrade on an isolated restore. Prepare a verified recovery
   point before scheduling the change.
2. Follow the provider's supported in-place database upgrade, including
   its extension and compatibility checks. If moving the database as part
   of the change, use [verified cutover](database-cutover.md) as a separate
   step with both endpoints on the same major. Upgrade before sealing on
   the source or after confirming the destination.
3. Verify readiness against the upgraded database, and record
   a fresh preflight for the next application deployment.

The [PostgreSQL version policy](adr/0358-support-two-postgresql-majors.md)
defines when Iki moves its two-major window. Release notes identify the
major added and the major retired.
