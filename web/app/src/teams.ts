/**
 * Teams and their rosters (ADR 0341, ADR 0364): who is in each team, who keeps its roster,
 * and what adding or removing someone would change, worked out here for the team pages.
 *
 * An Org Admin appoints Team Admins from a team's members and removes them. A Team Admin
 * adds and removes the team's ordinary members, and can't add themselves or change anyone's
 * team role. A team whose members come from an identity provider group is changed only
 * there. The pages offer only what the server would allow, and say why where it matters.
 *
 * Every add or remove is previewed first: the person's role and lab roles in each project
 * the team is granted, before and after, and their named work and reviews that would need
 * someone else. It's made only as previewed (ADR 0365): the preview's `plan` goes with it.
 */

import { ApiError, unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import { everyPage, iki, TEAMS, type LabRole, type Role, type RoleName } from "./api";
import { fetchPageRead } from "./page-reads";

export type Team = Schemas["TeamOut"];
export type TeamDetail = Schemas["TeamDetailOut"];
export type TeamMember = Schemas["TeamMemberOut"];
export type TeamRole = TeamMember["role"];
export type Person = TeamMember["user"];
export type RosterPreview = Schemas["TeamRosterPreviewOut"];
export type ProjectImpact = Schemas["TeamRosterProjectImpact"];
export type AssignmentImpact = Schemas["TeamRosterAssignmentImpact"];
export type RosterOperation = "add" | "remove";

// --- Reads -------------------------------------------------------------------------------

/** Every team the reader sees: Org Admins, every one; others, their own. Active ones first,
 * then by name. */
export const teamsQuery = queryOptions({
  queryKey: [...TEAMS, "all"],
  queryFn: async ({ signal }) =>
    (
      await everyPage(async (page) =>
        unwrap(await iki.GET("/api/v1/teams", { params: { query: page }, signal })),
      )
    ).sort(teamOrder),
});

export function teamOrder(a: Team, b: Team): number {
  return Number(a.archived) - Number(b.archived) || a.name.localeCompare(b.name);
}

/** One team, by its slug, as its page's address has it: with what the reader may do. */
export function teamQuery(slug: string) {
  return queryOptions({
    queryKey: [...TEAMS, "by-slug", slug],
    queryFn: async ({ signal }): Promise<TeamDetail> => {
      const found = unwrap(
        await iki.GET("/api/v1/teams", { params: { query: { slug, limit: 1 } }, signal }),
      ).items[0];
      if (!found) {
        throw new ApiError({
          type: "about:blank",
          title: "Not Found",
          status: 404,
          detail: "There’s no such team, or you can’t see it.",
          code: "not_found",
        });
      }
      return unwrap(
        await iki.GET("/api/v1/teams/{team_id}", {
          params: { path: { team_id: found.id } },
          signal,
        }),
      );
    },
  });
}

/** A team's members, Team Admins first, then by name. */
export function teamMembersQuery(teamId: string) {
  return queryOptions({
    queryKey: [...TEAMS, teamId, "members"],
    queryFn: async ({ signal }) =>
      (
        await everyPage(async (page) =>
          unwrap(
            await iki.GET("/api/v1/teams/{team_id}/members", {
              params: { path: { team_id: teamId }, query: page },
              signal,
            }),
          ),
        )
      ).sort(rosterOrder),
  });
}

export function rosterOrder(a: TeamMember, b: TeamMember): number {
  return (
    Number(b.role === "admin") - Number(a.role === "admin") ||
    personName(a.user).localeCompare(personName(b.user))
  );
}

/** The projects a team holds that the reader sees, by name, archived ones last. */
export function teamProjectsQuery(teamId: string) {
  return queryOptions({
    queryKey: ["projects", "by-team", teamId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/projects", {
            params: { query: { team: teamId, sort: "name", ...page } },
            signal,
          }),
        ),
      ),
  });
}

