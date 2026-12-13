/**
 * A type's review stages, composed in the app (ADR 0370): reordering steps with buttons,
 * signing stages in parallel, each problem the server finds shown next to its step, the
 * flow previewed as the server draws it, and saving a version with its reason. Against a
 * fake API, with the plate assays' Regulated QC as the plugins serve it (flow-fixtures.json).
 */

import type { Schemas } from "@ikisci/sdk";
import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { queryClient } from "./api";
import fixtures from "./flow-fixtures.json";
import {
  addStep,
  joinWithNext,
  moveStep,
  problemsByPlace,
  regulatedWords,
  splitStage,
  type Composition,
  type CompositionDraft,
  type CompositionStep,
} from "./review-compositions";
import { createAppRouter } from "./router";
import { answer, calls, ME, page, problem, project, signedIn } from "./test-server";

const ATLAS = project();
const TYPE = "iki/plate_assays.AssayResult";
const ANALYST = "iki/lab_roles.analyst";
const REVIEWER = "iki/lab_roles.reviewer";
const QA = "iki/lab_roles.qa";
const CORE = "iki/core.result_review@1";
const PATH = `/api/v1/review-compositions/${TYPE}`;

function step(
  key: string,
  label: string,
  role: string,
  meaning: CompositionStep["stages"][number]["meaning"],
  apart: string[] = [],
): CompositionStep {
  return {
    key,
    label,
    stages: [{ label: "", role, meaning }],
    creator: key !== "submitted",
    editors: key !== "submitted",
    apart_from: apart,
    can_return: key !== "submitted",
  };
}

/** Core's Regulated QC as the editor reads it. */
const REGULATED: CompositionDraft = {
  label: "Regulated QC",
  summary: "",
  steps: [
    step("submitted", "Submitted", ANALYST, "authorship"),
    step("reviewed", "Independently reviewed", REVIEWER, "review", ["submitted"]),
    step("released", "QA released", QA, "approval", ["submitted", "reviewed"]),
  ],
};

function regulatedField(): Schemas["FlowFieldOut"] {
  const type = fixtures.types.find((t) => t.type === TYPE);
  const flow = type?.review?.flows.find((f) => f.flow === "regulated_qc");
  if (!flow?.field) throw new Error("no Regulated QC");
  return flow.field as unknown as Schemas["FlowFieldOut"];
}

const CURRENT: NonNullable<Composition["current"]> = {
  procedure: CORE,
  procedure_label: "Result review",
  version: 1,
  flow: "regulated_qc",
  flow_label: "Regulated QC",
  owner: "plugin",
  plugin: "iki/core",
  inherited: false,
  composed: null,
};

function composition(more: Partial<Composition> = {}): Composition {
  return {
    entity_type: TYPE,
    type_label: "Assay result",
    project: ATLAS.id,
    can_edit: true,
    why_not: null,
    regulated: true,
    open_label: "Recorded",
    current: CURRENT,
    draft: REGULATED,
    next_version: 1,
    versions: [],
    ...more,
  };
}

type Problem = Schemas["CompositionProblemOut"];

function onStages(
  found: Composition = composition(),
  check: (draft: CompositionDraft) => Problem[] = () => [],
): void {
  signedIn();
  answer("GET /api/v1/projects", ({ query }: { query: URLSearchParams }) =>
    page(!query.has("slug") || query.get("slug") === ATLAS.slug ? [ATLAS] : []),
  );
  answer(
    "GET /api/v1/lab-roles",
    page(
      Object.entries(fixtures.roles).map(([name, label]) => ({
        name,
        label,
        description: null,
        plugin: name.slice(0, name.indexOf(".")),
        uses: [],
      })),
    ),
  );
  answer(`GET ${PATH}`, found);
  answer(`POST ${PATH}/check`, ({ body }: { body: { draft: CompositionDraft } }) => {
    const problems = check(body.draft);
    return {
      problems,
      changes: problems.length ? [] : ["“Independently reviewed” is now signed in parallel."],
      field: problems.length ? null : regulatedField(),
    };
  });
  answer(`GET /api/v1/entity-types/${TYPE}/flow`, {
    ...fixtures.types.find((t) => t.type === TYPE),
  });
}

