# Manage a team’s roster

An Org Admin can appoint a Team Admin from the team’s existing members. Team
Admins can add and remove ordinary members of their own team. When a team’s
members come from your identity provider, update the linked group there.

## In Iki

Open **People and teams**, then the team. Its **Members** list shows Team Admins
first, with who added each person and when.

- **To appoint or demote a Team Admin,** an Org Admin selects **Change role** on
  the person’s row. Their access to the team’s projects stays the same.
- **To add someone,** a Team Admin or an Org Admin enters their email address
  under **Add a member**. They need an account first.
- **To remove someone,** select **Remove** on their row.

Before anyone is added or removed, Iki shows what changes: their role and lab
roles in each project the team is granted, and the named work and reviews that
would need someone else, each linking to where it’s reassigned. Confirm to make
the change. If what it does changed while you were looking, for example because a
Project Admin granted the team another project, nothing changes, and Iki shows
the new preview to confirm again.

A Team Admin can’t add themselves, change anyone’s team role, or remove a Team
Admin. Only an Org Admin can. Auditors can open each person’s **History** in
the audit log, or **Roster changes in the audit log** for the team.

### Link an identity provider group

In **Admin → Sign-in and provisioning**, choose the team next to the group, then
**Link…**. Once the group decides who is on the team, nobody keeps its roster in
Iki, so its Team Admins become ordinary members first. The link page lists them,
and **Remove the Team Admin role and link group** does both in one step. Each
demoted person is told, and it’s recorded in the audit log.

## With the API

1. Read `GET /teams/{team_id}` for `can.manage_roster`, `can.manage_admins` and
   `linked_groups`. Read `GET /teams/{team_id}/members` for people and their team
   roles. Use `GET /users?email=person@example.com&kind=person&active=true` to look
   up an existing person to add.
2. Send `POST /teams/{team_id}/members/{user_id}/preview` with
   `{"operation":"add"}` or `{"operation":"remove"}`. If `changes_membership`
   is false, the roster is already in the proposed state.
3. Compare `role_before` and `role_after` for each affected project. A null role
   means the person has no project role. The preview includes only changes in
   effective access after accounting for direct grants and other teams. Show
   lab roles gained or lost even when the project role stays the same.
4. Review `assignments` for the person’s named open work that becomes eligible
   or ineligible and pinned reviews that would need a substitute. Each entry
   gives the record ID, HRID, field, project and resulting eligibility. A pinned
   review has a `stage` and `review_assignment_id`. The preview shows up to 100 assignments
   you can read per page. To see more, repeat the preview with
   `next_assignment_cursor` as `assignment_cursor`. The assignment itself stays
   on the record. An invalidated pinned review needs a substitute even if the
   reviewer later regains the role.
5. When ready, `PUT` or `DELETE` the member URL without `/preview`, with the
   preview’s `plan` as the `plan` query parameter. If the change no longer does
   what the preview showed, nothing changes and Iki answers `409` with the
   problem code `roster_plan_changed`. Preview again, review it, and retry with
   the new plan. Without `plan`, the change is made as it stands then. To appoint
   or demote a current member, an Org Admin sends `PUT` to the same URL with
   `/role` appended and the body `{"role":"admin"}` or `{"role":"member"}`.

Team roster and role changes appear in the audit log. Iki tells the affected
person through the existing notifications, subject to their delivery settings.

In the Python SDK, use `client.teams`, and pass the preview’s plan as `plan=`.
In MCP, these tools are in the `admin` area, which a client lists when its
address is `/mcp?areas=admin` ([tool areas](../../server/README.md#tool-areas)).
Start with `list_teams` and `list_team_members`, then use
`preview_team_roster_change` before adding or removing someone:
`add_team_member` and `remove_team_member` require its `plan`. OAuth clients
need `read` and `admin` and access to all projects for roster changes and
previews.
