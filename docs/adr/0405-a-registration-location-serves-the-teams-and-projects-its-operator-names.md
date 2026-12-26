# 0405. A registration location serves the teams and projects its operator names

- Status: Accepted
- Date: 2026-12-25
- Amends: [0036](0036-files-content-addressed-uploads.md) (each approved
  location serves the teams and projects it names, and Iki's own files
  bucket is never one)
- Builds on [0112](0112-self-hosted-workers-belong-to-teams.md) (the shape
  of a scope) and [0024](0024-project-access-and-org-admin-boundaries.md)

## Context

Files already in a lab's bucket are registered where they are
([ADR 0036](0036-files-content-addressed-uploads.md)). Iki reads them with
its own credentials, so the deployment's operator approves the locations it
may read, and grants it read access there through the cloud's IAM.

A bucket usually belongs to one group: a sequencing core's runs, a
chemistry team's instrument output, a partner's deliveries. An approved
location is a promise about whose data is there. Registering copies that
data into a project, where its members can read it, so whoever may
register from a location may read everything in it. A project's
boundary should hold for files outside Iki as it does for files inside.

## Decision

**Each location names whom it serves.** A location is its URI and the
teams and projects that may register files from it, by their slugs, which
are set once and kept through renames:

```json
[{ "uri": "s3://lab-data/runs/", "teams": ["chemistry"], "projects": [] }]
```

A location serves the projects it lists, and every project of the teams it
lists, except that a team some of whose projects it lists gets only those.
That is a self-hosted worker's scope
([ADR 0112](0112-self-hosted-workers-belong-to-teams.md)), and a project
listed without its team is served too. A location naming no team and no
project is refused at startup.

**The operator names them, where they grant the access.** The scope sits
beside the IAM grant that lets Iki read the bucket: `register_locations` in
the GCP and AWS OpenTofu roots carries each location's teams and projects,
grants Iki read access there, and writes the chart's
`files.registerLocations`, which becomes `IKI_FILES_REGISTER_LOCATIONS`.
No role in Iki widens a
location: whoever can grant Iki a bucket already decides who reads it, so
the org roles stay out of project data
([ADR 0024](0024-project-access-and-org-admin-boundaries.md)).

**A project registers only from a location that serves it.** Registering in
place, a bundle import's registered files, and an instrument collection
rule's location each check the destination project against the location's
scope, before Iki looks for the object. A project outside a location's
scope gets the same answer whether the object exists or not. It names the
locations that serve that project, and no others.
`GET /registrations/locations` lists the locations that serve a project the
caller can see.

**Iki's own files are never a location.** A location in the files bucket,
or in a bucket aliased to it after a restore
([ADR 0099](0099-restores-are-checked-and-tested-automatically.md)), is
refused at startup, and an object there is never registered.

**What's registered stays.** A registered file is pinned to its object's
version, and reading it doesn't check its location again, so narrowing or
removing a location changes only what is registered next.

## Consequences

- Positive: a project's members read only what its locations hold, and an
  outsider can't tell which objects exist under another team's location.
- Positive: one list states, in one place, where Iki may read and for whom,
  on both clouds.
- Negative: a new team or project registers from an existing bucket only
  after the operator adds it to the location, and applies.
- Negative: a slug in the list that names no team or project serves no one,
  silently, until one with that slug exists.

## Alternatives considered

- **Scopes kept in Iki, set by an admin.** It would let an Org or Compute
  Admin point a location at a project of their own, and read another team's
  bucket through it.
- **A location per project, by its ID.** IDs aren't known when the
  infrastructure is written, and a team's bucket usually serves the team.