async function renderApp(path: string) {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await screen.findByRole("heading", { level: 1 });
  return { router, user: userEvent.setup() };
}

const STAGES = `/projects/${ATLAS.slug}/settings/review-stages/${TYPE}/`;

function lastDraft(): CompositionDraft {
  const checks = calls("POST", `${PATH}/check`);
  const last = checks[checks.length - 1];
  if (!last) throw new Error("not checked");
  return (last.body as { draft: CompositionDraft }).draft;
}

describe("editing steps", () => {
  it("moves a step before one it was kept apart from, and drops that", () => {
    const moved = moveStep(REGULATED.steps, 2, -1);
    expect(moved.map((s) => s.key)).toEqual(["submitted", "released", "reviewed"]);
    // QA's release can't be kept apart from a review signed after it.
    expect(moved[1]?.apart_from).toEqual(["submitted"]);
    expect(moved[2]?.apart_from).toEqual(["submitted"]);
    expect(moveStep(REGULATED.steps, 0, -1)).toEqual(REGULATED.steps);
  });

  it("signs a step in parallel with the next, and splits a stage off again", () => {
    const twoReviews = [
      ...REGULATED.steps.slice(0, 2),
      step("statistics", "Statistically reviewed", REVIEWER, "review", ["submitted"]),
      { ...REGULATED.steps[2], apart_from: ["submitted", "reviewed", "statistics"] },
    ] as CompositionStep[];
    const joined = joinWithNext(twoReviews, 1);
    expect(joined.map((s) => s.key)).toEqual(["submitted", "reviewed", "released"]);
    expect(joined[1]?.stages.map((s) => s.role)).toEqual([REVIEWER, REVIEWER]);
    // QA stays apart from both reviewers: the joined step's signers are both.
    expect(joined[2]?.apart_from).toEqual(["submitted", "reviewed"]);

    const split = splitStage(joined, 1, 1);
    expect(split.map((s) => s.stages.length)).toEqual([1, 1, 1, 1]);
    expect(split[2]?.apart_from).toEqual(["submitted", "reviewed"]);
  });

  it("puts each problem with its step and stage, or with the flow", () => {
    const placed = problemsByPlace([
      { code: "regulated-release", message: "QA last.", step: 2, stage: null },
      { code: "no-holders", message: "No one holds QA.", step: 2, stage: 0 },
      { code: "flow", message: "Name the flow.", step: null, stage: null },
    ]);
    expect(placed.flow.map((p) => p.code)).toEqual(["flow"]);
    expect(placed.step.get(2)?.map((p) => p.code)).toEqual(["regulated-release"]);
    expect(placed.stage.get("2.0")?.map((p) => p.code)).toEqual(["no-holders"]);
  });

  it("says a regulated flow ends in an independent approval, naming the step that does", () => {
    // Iki checks the approval and who it's independent of, not the role: a step added after
    // QA's release is the last step now, and the page says which.
    const added = addStep(REGULATED.steps, "iki/lab_roles.coordinator");
    const signOff = added.map((s, i) =>
      i === added.length - 1 ? { ...s, label: "Supervisor sign-off" } : s,
    );
    expect(regulatedWords({ draft: { ...REGULATED, steps: signOff } })).toBe(
      "It’s a regulated flow: its last step, “Supervisor sign-off”, is an approval by someone " +
        "other than whoever created, edited or signed the record before. Make it the step " +
        "that releases records, signed by the role that does, such as QA.",
    );
    expect(regulatedWords({ draft: null })).toMatch(/^It’s a regulated flow: its last step is/);
  });
});

