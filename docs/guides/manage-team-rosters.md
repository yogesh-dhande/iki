# Manage a team’s roster

An Org Admin can appoint a Team Admin from the team’s existing members. Team
Admins can add and remove ordinary members of their own team. When a team’s
members come from your identity provider, update the linked group there.
Demote the current Team Admins before linking an identity provider group to a
team.

## Preview a change with the API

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
5. When ready, `PUT` or `DELETE` the member URL without `/preview`. To appoint or
   demote a current member, an Org Admin sends `PUT` to the same URL with
   `/role` appended and the body `{"role":"admin"}` or `{"role":"member"}`.

Team roster and role changes appear in the audit log. Iki tells the affected
person through the existing notifications, subject to their delivery settings.

In the Python SDK, use `client.teams`. In MCP, start with `list_teams` and
`list_team_members`, then use `preview_team_roster_change` before adding or
removing someone. OAuth clients need `read` and `admin` and access to all projects
for roster changes and previews.
