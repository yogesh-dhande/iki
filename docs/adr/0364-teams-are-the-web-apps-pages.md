# 0364. Teams are the web app’s pages

- Status: Accepted
- Date: 2026-12-04
- Refines: [0029](0029-react-web-app.md), [0341](0341-team-admins-manage-rosters.md)

## Context

ADR 0029 kept teams server-rendered, as simple forms people rarely visit. Team
Admins (ADR 0341) changed that. A Team Admin keeps their team’s roster, and each
add or remove needs a preview first. The preview lists the person’s role and lab
roles in every project the team is granted, and the named work and reviews that
would need someone else, a page at a time. The roster then shows the result
without a reload. A server-rendered form can show one preview, but it can’t page
through affected work in a dialog, keep the page’s place, or refresh the team’s
projects and the reader’s own access after the change, as the rest of the app does.

## Decision

The list of teams (`/teams/`), a team’s page (`/teams/<slug>/`) and its settings
(`/teams/<slug>/settings/`) are web app pages at the same addresses. They read
only the API (`/api/v1/teams…`), as ADR 0029 requires, so the API’s authorization
is the only authorization. People pages, sign-in and provisioning, and the audit
log stay server-rendered.

A team’s page shows, for each reader, only what the server would allow (ADR 0341):

- **Org Admins** see every team, each with its size and its Team Admins at a glance.
  On a team, they choose its Team Admins with **Change role**, as GitHub’s team
  maintainers are chosen, and add or remove anyone.
- **Team Admins** add and remove ordinary members. Their own row and other Team
  Admins’ rows offer nothing, and the page says why: only an Org Admin appoints or
  removes Team Admins. Adding themselves is refused before anything is sent.
- **Members** see the roster and who keeps it.
- **A team linked to an identity provider group** is read-only for everyone. It
  says which group decides it, and Org Admins get a link to where it’s unlinked.

Team Admins are listed first, then everyone by name. Each row says who added the
person and when, and Auditors get a link to that person’s entries for the team.

Linking a group to a team with Team Admins shows them on the link page. The link
button says it removes their role. One confirmed step demotes exactly the people
shown, each told and audited, then links the group. If anyone became a Team Admin
after the page was opened, nothing changes, and the page shows them for review.

## Consequences

The team pages keep their addresses and URL names, so server pages that link to
them are unchanged. The team pages have browser tests and request budgets, as the
other app pages do. Linking a group returns to Sign-in and provisioning, where the
server’s message says what was linked and who was demoted; the team’s app page
shows no server messages.