describe("a type's review stages", () => {
  it("adds a parallel statistical review and saves it as version 1 with its reason", async () => {
    onStages();
    const { user } = await renderApp(STAGES);
    const steps = await screen.findByRole("region", { name: "Change the steps" });
    const review = within(steps).getByRole("listitem", { name: "Step 3 of 4" });
    await user.click(
      within(review).getByRole("button", {
        name: "Add a parallel stage to Independently reviewed",
      }),
    );
    expect(within(steps).getByText("Step 3 of 4: 2 stages in parallel")).toBeVisible();
    const second = within(review).getByRole("group", { name: "Stage 2 of 2" });
    await user.type(
      within(second).getByRole("textbox", { name: /Stage name/ }),
      "Statistical review",
    );
    await waitFor(() => {
      expect(lastDraft().steps[1]?.stages.map((s) => s.label)).toEqual(["", "Statistical review"]);
    });
    expect(lastDraft().steps[1]?.stages.map((s) => s.role)).toEqual([REVIEWER, REVIEWER]);
    expect(
      await within(steps).findByText("“Independently reviewed” is now signed in parallel."),
    ).toBeVisible();

    const saved = composition({
      current: {
        ...CURRENT,
        procedure: `app/project_${ATLAS.id.replaceAll("-", "")}.assay_result_1a2b3c4d@1`,
        owner: "app",
        plugin: null,
      },
      next_version: 2,
    });
    answer(`PUT ${PATH}`, saved);
    await user.click(within(steps).getByRole("button", { name: "Save version 1" }));
    // A controlled change needs its reason.
    expect(calls("PUT", PATH)).toHaveLength(0);
    const reason = within(steps).getByRole("textbox", { name: "Reason" });
    expect(reason).toHaveFocus();
    await user.type(reason, "SOP-QC-031 rev C adds a statistical review");
    await user.click(within(steps).getByRole("button", { name: "Save version 1" }));
    await waitFor(() => {
      expect(calls("PUT", PATH)).toHaveLength(1);
    });
    const body = calls("PUT", PATH)[0]?.body as Schemas["CompositionSaveIn"];
    expect(body.reason).toBe("SOP-QC-031 rev C adds a statistical review");
    expect(body.based_on).toBe(CORE);
    expect(body.draft.steps[1]?.stages).toHaveLength(2);
    expect(calls("PUT", PATH)[0]?.query.get("project")).toBe(ATLAS.id);
    expect(await screen.findByText(/Saved version 1\./)).toBeInTheDocument();
  });

  it("moves a step with its buttons, keeping focus on the one pressed", async () => {
    onStages();
    const { user } = await renderApp(STAGES);
    const steps = await screen.findByRole("region", { name: "Change the steps" });
    const up = within(steps).getByRole("button", { name: "Move up: QA released" });
    await user.click(up);
    const names = within(steps)
      .getAllByRole("textbox", { name: "Step name" })
      .map((i) => (i as HTMLInputElement).value);
    expect(names).toEqual(["Submitted", "QA released", "Independently reviewed"]);
    await waitFor(() => {
      expect(within(steps).getByRole("button", { name: "Move up: QA released" })).toHaveFocus();
    });
    expect(within(steps).getByRole("status")).toHaveTextContent(
      "Moved QA released to step 3 of 4.",
    );
    // The first step after Recorded can't move further up: said, and still focusable.
    expect(within(steps).getByRole("button", { name: "Move up: Submitted" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });

  it("shows each problem next to its step, and a refused save focuses it", async () => {
    const regulated: Problem = {
      code: "regulated-release",
      message:
        "This is a regulated flow, so its last step is an approval by someone other than whoever created, edited or signed the record before.",
      step: 1,
      stage: null,
    };
    onStages(composition(), (draft) => (draft.steps[2]?.key === "released" ? [] : [regulated]));
    const { user } = await renderApp(STAGES);
    const steps = await screen.findByRole("region", { name: "Change the steps" });
    await user.click(within(steps).getByRole("button", { name: "Move up: QA released" }));
    const moved = within(steps).getByRole("listitem", { name: "Step 3 of 4" });
    expect(await within(moved).findByText(regulated.message)).toBeVisible();
    const name = within(moved).getByRole("textbox", { name: "Step name" });
    expect(name).toHaveAttribute("aria-invalid", "true");
    expect(name).toHaveAccessibleDescription(regulated.message);
    expect(within(steps).getByText(/1 problem to fix before saving/)).toBeVisible();

    answer(
      `PUT ${PATH}`,
      problem(409, "review_composition_invalid", "Fix the problems below.", undefined, {
        problems: [regulated],
      }),
    );
    await user.type(within(steps).getByRole("textbox", { name: "Reason" }), "Trying QA first");
    await user.click(within(steps).getByRole("button", { name: "Save version 1" }));
    await waitFor(() => {
      expect(within(moved).getByRole("textbox", { name: "Step name" })).toHaveFocus();
    });
  });

  it("is read, not edited, by a member who isn't an Admin", async () => {
    onStages(
      composition({
        can_edit: false,
        why_not: "Only Kinase Atlas’s Admins change how its records are reviewed.",
        versions: [
          {
            version: 1,
            procedure: "app/project_x.assay_result_1a2b3c4d@1",
            flow: "regulated_qc",
            based_on: CORE,
            based_on_label: "Result review",
            composed_by: { id: ME.id, name: "Dorothy Hodgkin" },
            composed_at: "2026-11-30T17:00:00Z",
            reason: "SOP-QC-031 rev C",
            changes: ["Added the step “Statistically reviewed”."],
            imported_from: null,
          },
        ],
      }),
    );
    await renderApp(STAGES);
    const steps = await screen.findByRole("region", { name: "Steps" });
    expect(
      within(steps).getByText("Only Kinase Atlas’s Admins change how its records are reviewed."),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: /Save version/ })).toBeNull();
    const versions = screen.getByRole("region", { name: "Versions" });
    expect(within(versions).getByText("Added the step “Statistically reviewed”.")).toBeVisible();
    expect(within(versions).getByText(/Dorothy Hodgkin/)).toBeVisible();
    expect(calls("POST", `${PATH}/check`)).toHaveLength(0);
  });

  it("says which versions an import brought, and from where, apart from those saved here", async () => {
    const IMPORT = "00000000-0000-7000-8000-00000000b0a1";
    const version = {
      procedure: "app/project_x.assay_result_1a2b3c4d@1",
      flow: "regulated_qc",
      based_on: CORE,
      based_on_label: "Result review",
      composed_at: "2026-10-02T15:20:00Z",
      changes: [],
    };
    onStages(
      composition({
        versions: [
          {
            ...version,
            version: 2,
            composed_by: { id: ME.id, name: "Dorothy Hodgkin" },
            reason: "Add QA release for the GMP lots",
            imported_from: null,
          },
          {
            ...version,
            version: 1,
            composed_by: { id: "00000000-0000-7000-8000-0000000000c1", name: "Rosalind Franklin" },
            reason: "SOP-QC-031 rev B",
            imported_from: {
              deployment: "Boston Biofoundry",
              bundle_import: IMPORT,
              project_slug: ATLAS.slug,
            },
          },
        ],
      }),
    );
    await renderApp(STAGES);
    const versions = await screen.findByRole("region", { name: "Versions" });
    const [saved, imported] = within(versions).getAllByRole("listitem");
    expect(saved).not.toHaveTextContent(/Imported/);
    expect(imported).toHaveTextContent(
      "Imported from Boston Biofoundry (the import). Who saved it and when are as recorded there.",
    );
    expect(within(imported ?? versions).getByRole("link", { name: "the import" })).toHaveAttribute(
      "href",
      `/projects/${ATLAS.slug}/imports/${IMPORT}/`,
    );
  });

  it("names where an imported version came from to someone who can't open its import", async () => {
    onStages(
      composition({
        can_edit: false,
        why_not: "Only Kinase Atlas’s Admins change how its records are reviewed.",
        versions: [
          {
            version: 1,
            procedure: "app/project_x.assay_result_1a2b3c4d@1",
            flow: "regulated_qc",
            based_on: CORE,
            based_on_label: "Result review",
            composed_by: { id: ME.id, name: "Rosalind Franklin" },
            composed_at: "2026-10-02T15:20:00Z",
            reason: "SOP-QC-031 rev B",
            changes: [],
            imported_from: {
              deployment: "Boston Biofoundry",
              bundle_import: null,
              project_slug: null,
            },
          },
        ],
      }),
    );
    await renderApp(STAGES);
    const versions = await screen.findByRole("region", { name: "Versions" });
    expect(within(versions).getByText(/^Imported from Boston Biofoundry\./)).toBeVisible();
    expect(within(versions).queryByRole("link", { name: "the import" })).toBeNull();
  });
});