/** What adding or removing someone would change, a page of their affected work at a time.
 * Never kept: each opening of the dialog reads it afresh. */
export function rosterPreviewQuery(teamId: string, userId: string, operation: RosterOperation) {
  return infiniteQueryOptions({
    queryKey: [...TEAMS, teamId, "preview", userId, operation],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.POST("/api/v1/teams/{team_id}/members/{user_id}/preview", {
          params: { path: { team_id: teamId, user_id: userId } },
          body: { operation, ...(pageParam ? { assignment_cursor: pageParam } : {}) },
          // A read, though it's sent as a POST: it stops with the page, as reads do.
          fetch: fetchPageRead,
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_assignment_cursor ?? undefined,
    staleTime: 0,
    gcTime: 0,
  });
}

// --- Writes ------------------------------------------------------------------------------

/** Adds or removes someone, only as previewed: the preview's `plan` says what it showed. */
export async function changeRoster(
  teamId: string,
  userId: string,
  operation: RosterOperation,
  plan: string,
): Promise<void> {
  const params = { path: { team_id: teamId, user_id: userId }, query: { plan } };
  if (operation === "add") {
    unwrap(await iki.PUT("/api/v1/teams/{team_id}/members/{user_id}", { params }));
  } else {
    unwrap(await iki.DELETE("/api/v1/teams/{team_id}/members/{user_id}", { params }));
  }
}

/** An Org Admin appoints a Team Admin, or makes one an ordinary member again. */
export async function setTeamRole(
  teamId: string,
  userId: string,
  role: TeamRole,
): Promise<TeamMember> {
  return unwrap(
    await iki.PUT("/api/v1/teams/{team_id}/members/{user_id}/role", {
      params: { path: { team_id: teamId, user_id: userId } },
      body: { role },
    }),
  );
}

/** Whether a refusal says the change no longer does what was previewed. */
export function planChanged(error: unknown): boolean {
  return error instanceof ApiError && error.problem.code === "roster_plan_changed";
}

// --- What the pages offer ----------------------------------------------------------------

export function personName(person: Pick<Person, "name" | "email">): string {
  return person.name || person.email;
}

/** What the reader may do to one member's place on the roster: only what the server
 * allows (ADR 0341). Only an Org Admin changes team roles or removes a Team Admin; a Team
 * Admin removes ordinary members, never themselves. Nothing, on a linked team. */
export function rosterActions(
  team: Pick<TeamDetail, "can">,
  member: TeamMember,
): { changeRole: boolean; remove: boolean } {
  const appointable = member.user.active && member.user.kind === "person";
  return {
    changeRole: team.can.manage_admins && (member.role === "admin" || appointable),
    remove: team.can.manage_roster && (member.role === "member" || team.can.manage_admins),
  };
}

/** Why someone can't be added, in words, before anything is asked of the server; or null
 * when they can be, as far as the page knows. The server checks again. */
export function whyNotAdd(
  team: Pick<TeamDetail, "can" | "name">,
  person: Person,
  members: TeamMember[],
  meId: string,
): string | null {
  const name = personName(person);
  if (members.some((m) => m.user.id === person.id)) {
    return person.id === meId
      ? `You’re already in ${team.name}.`
      : `${name} is already in ${team.name}.`;
  }
  if (person.id === meId && !team.can.manage_admins) {
    return "Team Admins can’t add themselves to their team. Ask an Org Admin.";
  }
  if (person.kind === "service") {
    return "Service accounts don’t join teams. Give them a role in each project they need.";
  }
  if (person.imported_from) {
    return `${name} is only known here from records imported from ${person.imported_from}.`;
  }
  if (!person.active) return "That person’s account is deactivated.";
  return null;
}

/** "Ana Ruiz", "Ana Ruiz and Ben Ko", "Ana Ruiz, Ben Ko and Chen Li". */
export function listed(names: readonly string[]): string {
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1] ?? ""}`;
}

/** Who keeps the roster, for its members to know whom to ask. */
export function whoKeepsRoster(team: Pick<Team, "admins" | "linked_groups" | "name">): string {
  if (team.linked_groups.length) {
    return `${team.name}’s members come from your identity provider.`;
  }
  const names = team.admins.map((a) => a.name);
  if (!names.length) return `An Org Admin keeps ${team.name}’s roster.`;
  return `${listed(names)} ${names.length === 1 ? "keeps" : "keep"} ${team.name}’s roster, with the Org Admins.`;
}

/** A team's Team Admins at a glance, as the list of teams shows them. */
export function adminsAtAGlance(team: Pick<Team, "admins" | "linked_groups">): string {
  if (team.linked_groups.length) {
    return `Members from ${listed(team.linked_groups)}`;
  }
  if (!team.admins.length) return "No Team Admin";
  const names = team.admins.map((a) => a.name);
  return `${names.length === 1 ? "Team Admin" : "Team Admins"}: ${listed(names)}`;
}

/** A day as people read it here: "3 Dec 2026". */
export function dayWords(instant: string): string {
  return new Date(instant).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

/** How someone came to be on the roster. */
export function addedWords(member: TeamMember, team: Pick<Team, "linked_groups">): string {
  const day = dayWords(member.added_at);
  if (member.added_by) return `Added by ${member.added_by.name} on ${day}`;
  if (team.linked_groups.length) return `From ${listed(team.linked_groups)} since ${day}`;
  return `Added on ${day}`;
}

/** The audit log's entries for a team's roster, or one person's place on it. */
export function auditHref(teamId: string, userId?: string): string {
  const query = new URLSearchParams({ team: teamId });
  if (userId) query.set("target", userId);
  return `/admin/audit/?${query.toString()}`;
}

// --- What a change does, in words ---------------------------------------------------------

/** A project role before or after, as its label: "Editor", or "No access". */
export function roleWords(role: RoleName | null, roles: readonly Role[]): string {
  if (role === null) return "No access";
  return roles.find((r) => r.name === role)?.label ?? role;
}

function labLabels(names: readonly string[], labRoles: readonly LabRole[]): string {
  return listed(names.map((n) => labRoles.find((r) => r.name === n)?.label ?? n));
}

/** The lab roles gained and lost in a project: "Gains QA; loses Reviewer", or "No change". */
export function labRoleWords(impact: ProjectImpact, labRoles: readonly LabRole[]): string {
  const parts = [
    impact.lab_roles_gained.length ? `gains ${labLabels(impact.lab_roles_gained, labRoles)}` : "",
    impact.lab_roles_lost.length ? `loses ${labLabels(impact.lab_roles_lost, labRoles)}` : "",
  ].filter(Boolean);
  const said = parts.join("; ");
  return said ? said.charAt(0).toUpperCase() + said.slice(1) : "No change";
}

/** Where an affected assignment is changed: a pinned review on its record's Reviewers, other
 * named work on the record itself. */
export function assignmentHref(assignment: AssignmentImpact): string {
  const record = `/entities/${encodeURIComponent(assignment.hrid)}/`;
  return assignment.stage ? `${record}#reviewers` : record;
}

/** What happens to one assignment: why it needs someone else, or that they could do it. */
export function assignmentWords(
  assignment: AssignmentImpact,
  labRoles: readonly LabRole[],
): string {
  const what = assignment.stage
    ? `Named to review: ${assignment.field_label}`
    : `Named as ${assignment.field_label}`;
  const role = assignment.required_lab_role
    ? labLabels([assignment.required_lab_role], labRoles)
    : null;
  if (assignment.eligible_after) {
    return `${what}. They could do it again${role ? `, as ${role}` : ""}.`;
  }
  return `${what}. Needs someone else${role ? `: they’d no longer be ${role}` : ""}.`;
}
