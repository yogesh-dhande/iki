# 0374. Actions are run from the palette

- Status: Accepted
- Date: 2026-12-06
- Refines: [0176](0176-the-app-is-laid-out-around-a-sidebar-and-what-you-can-read.md)
- Builds on: [0042](0042-action-runs-and-jobs.md),
  [0073](0073-unattended-agents-act-for-a-person-by-delegation.md)

## Context

Running an action starts from a project or a record. A scientist who wants to align two
proteins, or fit a plate's dose–response curves, opens the project, then Runs, then New,
then picks the action from a list of everything installed. Search everything (⌘K) finds
records, runs and projects, but not what can be done with them. Benchling, Linear and
GitHub let a command palette do things as well as find them.

Three things make actions unlike the palette's other kinds:

- **An action isn't in a project.** It's installed on the deployment, and runs in a
  project. A person in four projects may run it in all four, in one, or in none, and
  the role it needs depends on its tier: Editor on the self-hosted and backend tiers,
  Runner on the container and VM tiers (ADR 0042).
- **Some can't run here at all.** An action whose plugin is detached, whose settings or
  secrets are unset, or whose tier has no machines bound, is installed but can't run.
- **The run form needs a project.** It's the project's form: what a run makes belongs to
  its project, and its inputs are read from it (ADR 0066).

## Decision

**Search everything finds actions, as a kind of its own: Actions, first.** An action
someone types the name of is what they mean to do, and a group of a few rows ahead of
the records costs nothing when nothing matches. Each is listed once, with its label and
its plugin, and the projects it would run in.

**An action is listed if, and only if, its person may run it somewhere.** It's listed when:

- it's installed (its plugin is in the deployment's lockfile) and this deployment can run
  it now, as the run form's own availability check says; and
- its person may launch it in at least one active project, as launching decides: the
  tier's permission, by `permissions.can`, in a project that isn't archived. A team's
  grant counts as its members' own, and a delegated token's scopes and projects narrow it
  as they narrow every call (ADR 0073).

Nothing else is listed: not an action its person can't run anywhere, nor a project they
can't run it in. Its projects are every project where they may run it, by name: never a
project they only read, never an archived one, never another organization's.

**Matching is by every word.** Each word typed must be in the action's label, its
qualified name or its plugin's title, in any order, from the first letter: actions are
few, and found in memory, so they need no index and no three characters. Labels that
start with the text come first, then by label.

**Choosing one opens its run form, asking for the project only when more than one would
do.**

- **One project:** ↵ opens the run form there, `/projects/<slug>/runs/new/?action=<name>`,
  with the action chosen. It's the form a project's page opens; there is no second one.
- **More than one:** the palette asks which, in place. The same text box now filters the
  projects where it may run, by name; the arrows move through them, ↵ opens the run form in
  the one chosen and ⌘↵ (Ctrl+↵) opens it in a new tab. Esc, the back button or the Esc
  button go back to the results as they were, with the action active again; only then
  does Esc close the palette. Nothing is asked of the server: the projects came with the
  action.
- **None:** the action isn't listed.

The box's label says what it's for ("Choose a project to run Align two proteins in"), a
status line announces how many projects there are as they're filtered, and focus never
leaves the text box.

**`GET /api/v1/search` answers it.** No second endpoint: the palette already asks it, so
opening the palette costs no more requests, and typing costs none beyond the search's own.

- The group's kind is `actions`; each result's kind is `action`, its `id` the action's
  qualified name, its `detail` its plugin's title, and its `projects` every project the
  person may run it in. Its `href` is the run form when one project would do, and empty
  when the project is to be chosen. The group has no full list to link to.
- The projects come from `runs.services.launchable_projects`: the active projects where the
  request holds a role, read once with their roles by `permissions.remember_roles`, each
  tier then asked of `permissions.can` with no more queries. That's three queries, however
  many projects there are, and none when no installed action matches the text. A test
  holds the count the same for a person in one project and in twelve.

## Consequences

- A person runs an action from anywhere in two keystrokes and a word: ⌘K, its name, ↵.
- The run form still checks everything when the run starts: inputs, consent for outside
  APIs, approvals and budgets. The palette's list is what may be started, not a promise
  that every run will be accepted.
- An action someone can't run is never suggested, so a Viewer's palette finds no actions.
  A person who expects one and doesn't find it learns why on the project's run form, which
  says which role each needs.
- An Org Admin who isn't a member of a project isn't offered it: running needs a role in
  the project, which an organization role doesn't give.
- The palette's request budget is unchanged: one request to open it, one for each pause in
  typing, and none to choose a project.
