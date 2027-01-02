/**
 * A project's starters (ADR 0303): choosing a plugin's review flow, drawn from the plugins'
 * real flows (flow-fixtures.json), the lab role that plays each of its parts and who holds
 * it; previewing what applying changes; applying it. And the deployment's defaults (ADR
 * 0302). Against a fake API.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { queryClient } from "./api";
import { renderApp } from "./entity-fixtures";
import fixtures from "./flow-fixtures.json";
import { canStaff, eligible, type Member } from "./starters";
import { answer, calls, ME, page, problem, project, sent, signedIn, TEAM } from "./test-server";

beforeAll(() => {
  // jsdom lays nothing out, so it has nothing to scroll into view.
  Element.prototype.scrollIntoView = () => undefined;
});

const SERVICE = project({
  id: "00000000-0000-7000-8000-0000000000s1",
  name: "Assay Core",
  slug: "assay-core",
});
/** A lab's own lab role, which a starter's part can be bound to instead (ADR 0304). */
const REVIEWER = "acme/assay_core.reviewer";

function person(
  id: string,
  name: string,
  role: Member["role"],
  lab: string[] = [],
  more: Partial<Schemas["UserOut"]> = {},
): Member {
  return {
    id,
    added_at: "2026-03-14T09:00:00Z",
    role,
    team: null,
    team_size: null,
    lab_roles: lab.map((r) => ({
      role: r,
      label: r,
      declared: true,
      granted_at: "2026-03-14T09:00:00Z",
      granted_by: null,
    })),
    user: {
      id: `${id}-user`,
      name,
      email: `${name.split(" ")[0]?.toLowerCase() ?? "x"}@example.com`,
      kind: "person",
      active: true,
      imported_from: "",
      ...more,
    },
  };
}

const ADA = person("m1", "Ada Lovelace", "editor");
const BARBARA = person("m2", "Barbara McClintock", "editor");
const CARL = person("m3", "Carl Woese", "viewer");
const DOROTHY = person("m4", "Dorothy Hodgkin", "admin");
const AGENT = person("m5", "Plate robot", "editor", [], { kind: "service" });
const LEFT = person("m6", "Lise Meitner", "editor", [], { active: false });
const TEAM_GRANT: Member = { ...person("m7", "x", "admin"), user: null, team: TEAM, team_size: 4 };
const MEMBERS = [ADA, BARBARA, CARL, DOROTHY, AGENT, LEFT, TEAM_GRANT];

function flowOf(name: string): Schemas["TypeFlowOut"] {
  const found = fixtures.types.find((t) => t.type === name);
  if (!found) throw new Error(name);
  return found as unknown as Schemas["TypeFlowOut"];
}

/** A reviewed type's flows, as `GET …/flow` serves them where `flow` is the default. */
function withDefault(name: string, flow: string): Schemas["TypeFlowOut"] {
  const found = flowOf(name);
  if (!found.review) throw new Error(`${name} isn't reviewed`);
  return {
    ...found,
    review: {
      ...found.review,
      flows: found.review.flows.map((f) => ({ ...f, default: f.flow === flow })),
    },
  };
}

/** The states a drawn flow lists, by label. */
function stateNames(list: HTMLElement): string[] {
  return within(list)
    .getAllByRole("button")
    .map((b) => b.textContent.split(",")[0] ?? "");
}

const SHARED = "iki/lab_roles.";
const [LAB_ANALYST, LAB_REVIEWER, LAB_QA] = [
  `${SHARED}analyst`,
  `${SHARED}reviewer`,
  `${SHARED}qa`,
];
const SEARCH_REVIEW = "iki/proteomics.search_review";
const SEARCH_RESULT = "iki/proteomics.ProteomicsResult";
const REGULATED_STEPS = {
  steps: [
    { state: "submitted", label: "Submitted", slots: ["analyst"] },
    { state: "reviewed", label: "Independently reviewed", slots: ["reviewer"] },
    { state: "released", label: "QA released", slots: ["qa"] },
  ],
  apart: [
    ["submitted", "reviewed"],
    ["submitted", "released"],
    ["reviewed", "released"],
  ],
};

/** A plugin's starter for core's result review (ADR 0303), as `GET /starters` lists it. */
function procedureStarter(more: Partial<Schemas["StarterOut"]> = {}): Schemas["StarterOut"] {
  const slot = (id: string, label: string, role: string, minimum: "viewer" | "editor") => ({
    id,
    label,
    description: "",
    role,
    starter_role: role,
    minimum_project_role: minimum,
  });
  return {
    id: SEARCH_REVIEW,
    version: "1.0.0",
    label: "Proteomics search results",
    description: "Choose how newly imported search results are reviewed, and who signs them.",
    governs: "proteomics results",
    procedure: "iki/core.result_review@1",
    suggested: "research",
    flows: [
      {
        id: "research",
        label: "Research",
        result_type: SEARCH_RESULT,
        states: ["recorded", "signed_off"],
        required_roles: [LAB_REVIEWER],
        independent_roles: [],
        summary: "One reviewer, who didn’t make or edit it, signs it off.",
        steps: [{ state: "signed_off", label: "Signed off", slots: ["reviewer"] }],
        apart: [],
      },
      {
        id: "regulated_qc",
        label: "Regulated QC",
        result_type: SEARCH_RESULT,
        states: ["recorded", "submitted", "reviewed", "released"],
        required_roles: [LAB_ANALYST, LAB_REVIEWER, LAB_QA],
        independent_roles: [LAB_ANALYST, LAB_REVIEWER, LAB_QA],
        summary: "Submitted, independently reviewed and released by QA.",
        ...REGULATED_STEPS,
      },
    ],
    roles: [
      { id: LAB_ANALYST, label: "Analyst", minimum_project_role: "editor" },
      { id: LAB_REVIEWER, label: "Reviewer", minimum_project_role: "viewer" },
      { id: LAB_QA, label: "Sample and result QA", minimum_project_role: "viewer" },
    ],
    slots: [
      slot("analyst", "Analyst", LAB_ANALYST, "editor"),
      slot("reviewer", "Reviewer", LAB_REVIEWER, "viewer"),
      slot("qa", "QA", LAB_QA, "viewer"),
    ],
    types: [SEARCH_RESULT],
    applied: null,
    chosen: null,
    default: null,
    ...more,
  };
}

