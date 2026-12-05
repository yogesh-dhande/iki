# 0365. A roster change is made only as previewed

- Status: Accepted
- Date: 2026-12-04
- Refines: [0341](0341-team-admins-manage-rosters.md); follows [0207](0207-commit-the-plan-that-was-reviewed.md)

## Context

ADR 0341 shows a preview before a Team Admin adds or removes someone: their role and
lab roles in each project the team is granted, and the work that would need someone
else. The preview is a snapshot. A Project Admin may grant the team another project,
or change its lab roles, between the preview and the confirmation. The change would
then grant or remove access the Team Admin never saw. In a GxP lab, that access
decision must be attributable to what the person reviewed.

## Decision

A roster preview returns a `plan`: a SHA-256 digest of what the change does to the
person’s access. It covers the team, the person, the operation, whether the
membership changes, their team role, and each project’s role and lab roles before
and after. Adding or removing a member accepts the plan as the `plan` query
parameter. The server checks it after locking the team and its projects, and only
when the change still does something. If what it does now differs, nothing changes,
and the server answers 409 with the problem code `roster_plan_changed`, as other
plans do (ADR 0207). The web app then shows the new preview to confirm again.

Named work is not part of the plan. Assignments are listed a page at a time, and
they change as people work. Removing someone never changes the assignments
themselves: they’re flagged for someone else, and Project Admins are told.

The web app always sends the plan. MCP tools require it, so an agent must preview
before changing a roster. The REST API and the Python SDK accept it as optional, for
scripts that sync rosters from another system. They still go through the same
permission and membership checks.

## Consequences

A roster change reflects the access its approver saw. A preview has to be fetched
again after a 409, which costs one more request only when something changed.
Scripts that skip the plan are no less checked, but they aren’t bound to a preview.
