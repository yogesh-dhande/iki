/**
 * Teams and their rosters (ADR 0341, ADR 0364): what each reader is offered, what a change
 * is said to do before it's made, and the calls the team pages make, against a fake API.
 */

import type { Schemas } from "@ikisci/sdk";
import { cleanup, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { queryClient } from "./api";
import { renderApp } from "./entity-fixtures";
import {
  addedWords,
  adminsAtAGlance,
  assignmentHref,
  assignmentWords,
  auditHref,
  labRoleWords,
  roleWords,
  rosterActions,
  rosterOrder,
  whoKeepsRoster,
  whyNotAdd,
  type AssignmentImpact,
  type RosterPreview,
  type TeamDetail,
  type TeamMember,
} from "./teams";
import { answer, calls, ME, page, problem, project, respond, ROLES, signedIn } from "./test-server";

const TEAM_ID = "00000000-0000-7000-8000-0000000000aa";
const ANA = person("a1", "Ana Ruiz");
const BEN = person("a2", "Ben Okafor");
const CHEN = person("a3", "Chen Li");
const ME_PERSON = { ...person("01", ME.name), id: ME.id, email: ME.email };
const ORG_ADMIN = { id: "00000000-0000-7000-8000-0000000000o1", name: "Grace Hopper" };
const REVIEWER: Schemas["LabRoleOut"] = {
  name: "acme/protein.reviewer",
  label: "Reviewer",
  description: "Reviews purity checks.",
  plugin: "acme/protein",
  uses: [],
};

function person(n: string, name: string): Schemas["UserOut"] {
  return {
    id: `00000000-0000-7000-8000-0000000000${n}`,
    email: `${name.split(" ")[0]?.toLowerCase() ?? n}@example.com`,
    name,
    kind: "person",
    active: true,
    imported_from: "",
  };
}

function member(user: Schemas["UserOut"], role: TeamMember["role"] = "member"): TeamMember {
  return { user, role, added_at: "2026-12-01T17:00:00Z", added_by: ORG_ADMIN };
}

function team(overrides: Partial<TeamDetail> = {}): TeamDetail {
  return {
    id: TEAM_ID,
    name: "Structural Biology",
    slug: "structural-biology",
    description: "Crystallography and cryo-EM of kinases.",
    archived: false,
    created_at: "2026-11-01T17:00:00Z",
    linked_groups: [],
    member_count: 3,
    admins: [],
    my_role: null,
    can: { manage: false, manage_roster: false, manage_admins: false, create_projects: false },
    ...overrides,
  };
}

const AS_ORG_ADMIN = {
  manage: true,
  manage_roster: true,
  manage_admins: true,
  create_projects: true,
};
const AS_TEAM_ADMIN = {
  manage: false,
  manage_roster: true,
  manage_admins: false,
  create_projects: true,
};

function preview(overrides: Partial<RosterPreview> = {}): RosterPreview {
  return {
    changes_membership: true,
    projects: [],
    assignments: [],
    next_assignment_cursor: null,
    plan: "a".repeat(64),
    ...overrides,
  };
}

const REVIEW: AssignmentImpact = {
  id: "00000000-0000-7000-8000-00000000e001",
  hrid: "PUR-000012",
  type: "acme/protein.PurityCheck",
  project_id: "00000000-0000-7000-8000-0000000000p1",
  field: "review",
  field_label: "Independently reviewed",
  required_lab_role: REVIEWER.name,
  eligible_after: false,
  stage: "reviewed",
  review_assignment_id: "00000000-0000-7000-8000-00000000r001",
};

const WORK: AssignmentImpact = {
  ...REVIEW,
  id: "00000000-0000-7000-8000-00000000e002",
  hrid: "PUR-000013",
  field: "analyst",
  field_label: "Analyst",
  required_lab_role: null,
  stage: null,
  review_assignment_id: null,
};

describe("what each reader is offered", () => {
  it("lets only an Org Admin change roles or remove a Team Admin", () => {
    const admin = member(ANA, "admin");
    const ordinary = member(BEN);
    const asTeamAdmin = team({ can: AS_TEAM_ADMIN });
    expect(rosterActions(asTeamAdmin, admin)).toEqual({ changeRole: false, remove: false });
    expect(rosterActions(asTeamAdmin, ordinary)).toEqual({ changeRole: false, remove: true });
    const asOrgAdmin = team({ can: AS_ORG_ADMIN });
    expect(rosterActions(asOrgAdmin, admin)).toEqual({ changeRole: true, remove: true });
    expect(rosterActions(asOrgAdmin, ordinary)).toEqual({ changeRole: true, remove: true });
    // A deactivated member can't be appointed, but a Team Admin who left can be demoted.
    const gone = { ...ordinary, user: { ...BEN, active: false } };
    expect(rosterActions(asOrgAdmin, gone).changeRole).toBe(false);
    expect(rosterActions(asOrgAdmin, { ...gone, role: "admin" }).changeRole).toBe(true);
    expect(rosterActions(team(), ordinary)).toEqual({ changeRole: false, remove: false });
  });

  it("says why someone can't be added before asking the server", () => {
    const keeper = team({ can: AS_TEAM_ADMIN });
    const members = [member(ME_PERSON, "admin"), member(ANA)];
    expect(whyNotAdd(keeper, ANA, members, ME.id)).toBe(
      "Ana Ruiz is already in Structural Biology.",
    );
    expect(whyNotAdd(keeper, ME_PERSON, members, ME.id)).toBe(
      "You’re already in Structural Biology.",
    );
    expect(whyNotAdd(keeper, ME_PERSON, [], ME.id)).toBe(
      "Team Admins can’t add themselves to their team. Ask an Org Admin.",
    );
    expect(whyNotAdd(team({ can: AS_ORG_ADMIN }), ME_PERSON, [], ME.id)).toBeNull();
    expect(whyNotAdd(keeper, { ...BEN, kind: "service" }, members, ME.id)).toMatch(
      /^Service accounts don’t join teams/,
    );
    expect(whyNotAdd(keeper, { ...BEN, active: false }, members, ME.id)).toBe(
      "That person’s account is deactivated.",
    );
    expect(whyNotAdd(keeper, BEN, members, ME.id)).toBeNull();
  });

  it("names who keeps each roster", () => {
    expect(adminsAtAGlance(team())).toBe("No Team Admin");
    expect(adminsAtAGlance(team({ admins: [ANA] }))).toBe("Team Admin: Ana Ruiz");
    expect(adminsAtAGlance(team({ admins: [ANA, BEN, CHEN] }))).toBe(
      "Team Admins: Ana Ruiz, Ben Okafor and Chen Li",
    );
    expect(adminsAtAGlance(team({ linked_groups: ["SG-Structural"] }))).toBe(
      "Members from SG-Structural",
    );
    expect(whoKeepsRoster(team())).toBe("An Org Admin keeps Structural Biology’s roster.");
    expect(whoKeepsRoster(team({ admins: [ANA] }))).toBe(
      "Ana Ruiz keeps Structural Biology’s roster, with the Org Admins.",
    );
  });

  it("lists Team Admins first, then everyone by name", () => {
    const sorted = [member(CHEN), member(BEN, "admin"), member(ANA)].sort(rosterOrder);
    expect(sorted.map((m) => m.user.name)).toEqual(["Ben Okafor", "Ana Ruiz", "Chen Li"]);
  });

  it("says how each came to be on the roster, and links their history", () => {
    expect(addedWords(member(ANA), team())).toMatch(/^Added by Grace Hopper on \d+ Dec 2026$/);
    const synced = { ...member(ANA), added_by: null };
    expect(addedWords(synced, team({ linked_groups: ["SG-Structural"] }))).toMatch(
      /^From SG-Structural since/,
    );
    expect(auditHref(TEAM_ID, ANA.id)).toBe(`/admin/audit/?team=${TEAM_ID}&target=${ANA.id}`);
  });
});

describe("what a change is said to do", () => {
  const impact = {
    project: { id: "p1", name: "Kinase Atlas", slug: "kinase-atlas" },
    role_before: "runner" as const,
    role_after: null,
    lab_roles_gained: [],
    lab_roles_lost: [REVIEWER.name],
  };

  it("gives each project's role and lab roles before and after", () => {
    expect(roleWords(impact.role_before, ROLES)).toBe("Runner");
    expect(roleWords(impact.role_after, ROLES)).toBe("No access");
    expect(labRoleWords(impact, [REVIEWER])).toBe("Loses Reviewer");
    expect(labRoleWords({ ...impact, lab_roles_lost: [] }, [REVIEWER])).toBe("No change");
    expect(labRoleWords({ ...impact, lab_roles_gained: ["acme/protein.qa"] }, [REVIEWER])).toBe(
      "Gains acme/protein.qa; loses Reviewer",
    );
  });

  it("says why each assignment needs someone else, and where it's changed", () => {
    expect(assignmentWords(REVIEW, [REVIEWER])).toBe(
      "Named to review: Independently reviewed. Needs someone else: they’d no longer be Reviewer.",
    );
    expect(assignmentHref(REVIEW)).toBe("/entities/PUR-000012/#reviewers");
    expect(assignmentWords(WORK, [])).toBe("Named as Analyst. Needs someone else.");
    expect(assignmentHref(WORK)).toBe("/entities/PUR-000013/");
    expect(assignmentWords({ ...WORK, eligible_after: true }, [])).toBe(
      "Named as Analyst. They could do it again.",
    );
  });
});

// --- The pages -------------------------------------------------------------------------

function onTeamPage(detail: TeamDetail, members: TeamMember[], me: Partial<Schemas["MeOut"]> = {}) {
  signedIn(me);
  answer("GET /api/v1/lab-roles", page([REVIEWER]));
  answer("GET /api/v1/teams", page([detail]));
  answer(`GET /api/v1/teams/${TEAM_ID}`, detail);
  answer(`GET /api/v1/teams/${TEAM_ID}/members`, page(members));
  answer("GET /api/v1/projects", page([project()]));
}

function roster() {
  return within(screen.getByRole("list", { name: "Members" }));
}

describe("the list of teams", () => {
  it("shows an Org Admin each team's Team Admins at a glance", async () => {
    signedIn({ can: { ...ME.can, manage_org: true } });
    answer(
      "GET /api/v1/teams",
      page([
        team({ admins: [ANA, BEN], member_count: 12 }),
        team({ id: "t2", name: "Chemistry", slug: "chemistry", admins: [], member_count: 1 }),
      ]),
    );
    await renderApp("/teams/");
    const rows = within(screen.getByRole("list", { name: "Teams" }));
    expect(rows.getByText(/12 members/).closest("li")).toHaveTextContent(
      "Team Admins: Ana Ruiz and Ben Okafor",
    );
    expect(rows.getByRole("link", { name: "Chemistry" }).closest("li")).toHaveTextContent(
      "1 member · No Team Admin",
    );
    expect(screen.getByRole("heading", { name: "Create a team" })).toBeInTheDocument();
  });
});

describe("a team's roster", () => {
  it("lets a Team Admin add someone once they've seen what it changes", async () => {
    const detail = team({ can: AS_TEAM_ADMIN, my_role: "admin", admins: [ME_PERSON] });
    onTeamPage(detail, [member(ME_PERSON, "admin"), member(ANA)]);
    answer("GET /api/v1/users", page([BEN]));
    answer(
      `POST /api/v1/teams/${TEAM_ID}/members/${BEN.id}/preview`,
      preview({
        projects: [
          {
            project: { id: "p1", name: "Kinase Atlas", slug: "kinase-atlas" },
            role_before: null,
            role_after: "runner",
            lab_roles_gained: [REVIEWER.name],
            lab_roles_lost: [],
          },
        ],
      }),
    );
    answer(`PUT /api/v1/teams/${TEAM_ID}/members/${BEN.id}`, member(BEN));
    const { user } = await renderApp("/teams/structural-biology/");
    await screen.findByRole("list", { name: "Members" });
    expect(screen.getByText(/You’re a Team Admin: you add and remove/)).toBeInTheDocument();
    // Their own row, a Team Admin's, offers nothing; nor does anyone's role.
    expect(roster().queryByRole("button", { name: /^Change role/ })).toBeNull();
    expect(roster().queryByRole("button", { name: /^Remove Rosalind/ })).toBeNull();
    expect(
      roster().getByRole("button", { name: "Remove Ana Ruiz from Structural Biology" }),
    ).toBeInTheDocument();

    await user.type(screen.getByRole("textbox", { name: "Email address" }), BEN.email);
    await user.click(screen.getByRole("button", { name: "Add member" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Add Ben Okafor to Structural Biology?",
    });
    const projects = await within(dialog).findByRole("list", { name: "In each project" });
    expect(projects).toHaveTextContent("Kinase Atlas");
    expect(projects).toHaveTextContent("Role: No access → Runner");
    expect(projects).toHaveTextContent("Lab roles: Gains Reviewer");
    expect(dialog).toHaveTextContent("Ben Okafor is told, and the change is recorded");
    expect(calls("PUT")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Add to team" }));
    await screen.findByText("Added Ben Okafor to Structural Biology.");
    const [put] = calls("PUT", `/api/v1/teams/${TEAM_ID}/members/${BEN.id}`);
    expect(put?.query.get("plan")).toBe("a".repeat(64));
  });

  it("says, before asking, that a Team Admin can't add themselves", async () => {
    const detail = team({ can: AS_TEAM_ADMIN, my_role: "admin" });
    onTeamPage(detail, [member(ME_PERSON, "admin")]);
    answer("GET /api/v1/users", page([ME_PERSON]));
    const { user } = await renderApp("/teams/structural-biology/");
    await screen.findByRole("list", { name: "Members" });
    await user.type(screen.getByRole("textbox", { name: "Email address" }), ME.email);
    await user.click(screen.getByRole("button", { name: "Add member" }));
    expect(await screen.findAllByText("You’re already in Structural Biology.")).not.toHaveLength(0);
    expect(calls("POST")).toHaveLength(0);
  });

  it("says how someone new gets an account, as the deployment makes them", async () => {
    for (const scim of [false, true]) {
      document.head.querySelector('meta[name="iki-provisioning"]')?.remove();
      if (scim) {
        const meta = document.createElement("meta");
        meta.name = "iki-provisioning";
        meta.content = "scim";
        document.head.append(meta);
      }
      onTeamPage(team({ can: AS_TEAM_ADMIN, my_role: "admin" }), [member(ME_PERSON, "admin")]);
      answer("GET /api/v1/users", page([]));
      const { user } = await renderApp("/teams/structural-biology/");
      const email = await screen.findByRole("textbox", { name: "Email address" });
      expect(email).toHaveAccessibleDescription(
        scim
          ? /^People can be added once your identity provider provisions them\./
          : /^People can be added once they’ve signed in to Iki for the first time\./,
      );
      await user.type(email, "new@example.com");
      await user.click(screen.getByRole("button", { name: "Add member" }));
      await waitFor(() => {
        expect(email).toHaveAccessibleDescription(
          scim
            ? /Your identity provider provisions them: assign Iki to them there/
            : /has signed in to Iki yet\. Ask them to sign in once, then add them\./,
        );
      });
      expect(calls("POST")).toEqual([]);
      cleanup();
      queryClient.clear();
    }
  });

  it("shows the work a removal leaves without anyone, a page at a time", async () => {
    const detail = team({ can: AS_TEAM_ADMIN, my_role: "admin" });
    onTeamPage(detail, [member(ME_PERSON, "admin"), member(ANA)]);
    const path = `POST /api/v1/teams/${TEAM_ID}/members/${ANA.id}/preview`;
    answer(path, (call: { body: { assignment_cursor?: string } }) =>
      call.body.assignment_cursor
        ? preview({ assignments: [WORK] })
        : preview({
            projects: [
              {
                project: { id: "p1", name: "Kinase Atlas", slug: "kinase-atlas" },
                role_before: "runner",
                role_after: null,
                lab_roles_gained: [],
                lab_roles_lost: [REVIEWER.name],
              },
            ],
            assignments: [REVIEW],
            next_assignment_cursor: "next",
          }),
    );
    answer(`DELETE /api/v1/teams/${TEAM_ID}/members/${ANA.id}`, respond(204));
    const { user } = await renderApp("/teams/structural-biology/");
    await user.click(
      await screen.findByRole("button", { name: "Remove Ana Ruiz from Structural Biology" }),
    );
    const dialog = await screen.findByRole("alertdialog", {
      name: "Remove Ana Ruiz from Structural Biology?",
    });
    const work = await within(dialog).findByRole("list", {
      name: "Work that would need someone else",
    });
    expect(within(work).getByRole("link", { name: "PUR-000012" })).toHaveAttribute(
      "href",
      "/entities/PUR-000012/#reviewers",
    );
    expect(dialog).toHaveTextContent("Lab roles: Loses Reviewer");
    await user.click(within(dialog).getByRole("button", { name: "Show more" }));
    await within(work).findByRole("link", { name: "PUR-000013" });
    await user.click(within(dialog).getByRole("button", { name: "Remove from team" }));
    await screen.findByText("Removed Ana Ruiz from Structural Biology.");
  });

  it("shows what a removal does now when it changed since it was shown", async () => {
    const detail = team({ can: AS_TEAM_ADMIN, my_role: "admin" });
    onTeamPage(detail, [member(ME_PERSON, "admin"), member(ANA)]);
    let previews = 0;
    answer(`POST /api/v1/teams/${TEAM_ID}/members/${ANA.id}/preview`, () => {
      previews += 1;
      return preview({ plan: String(previews).repeat(64) });
    });
    answer(
      `DELETE /api/v1/teams/${TEAM_ID}/members/${ANA.id}`,
      (call: { query: URLSearchParams }) =>
        call.query.get("plan") === "1".repeat(64)
          ? problem(409, "roster_plan_changed", "What this change does has changed.")
          : respond(204),
    );
    const { user } = await renderApp("/teams/structural-biology/");
    await user.click(
      await screen.findByRole("button", { name: "Remove Ana Ruiz from Structural Biology" }),
    );
    const dialog = await screen.findByRole("alertdialog");
    await within(dialog).findByText(/Nothing changes in any project/);
    await user.click(within(dialog).getByRole("button", { name: "Remove from team" }));
    await within(dialog).findByText(/changed while you were looking, so nothing changed/);
    await waitFor(() => {
      expect(previews).toBe(2);
    });
    await user.click(within(dialog).getByRole("button", { name: "Remove from team" }));
    await screen.findByText("Removed Ana Ruiz from Structural Biology.");
    const sent = calls("DELETE").map((c) => c.query.get("plan"));
    expect(sent).toEqual(["1".repeat(64), "2".repeat(64)]);
  });

  it("lets an Org Admin appoint a Team Admin", async () => {
    onTeamPage(team({ can: AS_ORG_ADMIN }), [member(ANA)], {
      can: { ...ME.can, manage_org: true, read_audit: true },
    });
    answer(`PUT /api/v1/teams/${TEAM_ID}/members/${ANA.id}/role`, member(ANA, "admin"));
    const { user } = await renderApp("/teams/structural-biology/");
    expect(
      await screen.findByRole("link", { name: "Roster changes in the audit log" }),
    ).toHaveAttribute("href", `/admin/audit/?team=${TEAM_ID}`);
    expect(roster().getByRole("link", { name: /^History of Ana Ruiz/ })).toHaveAttribute(
      "href",
      `/admin/audit/?team=${TEAM_ID}&target=${ANA.id}`,
    );
    // The app's page now: the sidebar marks where it is without a page load.
    const nav = within(screen.getByRole("navigation", { name: "Main" }));
    expect(nav.getByRole("link", { name: "People and teams" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    await user.click(roster().getByRole("button", { name: "Change role of Ana Ruiz" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Change Ana Ruiz’s role in Structural Biology",
    });
    const change = within(dialog).getByRole("button", { name: "Change role" });
    expect(change).toHaveAttribute("aria-disabled", "true");
    await user.click(within(dialog).getByRole("radio", { name: /^Team Admin/ }));
    await user.click(change);
    await screen.findByText("Ana Ruiz is a Team Admin of Structural Biology now.");
    expect(calls("PUT").map((c) => c.body)).toEqual([{ role: "admin" }]);
  });

  it("is read-only when an identity provider group decides it", async () => {
    onTeamPage(
      team({ can: { ...AS_ORG_ADMIN, manage_roster: false, manage_admins: false } }),
      [member(ANA)],
      { can: { ...ME.can, manage_org: true } },
    );
    answer(`GET /api/v1/teams/${TEAM_ID}`, {
      ...team({ can: { ...AS_ORG_ADMIN, manage_roster: false, manage_admins: false } }),
      linked_groups: ["SG-Structural"],
    });
    await renderApp("/teams/structural-biology/");
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent(
      "Members come from the identity provider group SG-Structural. Change who is in it at your identity provider",
    );
    expect(within(note).getByRole("link", { name: "Sign-in and provisioning" })).toHaveAttribute(
      "href",
      "/admin/sign-in/",
    );
    await screen.findByRole("list", { name: "Members" });
    expect(screen.queryByRole("heading", { name: "Add a member" })).toBeNull();
    expect(roster().queryByRole("button")).toBeNull();
  });
});