function onStarters(
  found: Schemas["StarterOut"] = procedureStarter(),
  service: Schemas["ProjectOut"] = SERVICE,
  members: Member[] = MEMBERS,
): void {
  signedIn();
  answer("GET /api/v1/projects", ({ query }: { query: URLSearchParams }) =>
    page(!query.has("slug") || query.get("slug") === service.slug ? [service] : []),
  );
  answer("GET /api/v1/starters", page([found]));
  answer(`GET /api/v1/projects/${service.id}/members`, page(members));
  answer(
    "GET /api/v1/lab-roles",
    page(
      Object.entries({ ...fixtures.roles, [REVIEWER]: "Assay reviewer" }).map(([name, label]) => ({
        name,
        label,
        description: null,
        plugin: name.slice(0, name.indexOf(".")),
        uses: [],
      })),
    ),
  );
  // Its flows as the server compiles them for the type in this project (ADR 0306).
  answer(`GET /api/v1/entity-types/${SEARCH_RESULT}/flow`, withDefault(SEARCH_RESULT, "research"));
}

/** A plan as `POST …/preview` answers it: Research, for a project that isn't regulated. */
function starterPlan(more: Partial<Schemas["StarterSetupOut"]> = {}): Schemas["StarterSetupOut"] {
  return {
    starter: SEARCH_REVIEW,
    version: "1.0.0",
    project: SERVICE.id,
    procedure: "iki/core.result_review@1",
    flow: "research",
    result_type: SEARCH_RESULT,
    regulated_before: false,
    regulated_after: false,
    changed: true,
    role_assignments: {},
    slots: {},
    grants_to_add: {},
    plan: "a1".repeat(32),
    replaces: null,
    ...more,
  };
}

async function starterCard(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "Proteomics search results" });
}

describe("who can do what", () => {
  it("offers a lab role to people with a membership of their own and a high enough role", () => {
    expect(eligible(MEMBERS, "editor").map((m) => m.id)).toEqual(["m1", "m2", "m4"]);
    expect(eligible(MEMBERS, "viewer").map((m) => m.id)).toEqual(["m1", "m2", "m3", "m4"]);
  });

  it("draws Record only as a result that stays recorded, with no one to sign", () => {
    const review = flowOf("iki/proteomics.ProteomicsResult").review;
    const recorded = review?.flows.find((f) => f.flow === "record_only")?.field;
    expect(recorded?.states.map((s) => s.name)).toEqual(["recorded"]);
    expect(recorded?.transitions).toEqual([]);
    expect(recorded?.states.flatMap((s) => s.signatures)).toEqual([]);
  });
});

