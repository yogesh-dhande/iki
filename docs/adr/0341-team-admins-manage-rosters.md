# 0341. Team Admins manage their team’s roster

- Status: Accepted (refined by [0364](0364-teams-are-the-web-apps-pages.md) and [0365](0365-a-roster-change-is-made-only-as-previewed.md))
- Date: 2026-12-02
- Refines: [0024](0024-project-access-and-org-admin-boundaries.md), [0026](0026-saml-and-scim-provisioning.md)

## Context

A lab’s team needs to update its roster without asking IT for each change. A roster
change can alter someone’s access to unpublished research or leave them named on a
review they can no longer do. GitHub shows the repositories someone would gain
before the team maintainer adds them.
[GitHub’s team membership workflow](https://docs.github.com/en/organizations/organizing-members-into-teams/adding-organization-members-to-a-team)

## Decision

An Org Admin can appoint active team members as Team Admins and revoke those
appointments. A Team Admin can add or remove ordinary members on that team.
They cannot add themselves, appoint or remove Team Admins, change team settings,
or use their team role to change any project grants. Existing Org Admin and
Project Admin permissions still apply when those roles are held independently.

A team linked to an identity provider group refuses manual roster changes and Team
Admin appointments. An Org Admin demotes the team’s current Team Admins before
linking a group. This prevents a previous appointment from becoming active when
the group is later unlinked. Team membership, appointment and group linkage
changes serialize on the team. Roster changes also lock the projects that grant
access to the team so that review assignment and signing use the same membership.

A read-only preview shows the proposed change for one person. It computes their
highest project role and their declared lab roles with and without the team’s
grants, including grants on projects another team owns. It includes named open
assignments whose eligibility changes under the rules for My work and pinned
review assignments that would need a substitute. The preview shows only
assignment details the caller can already read. It is a snapshot to review before
applying a change. The server checks permission and membership again when applying it.
[Pinned review assignments](0340-a-review-stage-can-be-assigned-to-an-eligible-person.md)

Each manual change records an audit event and sends the affected person a
notification using their existing delivery settings. Any named work and record
history stay intact. Roster changes, including identity-provider sync, flag
review assignments that need a substitute. The existing reassignment check
tells Project Admins when a removal leaves named work ineligible.

## Consequences

Org Admins can delegate routine roster updates and remain responsible for choosing
the delegates. Project Admins decide which roles a team’s members inherit before
granting it access to a project. Existing team memberships migrate as ordinary
members.