describe("a plugin's starter", () => {
  it("lets a project record results without sign-off, naming no one", async () => {
    const found = procedureStarter();
    onStarters({
      ...found,
      flows: [
        ...found.flows,
        {
          id: "record_only",
          label: "Record only",
          result_type: SEARCH_RESULT,
          states: ["recorded"],
          required_roles: [],
          independent_roles: [],
          summary:
            "The search result is kept as evidence, as it was imported, and no one signs it.",
          steps: [],
          apart: [],
        },
      ],
    });
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    const flows = within(card).getByRole("group", { name: "Review flow" });
    await user.click(within(flows).getByRole("radio", { name: /^Record only: .*no one signs it/ }));
    expect(stateNames(await within(card).findByRole("list", { name: "Review’s states" }))).toEqual([
      "Recorded",
    ]);
    expect(within(card).getByText(/No one signs in Record only/)).toBeInTheDocument();
    expect(within(card).queryByRole("group", { name: /^Members who hold/ })).toBeNull();
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, {
      starter: SEARCH_REVIEW,
      version: "1.0.0",
      project: SERVICE.id,
      flow: "record_only",
      result_type: SEARCH_RESULT,
      procedure: "iki/core.result_review@1",
      regulated_before: false,
      regulated_after: false,
      changed: true,
      role_assignments: {},
      slots: {},
      grants_to_add: {},
      plan: "b2".repeat(32),
      replaces: null,
    });
    const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    await within(card).findByRole("status", { name: "What applying will do" });
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/preview`)[0]?.body).toMatchObject({
      flow: "record_only",
      role_assignments: {},
    });
    // With no reason to give, Apply, below the plan, is brought into view.
    const apply = within(card).getByRole("button", { name: "Apply" });
    await waitFor(() => {
      expect(scrolled).toHaveBeenCalledWith({ block: "nearest" });
    });
    expect(scrolled.mock.contexts.at(-1)).toBe(apply.parentElement);
    scrolled.mockRestore();
  });

  it("draws its card once what it shows is read, so nothing moves under the pointer", async () => {
    onStarters();
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => {
      release = done;
    });
    answer(`GET /api/v1/entity-types/${SEARCH_RESULT}/flow`, async () => {
      await held;
      return withDefault(SEARCH_RESULT, "research");
    });
    await renderApp("/projects/assay-core/settings/starters/");
    // The starter and its members are read, its flow isn't yet: no card, rather than one
    // whose diagram arrives later and pushes its parts down.
    await waitFor(() => {
      expect(calls("GET", `/api/v1/entity-types/${SEARCH_RESULT}/flow`)).toHaveLength(1);
    });
    expect(screen.getByText("Loading starters")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Proteomics search results" })).toBeNull();
    release();
    const card = await starterCard();
    // Drawn whole: its flow, and the members who can play its parts.
    expect(within(card).getByRole("list", { name: "Review’s states" })).toBeInTheDocument();
    expect(within(card).queryByText("Loading its flow")).toBeNull();
    expect(within(card).queryByText("Loading members")).toBeNull();
    expect(
      within(card).getAllByRole("group", { name: /^Members who hold/ }).length,
    ).toBeGreaterThan(0);
  });

  it("needs someone for every step, with the steps the procedure keeps apart signed apart", () => {
    const roles = { analyst: LAB_ANALYST, reviewer: LAB_REVIEWER, qa: LAB_QA };
    const three = { [LAB_ANALYST]: ["a"], [LAB_REVIEWER]: ["b"], [LAB_QA]: ["c"] };
    expect(canStaff(REGULATED_STEPS, roles, three)).toBe(true);
    // One person can't submit, review and release.
    expect(canStaff(REGULATED_STEPS, roles, { ...three, [LAB_QA]: ["a"] })).toBe(false);
    // Two holders of a role leave room: b reviews, so QA can be c.
    expect(canStaff(REGULATED_STEPS, roles, { ...three, [LAB_QA]: ["a", "c"] })).toBe(true);
    // Steps nothing keeps apart may be one person's.
    expect(
      canStaff({ ...REGULATED_STEPS, apart: [] }, roles, {
        [LAB_ANALYST]: ["a"],
        [LAB_REVIEWER]: ["a"],
        [LAB_QA]: ["a"],
      }),
    ).toBe(true);
    // Two slots one role plays: its holders must be enough for both.
    const one = { analyst: LAB_ANALYST, reviewer: LAB_ANALYST, qa: LAB_QA };
    expect(canStaff(REGULATED_STEPS, one, { [LAB_ANALYST]: ["a"], [LAB_QA]: ["c"] })).toBe(false);
    expect(canStaff(REGULATED_STEPS, one, { [LAB_ANALYST]: ["a", "b"], [LAB_QA]: ["c"] })).toBe(
      true,
    );
  });

  it("starts from the deployment's default, checks the signers, and binds a part to another role", async () => {
    onStarters(
      procedureStarter({
        default: {
          procedure: "iki/core.result_review@1",
          flow: "research",
          version: "1.0.0",
          slots: { analyst: LAB_ANALYST, reviewer: LAB_REVIEWER, qa: LAB_QA },
          chosen_by: "Rosalind Franklin",
          chosen_at: "2026-11-20T10:00:00Z",
          reason: "SOP-QA-014 v3 covers discovery proteomics.",
        },
      }),
    );
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    expect(within(card).getByText("Deployment default: Research")).toBeInTheDocument();
    expect(stateNames(await within(card).findByRole("list", { name: "Review’s states" }))).toEqual([
      "Recorded",
      "Signed off",
    ]);
    const drawn = sent.find((c) => c.path === `/api/v1/entity-types/${SEARCH_RESULT}/flow`);
    expect(drawn?.query.get("project")).toBe(SERVICE.id);
    expect(card).toHaveTextContent(
      "Until Assay Core chooses, new proteomics results follow the deployment’s default",
    );
    const flows = within(card).getByRole("group", { name: "Review flow" });
    expect(within(flows).getByRole("radio", { name: /^Research \(suggested\)/ })).toBeChecked();
    await user.click(within(flows).getByRole("radio", { name: /^Regulated QC/ }));
    expect(stateNames(within(card).getByRole("list", { name: "Review’s states" }))).toEqual([
      "Recorded",
      "Submitted",
      "Independently reviewed",
      "QA released",
    ]);

    const analyst = within(card).getByRole("group", { name: "Members who hold Analyst" });
    const reviewer = within(card).getByRole("group", { name: "Members who hold Reviewer" });
    const qa = within(card).getByRole("group", { name: "Members who hold Sample and result QA" });
    await user.click(within(analyst).getByRole("checkbox", { name: "Barbara McClintock" }));
    await user.click(within(reviewer).getByRole("checkbox", { name: "Barbara McClintock" }));
    await user.click(within(qa).getByRole("checkbox", { name: "Barbara McClintock" }));
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    expect(within(card).getByRole("alert")).toHaveTextContent(
      "Choose enough different people that each step’s signer can be someone other",
    );
    expect(calls("POST")).toHaveLength(0);

    // The lab's own reviewers play Reviewer here.
    await user.selectOptions(
      within(card).getByRole("combobox", { name: "Lab role that plays Reviewer" }),
      "Assay reviewer",
    );
    const assayReviewers = within(card).getByRole("group", {
      name: "Members who hold Assay reviewer",
    });
    await user.click(within(assayReviewers).getByRole("checkbox", { name: "Carl Woese" }));
    await user.click(within(qa).getByRole("checkbox", { name: "Barbara McClintock" }));
    await user.click(within(qa).getByRole("checkbox", { name: "Dorothy Hodgkin" }));
    const plan = {
      starter: SEARCH_REVIEW,
      version: "1.0.0",
      project: SERVICE.id,
      flow: "regulated_qc",
      result_type: SEARCH_RESULT,
      procedure: "iki/core.result_review@1",
      regulated_before: false,
      regulated_after: true,
      changed: true,
      role_assignments: {},
      slots: { analyst: LAB_ANALYST, reviewer: REVIEWER, qa: LAB_QA },
      grants_to_add: { [LAB_ANALYST]: ["m2"], [REVIEWER]: ["m3"], [LAB_QA]: ["m4"] },
      plan: "b2".repeat(32),
      replaces: {
        source: "deployment" as const,
        type: SEARCH_RESULT,
        choice_id: "00000000-0000-7000-8000-0000000000c1",
        procedure: "iki/core.result_review@1",
        flow: "research",
        slots: { analyst: LAB_ANALYST, reviewer: LAB_REVIEWER, qa: LAB_QA },
        slot_labels: { analyst: "Analyst", reviewer: "Reviewer", qa: "QA" },
        type_label: "Proteomics result",
        starter: `${SEARCH_REVIEW}@1.0.0`,
      },
    };
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, plan);
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    const preview = await within(card).findByRole("status", { name: "What applying will do" });
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/preview`)[0]?.body).toEqual({
      project: SERVICE.id,
      version: "1.0.0",
      flow: "regulated_qc",
      role_assignments: { [LAB_ANALYST]: ["m2"], [REVIEWER]: ["m3"], [LAB_QA]: ["m4"] },
      slots: { reviewer: REVIEWER },
    });
    expect(
      within(preview)
        .getAllByRole("listitem")
        .slice(0, 2)
        .map((i) => i.textContent),
    ).toEqual([
      "New proteomics results follow the Regulated QC flow.",
      "Assay Core becomes regulated: every correction needs a reason from then on.",
    ]);
    // What it replaces, inherited from the deployment, so nothing changes unseen.
    expect(preview).toHaveTextContent("It replaces what new proteomics results follow now:");
    const replaced = Object.fromEntries(
      within(preview)
        .getAllByRole("term")
        .map((term) => [term.textContent, term.nextElementSibling?.textContent]),
    );
    expect(replaced).toEqual({
      "Chosen in": "The deployment’s defaults",
      "For type": "Proteomics result",
      Procedure: "iki/core.result_review@1",
      Flow: "Research",
      "Who plays each part": "Analyst: Analyst, Reviewer: Reviewer, QA: Sample and result QA",
      "Set by": "This starter, version 1.0.0",
    });
  });

  it("previews what applying changes, then applies the plan previewed", async () => {
    const ada = person(ADA.id, "Ada Lovelace", "editor", [LAB_ANALYST]);
    onStarters(procedureStarter(), SERVICE, [ada, BARBARA, CARL, DOROTHY, AGENT, LEFT, TEAM_GRANT]);
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    expect(within(card).getByText("Not applied here")).toBeInTheDocument();
    await user.click(within(card).getByRole("radio", { name: /^Regulated QC/ }));

    // An analyst is an Editor or more, with their own membership; whoever holds a role
    // already is chosen for it.
    const analysts = within(card).getByRole("group", { name: "Members who hold Analyst" });
    expect(
      within(analysts)
        .getAllByRole("checkbox")
        .map((c) => c.closest(".choice")?.querySelector("label")?.textContent),
    ).toEqual(["Ada Lovelace", "Barbara McClintock", "Dorothy Hodgkin"]);
    expect(
      within(analysts).getByRole("checkbox", {
        name: "Ada Lovelace",
        description: /holds Analyst already/,
      }),
    ).toBeChecked();
    const reviewers = within(card).getByRole("group", { name: "Members who hold Reviewer" });
    await user.click(within(reviewers).getByRole("checkbox", { name: "Carl Woese" }));
    const qa = within(card).getByRole("group", { name: "Members who hold Sample and result QA" });
    await user.click(within(qa).getByRole("checkbox", { name: "Dorothy Hodgkin" }));
    const plan = {
      starter: SEARCH_REVIEW,
      version: "1.0.0",
      project: SERVICE.id,
      flow: "regulated_qc",
      result_type: SEARCH_RESULT,
      procedure: "iki/core.result_review@1",
      regulated_before: false,
      regulated_after: true,
      changed: true,
      role_assignments: {},
      slots: {},
      grants_to_add: { [LAB_REVIEWER]: ["m3"], [LAB_QA]: ["m4"] },
      plan: "a1".repeat(32),
      replaces: null,
    };
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, plan);
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    const preview = await within(card).findByRole("status", { name: "What applying will do" });
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/preview`)[0]?.body).toEqual({
      project: SERVICE.id,
      version: "1.0.0",
      flow: "regulated_qc",
      role_assignments: { [LAB_ANALYST]: ["m1"], [LAB_REVIEWER]: ["m3"], [LAB_QA]: ["m4"] },
      slots: {},
    });
    expect(
      within(preview)
        .getAllByRole("listitem")
        .map((i) => i.textContent),
    ).toEqual([
      "New proteomics results follow the Regulated QC flow.",
      "Assay Core becomes regulated: every correction needs a reason from then on.",
      "Carl Woese becomes Reviewer.",
      "Dorothy Hodgkin becomes Sample and result QA.",
    ]);
    expect(preview).not.toHaveTextContent("It replaces");
    // The reason it asks for is where focus goes next.
    await waitFor(() => {
      expect(
        within(card).getByRole("textbox", { name: "Reason for making it regulated" }),
      ).toHaveFocus();
    });

    // Making the project regulated needs the Admin's reason.
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/apply`, plan);
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    const why = within(card).getByRole("textbox", { name: "Reason for making it regulated" });
    await waitFor(() => {
      expect(why).toHaveFocus();
    });
    expect(why).toHaveAttribute("aria-invalid", "true");
    expect(why).toHaveAccessibleDescription(
      "Give a reason for making the project regulated. Applying makes Assay Core regulated, so every correction there needs a reason. Only an Org Admin can turn it off. Your reason is kept in the project’s history.",
    );
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/apply`)).toHaveLength(0);
    await user.type(why, "  SOP-QA-014: proteomics results are released by QA.  ");
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    expect(
      await screen.findByText("Applied Proteomics search results with the Regulated QC flow."),
    ).toBeInTheDocument();
    // It applies the plan previewed, as Iki identified it.
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/apply`)[0]?.body).toEqual({
      ...(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/preview`)[0]?.body as object),
      plan: plan.plan,
      reason: "SOP-QA-014: proteomics results are released by QA.",
    });
  });

  it("applies nothing that changed since its preview, and shows what applying does now", async () => {
    onStarters(procedureStarter({ applied: { version: "1.0.0", flow: "regulated_qc" } }));
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    await user.click(within(card).getByRole("radio", { name: /^Research/ }));
    const reviewers = within(card).getByRole("group", { name: "Members who hold Reviewer" });
    await user.click(within(reviewers).getByRole("checkbox", { name: "Carl Woese" }));
    const reviewed = {
      starter: SEARCH_REVIEW,
      version: "1.0.0",
      project: SERVICE.id,
      flow: "research",
      result_type: SEARCH_RESULT,
      procedure: "iki/core.result_review@1",
      regulated_before: false,
      regulated_after: false,
      changed: true,
      role_assignments: {},
      slots: {},
      grants_to_add: {},
      plan: "b2".repeat(32),
      replaces: null,
    };
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, reviewed);
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    const shown = await within(card).findByRole("status", { name: "What applying will do" });
    expect(
      within(shown)
        .getAllByRole("listitem")
        .map((i) => i.textContent),
    ).toEqual([
      "New proteomics results follow the Research flow.",
      "Assay Core isn’t regulated, and applying doesn’t change that.",
    ]);
    // Meanwhile another Admin revoked Carl Woese's reviewer grant: the switch now adds it back.
    const now = { ...reviewed, grants_to_add: { [LAB_REVIEWER]: ["m3"] }, plan: "c3".repeat(32) };
    answer(
      `POST /api/v1/starters/${SEARCH_REVIEW}/apply`,
      problem(
        409,
        "starter_plan_changed",
        "What applying does changed since it was previewed.",
        undefined,
        { plan: now },
      ),
    );
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    const note = await within(card).findByRole("alert");
    expect(note).toHaveTextContent("What applying does changed while you were looking at it.");
    expect(note).toHaveTextContent("Applying now also: Carl Woese becomes Reviewer.");
    expect(note).toHaveTextContent("If it’s still what you want, apply it.");
    const again = within(card).getByRole("status", { name: "What applying will do" });
    expect(
      within(again)
        .getAllByRole("listitem")
        .map((i) => i.textContent),
    ).toEqual([
      "New proteomics results follow the Research flow.",
      "Assay Core isn’t regulated, and applying doesn’t change that.",
      "Carl Woese becomes Reviewer.",
    ]);
    expect(screen.queryByText(/^Applied Proteomics/)).not.toBeInTheDocument();
    // Applying again applies what's shown now.
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/apply`, now);
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    expect(
      await screen.findByText("Applied Proteomics search results with the Research flow."),
    ).toBeInTheDocument();
    const plans = calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/apply`).map(
      (c) => (c.body as { plan: string }).plan,
    );
    expect(plans).toEqual([reviewed.plan, now.plan]);
    expect(within(card).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps who was previewed when the members are read again, and applies that", async () => {
    // Carl Woese holds Reviewer, so he's chosen for it without a click.
    const carl = person(CARL.id, "Carl Woese", "viewer", [LAB_REVIEWER]);
    onStarters(procedureStarter(), SERVICE, [ADA, carl]);
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    const reviewers = await within(card).findByRole("group", { name: "Members who hold Reviewer" });
    expect(within(reviewers).getByRole("checkbox", { name: "Carl Woese" })).toBeChecked();
    const reviewed = {
      starter: SEARCH_REVIEW,
      version: "1.0.0",
      project: SERVICE.id,
      flow: "research",
      result_type: SEARCH_RESULT,
      procedure: "iki/core.result_review@1",
      regulated_before: false,
      regulated_after: false,
      changed: true,
      role_assignments: { [LAB_REVIEWER]: [CARL.id] },
      slots: {},
      grants_to_add: {},
      plan: "f6".repeat(32),
      replaces: null,
    };
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, reviewed);
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    await within(card).findByRole("status", { name: "What applying will do" });

    // Another Admin revokes his grant, and the page reads its members again (as it does
    // when the tab is shown again or the network comes back): what was previewed stays.
    answer(`GET /api/v1/projects/${SERVICE.id}/members`, page([ADA, CARL]));
    await queryClient.refetchQueries({ queryKey: ["projects", SERVICE.id, "members"] });
    await waitFor(() => {
      expect(
        within(reviewers).getByRole("checkbox", { name: "Carl Woese", description: "Viewer" }),
      ).toBeChecked();
    });
    expect(within(card).getByRole("status", { name: "What applying will do" })).toBeInTheDocument();

    const now = {
      ...reviewed,
      grants_to_add: { [LAB_REVIEWER]: [CARL.id] },
      plan: "a7".repeat(32),
    };
    answer(
      `POST /api/v1/starters/${SEARCH_REVIEW}/apply`,
      problem(409, "starter_plan_changed", "What applying does changed.", undefined, { plan: now }),
    );
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    expect(await within(card).findByRole("alert")).toHaveTextContent(
      "Applying now also: Carl Woese becomes Reviewer.",
    );
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/apply`, now);
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    expect(
      await screen.findByText("Applied Proteomics search results with the Research flow."),
    ).toBeInTheDocument();
    const applied = calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/apply`).map((c) => c.body);
    expect(applied).toEqual([
      {
        ...(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/preview`)[0]?.body as object),
        plan: reviewed.plan,
      },
      {
        ...(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/preview`)[0]?.body as object),
        plan: now.plan,
      },
    ]);
  });

  it("asks again after any change to what was previewed, and shows what Iki refuses", async () => {
    onStarters(procedureStarter({ applied: { version: "1.0.0", flow: "research" } }));
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    // Switching flow says what happens to records already made.
    await user.click(within(card).getByRole("radio", { name: /^Regulated QC/ }));
    expect(within(card).getByRole("note")).toHaveTextContent(
      "New proteomics results will use the Regulated QC flow. Existing ones keep the procedure they were made under.",
    );
    const analysts = within(card).getByRole("group", { name: "Members who hold Analyst" });
    await user.click(within(analysts).getByRole("checkbox", { name: "Dorothy Hodgkin" }));
    const reviewers = within(card).getByRole("group", { name: "Members who hold Reviewer" });
    await user.click(within(reviewers).getByRole("checkbox", { name: "Carl Woese" }));
    const qa = within(card).getByRole("group", { name: "Members who hold Sample and result QA" });
    await user.click(within(qa).getByRole("checkbox", { name: "Barbara McClintock" }));
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, {
      starter: SEARCH_REVIEW,
      version: "1.0.0",
      project: SERVICE.id,
      flow: "regulated_qc",
      result_type: SEARCH_RESULT,
      procedure: "iki/core.result_review@1",
      regulated_before: false,
      regulated_after: true,
      changed: true,
      role_assignments: {},
      slots: {},
      grants_to_add: { [LAB_QA]: ["m2"] },
      plan: "d4".repeat(32),
      replaces: null,
    });
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    const preview = await within(card).findByRole("status", { name: "What applying will do" });
    expect(preview).toHaveTextContent("Barbara McClintock becomes Sample and result QA.");
    expect(within(card).getByRole("button", { name: "Apply" })).toBeInTheDocument();

    // A change to what was previewed needs another look before it's applied.
    await user.click(within(qa).getByRole("checkbox", { name: "Barbara McClintock" }));
    await user.click(within(qa).getByRole("checkbox", { name: "Ada Lovelace" }));
    expect(
      within(card).queryByRole("status", { name: "What applying will do" }),
    ).not.toBeInTheDocument();
    answer(
      `POST /api/v1/starters/${SEARCH_REVIEW}/preview`,
      problem(409, "refused", "Choose active people with a direct membership in the project."),
    );
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    expect(
      await within(card).findByText(
        "Choose active people with a direct membership in the project.",
      ),
    ).toBeInTheDocument();
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/apply`)).toHaveLength(0);
  });

  it("says in full why Iki refuses people who can't staff a flow, then sets up one they can", async () => {
    // A project of one: Dorothy records the results, so she can't also be Research's
    // independent reviewer, which Iki finds and says.
    const found = procedureStarter();
    const accepted = "Someone accepts the result as recorded, which locks it. No one signs it.";
    onStarters(
      {
        ...found,
        flows: [
          ...found.flows,
          {
            id: "accepted",
            label: "Accept without sign-off",
            result_type: SEARCH_RESULT,
            states: ["recorded", "accepted"],
            required_roles: [LAB_ANALYST, LAB_REVIEWER],
            independent_roles: [],
            summary: accepted,
            steps: [{ state: "accepted", label: "Accepted", slots: ["analyst", "reviewer"] }],
            apart: [],
          },
        ],
      },
      SERVICE,
      [DOROTHY],
    );
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    const reviewers = within(card).getByRole("group", { name: "Members who hold Reviewer" });
    await user.click(within(reviewers).getByRole("checkbox", { name: "Dorothy Hodgkin" }));
    const refused =
      "In Research, whoever signs as Reviewer must be someone other than the person who records the work. Choose someone else for Reviewer, or add another project member with Editor access to record the work. If one person does the work, choose Accept without sign-off.";
    answer(
      `POST /api/v1/starters/${SEARCH_REVIEW}/preview`,
      problem(409, "refused", refused, [{ pointer: "#/role_assignments", detail: refused }]),
    );
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    // Its pointer is the setup's role assignments as a whole, so no field is highlighted:
    // the alert says what Iki said.
    expect(await within(card).findByRole("alert")).toHaveTextContent(refused);
    expect(within(card).queryByText("Check the highlighted fields.")).toBeNull();
    expect(
      within(card).queryByRole("status", { name: "What applying will do" }),
    ).not.toBeInTheDocument();

    // Accept without sign-off, described as the plugin describes it, asks for whoever may
    // accept a result: one person can.
    await user.click(
      within(card).getByRole("radio", {
        name: /^Accept without sign-off/,
      }),
    );
    const analysts = within(card).getByRole("group", { name: "Members who hold Analyst" });
    await user.click(within(analysts).getByRole("checkbox", { name: "Dorothy Hodgkin" }));
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, {
      starter: SEARCH_REVIEW,
      version: "1.0.0",
      project: SERVICE.id,
      flow: "accepted",
      result_type: SEARCH_RESULT,
      procedure: "iki/core.result_review@1",
      regulated_before: false,
      regulated_after: false,
      changed: true,
      role_assignments: {},
      slots: {},
      grants_to_add: { [LAB_ANALYST]: ["m4"], [LAB_REVIEWER]: ["m4"] },
      plan: "e5".repeat(32),
      replaces: null,
    });
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    const plan = await within(card).findByRole("status", { name: "What applying will do" });
    expect(plan).toHaveTextContent(
      "New proteomics results follow the Accept without sign-off flow.",
    );
    expect(within(card).queryByRole("alert")).toBeNull();
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/preview`).at(-1)?.body).toMatchObject({
      flow: "accepted",
      role_assignments: { [LAB_ANALYST]: ["m4"], [LAB_REVIEWER]: ["m4"] },
    });
  });

  it("shows an already applied configuration and prevents a redundant apply", async () => {
    onStarters(procedureStarter({ applied: { version: "1.0.0", flow: "research" } }), SERVICE, [
      ADA,
      person(CARL.id, "Carl Woese", "viewer", [LAB_REVIEWER]),
    ]);
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    const reviewers = await within(card).findByRole("group", { name: "Members who hold Reviewer" });
    expect(within(reviewers).getByRole("checkbox", { name: "Carl Woese" })).toBeChecked();
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, {
      starter: SEARCH_REVIEW,
      version: "1.0.0",
      project: SERVICE.id,
      flow: "research",
      result_type: SEARCH_RESULT,
      procedure: "iki/core.result_review@1",
      regulated_before: false,
      regulated_after: false,
      changed: false,
      role_assignments: { [LAB_REVIEWER]: [CARL.id] },
      slots: {},
      grants_to_add: {},
      plan: "e5".repeat(32),
      replaces: null,
    });
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/preview`)[0]?.body).toMatchObject({
      role_assignments: { [LAB_REVIEWER]: [CARL.id] },
    });
    const plan = await within(card).findByRole("status", { name: "What applying will do" });
    expect(plan).toHaveTextContent("This starter is already configured with these choices.");
    const apply = within(card).getByRole("button", { name: "Apply" });
    expect(apply).toHaveAttribute("aria-disabled", "true");
    await user.click(apply);
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/apply`)).toHaveLength(0);
  });

  it("draws each of the procedure's flows and asks only for the parts the flow chosen has", async () => {
    // Notebook entry review's own procedure (ADR 0301), with a part for each of its signers.
    const NOTEBOOK = "iki/core.NotebookEntry";
    const flow = (
      id: string,
      label: string,
      steps: Schemas["StarterFlowOut"]["steps"],
      apart: string[][] = [],
    ): Schemas["StarterFlowOut"] => ({
      id,
      label,
      result_type: NOTEBOOK,
      states: ["recorded", ...steps.map((s) => s.state)],
      required_roles: [],
      independent_roles: [],
      summary: `${label}, in a sentence.`,
      steps,
      apart,
    });
    const slot = (id: string, label: string, role: string, minimum: "viewer" | "editor") => ({
      id,
      label,
      description: "",
      role,
      starter_role: role,
      minimum_project_role: minimum,
    });
    onStarters({
      ...procedureStarter(),
      id: "iki/core.notebook_review",
      label: "Notebook entry review",
      description: "Choose how new notebook entries are signed in this project.",
      governs: NOTEBOOK,
      procedure: "iki/core.notebook_review@5",
      suggested: "research",
      flows: [
        flow("author_signed", "Author sign-off", [
          { state: "signed", label: "Signed by author", slots: ["author"] },
        ]),
        flow("research", "Research", [
          { state: "witnessed", label: "Witnessed", slots: ["reviewer"] },
        ]),
        flow(
          "regulated_qc",
          "Regulated QC",
          [
            { state: "submitted", label: "Submitted", slots: ["author"] },
            { state: "reviewed", label: "Independently reviewed", slots: ["reviewer"] },
            { state: "released", label: "QA released", slots: ["qa"] },
          ],
          REGULATED_STEPS.apart,
        ),
      ],
      roles: [],
      slots: [
        slot("author", "Author", "iki/core.notebook_author", "editor"),
        slot("reviewer", "Reviewer", "iki/core.notebook_reviewer", "viewer"),
        slot("qa", "QA", "iki/core.notebook_qa", "viewer"),
      ],
      types: [NOTEBOOK],
    });
    answer(`GET /api/v1/entity-types/${NOTEBOOK}/flow`, withDefault(NOTEBOOK, "research"));
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await screen.findByRole("region", { name: "Notebook entry review" });
    const flows = within(card).getByRole("group", { name: "Review flow" });
    expect(within(flows).getByRole("radio", { name: /^Research \(suggested\)/ })).toBeChecked();
    expect(stateNames(await within(card).findByRole("list", { name: "Review’s states" }))).toEqual([
      "Draft",
      "Witnessed",
    ]);
    // Only a witness is asked for.
    const parts = () =>
      Array.from(card.querySelectorAll("fieldset.starter-slot > legend")).map((l) => l.textContent);
    expect(parts()).toEqual(["Reviewer"]);

    await user.click(within(flows).getByRole("radio", { name: /^Author sign-off/ }));
    expect(stateNames(within(card).getByRole("list", { name: "Review’s states" }))).toEqual([
      "Draft",
      "Signed by author",
    ]);
    expect(parts()).toEqual(["Author"]);
    expect(
      within(card).getByRole("group", { name: "Members who hold Notebook author" }),
    ).toBeVisible();

    await user.click(within(flows).getByRole("radio", { name: /^Regulated QC/ }));
    expect(stateNames(within(card).getByRole("list", { name: "Review’s states" }))).toEqual([
      "Draft",
      "Submitted",
      "Independently reviewed",
      "QA released",
    ]);
    expect(parts()).toEqual(["Author", "Reviewer", "QA"]);
  });

  it("shows its members what's installed and applied, without the controls", async () => {
    const member = {
      ...SERVICE,
      my_role: "viewer" as const,
      can: { ...SERVICE.can, manage: false, edit: false },
    };
    onStarters(procedureStarter({ applied: { version: "1.0.0", flow: "research" } }), member);
    await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    expect(within(card).getByText("Applied: Research, version 1.0.0")).toBeInTheDocument();
    expect(
      within(card).getByText("Only the project’s Admins set it up. These are its review flows."),
    ).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Preview" })).not.toBeInTheDocument();
    // Each flow, as the server compiles it for the type in this project.
    await waitFor(() => {
      expect(
        within(card)
          .getAllByRole("list", { name: "Review’s states" })
          .map((list) => stateNames(list)),
      ).toEqual([
        ["Recorded", "Signed off"],
        ["Recorded", "Submitted", "Independently reviewed", "QA released"],
      ]);
    });
    const drawn = sent.find((c) => c.path === `/api/v1/entity-types/${SEARCH_RESULT}/flow`);
    expect(drawn?.query.get("project")).toBe(SERVICE.id);
    expect(within(card).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(within(card).queryByRole("radio")).not.toBeInTheDocument();
  });

  it("asks for a reason again on the plan Iki has now, and never applies the one reviewed", async () => {
    onStarters();
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    await user.click(within(card).getByRole("radio", { name: /^Regulated QC/ }));
    const analysts = within(card).getByRole("group", { name: "Members who hold Analyst" });
    await user.click(within(analysts).getByRole("checkbox", { name: "Ada Lovelace" }));
    const reviewers = within(card).getByRole("group", { name: "Members who hold Reviewer" });
    await user.click(within(reviewers).getByRole("checkbox", { name: "Carl Woese" }));
    const qa = within(card).getByRole("group", { name: "Members who hold Sample and result QA" });
    await user.click(within(qa).getByRole("checkbox", { name: "Dorothy Hodgkin" }));
    const reviewed = starterPlan({
      flow: "regulated_qc",
      regulated_after: true,
      plan: "e5".repeat(32),
    });
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/preview`, reviewed);
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    await within(card).findByRole("status", { name: "What applying will do" });

    // Iki refuses a reason it can't keep, at the reason.
    const why = within(card).getByRole("textbox", { name: "Reason for making it regulated" });
    await user.type(why, "QA release is required for this assay.");
    const refused = "Give a reason for this change in 2,000 characters or fewer.";
    answer(
      `POST /api/v1/starters/${SEARCH_REVIEW}/apply`,
      problem(409, "refused", refused, [{ pointer: "#/reason", detail: refused }]),
    );
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    await waitFor(() => {
      expect(why).toHaveAttribute("aria-invalid", "true");
    });
    expect(why).toHaveAccessibleDescription(new RegExp(`^${refused}`));
    expect(within(card).queryByText("Check the highlighted fields.")).not.toBeInTheDocument();

    // Meanwhile another Admin made the project regulated, and chose a procedure for the
    // type directly: Iki applies nothing, and the page shows what applying does now.
    const now = starterPlan({
      flow: "regulated_qc",
      regulated_before: true,
      regulated_after: true,
      plan: "f7".repeat(32),
      replaces: {
        source: "project",
        type: SEARCH_RESULT,
        choice_id: "00000000-0000-7000-8000-0000000000c2",
        procedure: "iki/core.result_review@1",
        flow: "research",
        slots: {},
        slot_labels: {},
        type_label: "Proteomics result",
        starter: null,
      },
    });
    answer(
      `POST /api/v1/starters/${SEARCH_REVIEW}/apply`,
      problem(409, "starter_plan_changed", "What applying does changed.", undefined, { plan: now }),
    );
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    const note = await within(card).findByRole("alert");
    expect(note).toHaveTextContent("Someone else made the project regulated already.");
    expect(note).toHaveTextContent("What applying replaces changed: check it below.");
    const plan = within(card).getByRole("status", { name: "What applying will do" });
    expect(plan).toHaveTextContent("Assay Core stays regulated: every correction needs a reason.");
    const replaced = Object.fromEntries(
      within(plan)
        .getAllByRole("term")
        .map((term) => [term.textContent, term.nextElementSibling?.textContent]),
    );
    expect(replaced).toEqual({
      "Chosen in": "Assay Core",
      "For type": "Proteomics result",
      Procedure: "iki/core.result_review@1",
      Flow: "Research",
      "Who plays each part": "The procedure’s own lab roles",
      "Set by": "Chosen directly, not by a starter",
    });
    // It's regulated already, so applying needs no reason now.
    expect(
      within(card).queryByRole("textbox", { name: "Reason for making it regulated" }),
    ).not.toBeInTheDocument();
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/apply`, now);
    await user.click(within(card).getByRole("button", { name: "Apply" }));
    expect(
      await screen.findByText("Applied Proteomics search results with the Regulated QC flow."),
    ).toBeInTheDocument();
    const applied = calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/apply`).map(
      (c) => c.body as { plan: string; reason: string },
    );
    expect(applied.map((b) => [b.plan, b.reason])).toEqual([
      [reviewed.plan, "QA release is required for this assay."],
      [reviewed.plan, "QA release is required for this assay."],
      [now.plan, undefined],
    ]);
  });

  it("keeps a regulated project regulated with Research, and shows an inherited choice it replaces", async () => {
    onStarters(procedureStarter(), { ...SERVICE, regulated: true });
    const { user } = await renderApp("/projects/assay-core/settings/starters/");
    const card = await starterCard();
    const reviewers = within(card).getByRole("group", { name: "Members who hold Reviewer" });
    await user.click(within(reviewers).getByRole("checkbox", { name: "Carl Woese" }));
    answer(
      `POST /api/v1/starters/${SEARCH_REVIEW}/preview`,
      starterPlan({
        regulated_before: true,
        regulated_after: true,
        replaces: {
          source: "project",
          type: "iki/core.Result",
          choice_id: "00000000-0000-7000-8000-0000000000c3",
          procedure: "app/assay_core.result_1a2b3c4d@3",
          flow: "approve",
          slots: { approver: LAB_QA },
          slot_labels: { approver: "Approver" },
          type_label: "Result",
          starter: "acme/assay_core.results@2.1.0",
        },
      }),
    );
    await user.click(within(card).getByRole("button", { name: "Preview" }));
    const plan = await within(card).findByRole("status", { name: "What applying will do" });
    expect(
      within(plan)
        .getAllByRole("listitem")
        .map((i) => i.textContent),
    ).toEqual([
      "New proteomics results follow the Research flow.",
      "Assay Core stays regulated: every correction needs a reason.",
    ]);
    const replaced = Object.fromEntries(
      within(plan)
        .getAllByRole("term")
        .map((term) => [term.textContent, term.nextElementSibling?.textContent]),
    );
    expect(replaced).toEqual({
      "Chosen in": "Assay Core",
      "For type": "Result, which proteomics results inherit it from",
      Procedure: "The review stages changed here, version 3",
      Flow: "approve",
      "Who plays each part": "Approver: Sample and result QA",
      "Set by": "acme/assay_core.results@2.1.0",
    });
    expect(
      within(card).queryByRole("textbox", { name: "Reason for making it regulated" }),
    ).not.toBeInTheDocument();
  });

  it("is linked from the project's settings, with what's applied", async () => {
    onStarters(procedureStarter({ applied: { version: "1.0.0", flow: "regulated_qc" } }));
    const { user } = await renderApp("/projects/assay-core/settings/");
    const list = await screen.findByRole("list", { name: "Starters" });
    expect(within(list).getByText("Applied: Regulated QC")).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Set it up from a starter" }));
    expect(await starterCard()).toBeInTheDocument();
  });
});
describe("Admin → Review procedures", () => {
  it("sets a deployment default only with a reason, and clears it with one", async () => {
    signedIn({ can: { ...ME.can, manage_org: true } });
    answer("GET /api/v1/starters", page([procedureStarter()]));
    answer(`GET /api/v1/entity-types/${SEARCH_RESULT}/flow`, flowOf(SEARCH_RESULT));
    const set: Schemas["StarterDefaultOut"] = {
      starter: SEARCH_REVIEW,
      default: {
        procedure: "iki/core.result_review@1",
        flow: "regulated_qc",
        version: "1.0.0",
        slots: { analyst: LAB_ANALYST, reviewer: LAB_REVIEWER, qa: LAB_QA },
        chosen_by: "Rosalind Franklin",
        chosen_at: "2026-11-27T10:00:00Z",
        reason: "SOP-QA-014 v3: proteomics results are released by QA.",
      },
    };
    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/default`, set);
    const { user } = await renderApp("/admin/review-procedures/");
    const card = await starterCard();
    expect(within(card).getByText("No default")).toBeInTheDocument();
    expect(card).toHaveTextContent(
      "Projects that haven’t chosen can’t create proteomics results until they do.",
    );
    await user.click(within(card).getByRole("radio", { name: /^Regulated QC/ }));
    await user.click(within(card).getByRole("button", { name: "Set as the default" }));
    expect(within(card).getByText(/Say why: a deployment’s default/)).toBeInTheDocument();
    expect(calls("POST")).toHaveLength(0);

    answer("GET /api/v1/starters", page([procedureStarter({ default: set.default })]));
    await user.type(
      within(card).getByRole("textbox", { name: /Reason/ }),
      "SOP-QA-014 v3: proteomics results are released by QA.",
    );
    await user.click(within(card).getByRole("button", { name: "Set as the default" }));
    expect(
      await screen.findByText(
        "New proteomics results default to Regulated QC where a project hasn’t chosen.",
      ),
    ).toBeVisible();
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/default`)[0]?.body).toEqual({
      version: "1.0.0",
      flow: "regulated_qc",
      slots: {},
      reason: "SOP-QA-014 v3: proteomics results are released by QA.",
    });
    expect(await within(card).findByText("Default: Regulated QC")).toBeInTheDocument();

    answer(`POST /api/v1/starters/${SEARCH_REVIEW}/default/clear`, {
      starter: SEARCH_REVIEW,
      default: null,
    });
    await user.click(within(card).getByRole("button", { name: "Clear the default" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Clear the default for proteomics results?",
    });
    expect(within(dialog).getByRole("button", { name: "Clear" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await user.type(within(dialog).getByRole("textbox", { name: /Reason/ }), "SOP retired.");
    await user.click(within(dialog).getByRole("button", { name: "Clear" }));
    expect(await screen.findByText("Cleared the default for proteomics results.")).toBeVisible();
    expect(calls("POST", `/api/v1/starters/${SEARCH_REVIEW}/default/clear`)[0]?.body).toEqual({
      reason: "SOP retired.",
    });
  });
});
