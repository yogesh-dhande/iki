/**
 * A project's workflows, against a fake API: its workflow runs, and starting one
 * (ADR 0079).
 */

import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { entity, KINASE, renderApp, withTypes } from "./entity-fixtures";
import { ACTION, WEIGH_ACTION, WORKFLOW, workflowRun } from "./run-fixtures";
import { answer, calls, ME, page, project, signedIn } from "./test-server";
import type { Schemas } from "@ikisci/sdk";

const ON_MACHINES: Schemas["WorkflowOut"] = {
  ...WORKFLOW,
  name: "structure_prediction.predict_all",
  label: "Predict all",
  tiers: ["backend", "vm"],
};

const OFFLINE: Schemas["WorkflowOut"] = {
  ...WORKFLOW,
  name: "acme/weighing.relax_all",
  label: "Relax all",
  available: false,
  unavailable_reason: "Step `relax` can't run here. There are no backend workers.",
};

function onProject(can: Partial<Schemas["ProjectOut"]["can"]> = {}): void {
  withTypes();
  const atlas = project({ can: { ...KINASE.can, run: ["self_hosted", "backend"], ...can } });
  answer("GET /api/v1/projects", page([atlas]));
  answer("GET /api/v1/actions", page([WEIGH_ACTION]));
  answer("GET /api/v1/workflows", page([WORKFLOW, ON_MACHINES, OFFLINE]));
}

describe("a project's workflows", () => {
  it("lists its workflow runs, newest first", async () => {
    onProject();
    answer("GET /api/v1/workflow-runs", page([workflowRun({ reason: "Kinase panel" })]));
    await renderApp("/projects/kinase-atlas/automation/workflows/");
    const runs = await screen.findByRole("list", { name: "Workflow runs" });
    const link = within(runs).getByRole("link", { name: "Translate and characterize" });
    expect(link).toHaveAttribute("href", "/workflow-runs/WF-000001/");
    expect(runs).toHaveTextContent("WF-000001 · 1 of 2 steps finished");
    expect(runs).toHaveTextContent("“Kinase panel”");
    expect(within(runs).getByText("Running")).toBeInTheDocument();
    expect(calls("GET", "/api/v1/workflow-runs").at(-1)?.query.get("project")).toBe(KINASE.id);
    expect(screen.getByRole("link", { name: "Run a workflow" })).toHaveAttribute(
      "href",
      "/projects/kinase-atlas/automation/workflows/new/",
    );
  });

  it("says when there are none", async () => {
    onProject({ run: [] });
    answer("GET /api/v1/workflow-runs", page([]));
    await renderApp("/projects/kinase-atlas/automation/workflows/");
    expect(await screen.findByText(/No workflow runs yet/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Run a workflow" })).not.toBeInTheDocument();
  });

  it("says workflows come from plugins when none is installed, and offers no dead end", async () => {
    onProject();
    answer("GET /api/v1/workflows", page([]));
    answer("GET /api/v1/workflow-runs", page([]));
    await renderApp("/projects/kinase-atlas/automation/workflows/");
    expect(
      await screen.findByText(/No workflow is installed\. .* Workflows come from plugins/),
    ).toBeInTheDocument();
    expect(screen.getByText(/aren’t drawn here/)).toBeInTheDocument();
    expect(
      screen.getByText("An Org Admin adds one by installing a plugin that has it."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Run a workflow" })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "See the installed plugins" }),
    ).not.toBeInTheDocument();
  });

  it("points an Org Admin to the installed plugins, from the run form too", async () => {
    onProject();
    signedIn({ can: { ...ME.can, manage_org: true } });
    answer("GET /api/v1/workflows", page([]));
    await renderApp("/projects/kinase-atlas/automation/workflows/new/");
    expect(await screen.findByText(/No workflow is installed\./)).toBeInTheDocument();
    expect(screen.getByText(/install a plugin that has it/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See the installed plugins" })).toHaveAttribute(
      "href",
      "/admin/plugins/",
    );
    expect(screen.queryByRole("combobox", { name: "Workflow" })).not.toBeInTheDocument();
  });

  it("says which plugin a dependency's step is from", async () => {
    // A lab's workflow that runs Protein's calculation on its own records (ADR 0298).
    const theirs: Schemas["WorkflowOut"] = {
      ...WORKFLOW,
      steps: WORKFLOW.steps.map((step) => ({ ...step, action: ACTION.name })),
    };
    onProject();
    answer("GET /api/v1/actions", page([WEIGH_ACTION, ACTION]));
    answer("GET /api/v1/workflows", page([theirs]));
    const { user } = await renderApp("/projects/kinase-atlas/automation/workflows/new/");
    await user.selectOptions(
      await screen.findByRole("combobox", { name: "Workflow" }),
      "Weigh twice",
    );
    const steps = await screen.findByRole("list", { name: "Steps" });
    expect(steps).toHaveTextContent(
      "SecondCompute properties, from the iki/protein plugin · after first",
    );
  });

  it("starts one, after showing its steps", async () => {
    onProject();
    answer(`POST /api/v1/workflows/${WORKFLOW.name}/runs`, () => workflowRun());
    answer("GET /api/v1/workflow-runs/WF-000001", workflowRun());
    const { user, router } = await renderApp("/projects/kinase-atlas/automation/workflows/new/");
    const chooser = await screen.findByRole("combobox", { name: "Workflow" });
    // Only those whose steps the person may run here, on this deployment.
    expect(
      within(chooser)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Choose a workflow", "Weigh twice"]);
    expect(screen.getByText("2 more workflows you can’t run here")).toBeInTheDocument();
    expect(screen.getByText(/Predict all: its steps need the Runner role/)).toBeInTheDocument();
    expect(screen.getByText(/Relax all: Step `relax` can't run here/)).toBeInTheDocument();

    await user.selectOptions(chooser, "Weigh twice");
    const steps = await screen.findByRole("list", { name: "Steps" });
    expect(steps).toHaveTextContent("SecondCompute properties · after first");
    expect(steps).not.toHaveTextContent("from the");
    expect(steps).toHaveTextContent("Waits for approval by a Runner or above, other than you");
    await user.type(screen.getByRole("textbox", { name: /Reason/ }), "Check the weights");
    await user.click(screen.getByRole("button", { name: "Start workflow" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/workflow-runs/WF-000001/");
    });
    expect(calls("POST", `/api/v1/workflows/${WORKFLOW.name}/runs`).at(-1)?.body).toEqual({
      project: KINASE.id,
      inputs: {},
      params: { ph: 7 },
      reason: "Check the weights",
      add_to_project: false,
      consent: [],
    });
    expect(await screen.findByText("Started WF-000001.")).toBeInTheDocument();
  });

  describe("on a regulated record (ADR 0392)", () => {
    /** Chooses a workflow whose steps make `updates`, and the record they change. */
    async function choose(updates: Schemas["UpdatesOut"]) {
      onProject();
      const regulated = entity({
        values: { name: "ABL1 kinase", aliases: ["ABL"], molecular_weight: 44_000 },
        can: { ...entity().can, correction_reason_required: true },
      });
      answer(
        "GET /api/v1/workflows",
        page([{ ...WORKFLOW, inputs: ACTION.inputs, updates: [updates] }]),
      );
      answer("GET /api/v1/entities", page([regulated]));
      answer(`POST /api/v1/workflows/${WORKFLOW.name}/runs`, () => workflowRun());
      answer("GET /api/v1/workflow-runs/WF-000001", workflowRun());
      const { user } = await renderApp("/projects/kinase-atlas/automation/workflows/new/");
      await user.selectOptions(
        await screen.findByRole("combobox", { name: "Workflow" }),
        "Weigh twice",
      );
      const reason = await screen.findByRole("textbox", { name: /^Reason/ });
      expect(reason).not.toBeRequired();
      await user.type(screen.getByRole("combobox", { name: /^Protein/ }), "abl");
      await user.click(await screen.findByRole("option", { name: /ABL1 kinase/ }));
      return { user, reason };
    }
    const started = () => calls("POST", `/api/v1/workflows/${WORKFLOW.name}/runs`);

    it("starts one that only adds to a list without a reason", async () => {
      const { user, reason } = await choose({
        input: "protein",
        fields: [],
        appends: ["aliases"],
      });
      expect(reason).not.toBeRequired();
      expect(reason).toHaveAccessibleDescription(
        "Why, for the record. It’s kept with the workflow and each of its runs.",
      );
      await user.click(screen.getByRole("button", { name: "Start workflow" }));
      await waitFor(() => {
        expect(started()).toHaveLength(1);
      });
      expect(started()[0]?.body).toMatchObject({ reason: "" });
    });

    it("asks why one changes a saved value", async () => {
      const { user, reason } = await choose({
        input: "protein",
        fields: ["molecular_weight"],
        appends: ["aliases"],
      });
      expect(reason).toBeRequired();
      expect(reason).toHaveAccessibleDescription(
        "This workflow changes saved values on PRT-000001, which is regulated. Your reason is kept on each revision its runs make.",
      );
      await user.click(screen.getByRole("button", { name: "Start workflow" }));
      await waitFor(() => {
        expect(reason).toHaveFocus();
      });
      expect(screen.getByText("Give a reason for this workflow’s changes.")).toBeInTheDocument();
      expect(started()).toEqual([]);
      await user.type(reason, "Sequence corrected");
      await user.click(screen.getByRole("button", { name: "Start workflow" }));
      await waitFor(() => {
        expect(started()).toHaveLength(1);
      });
      expect(started()[0]?.body).toMatchObject({ reason: "Sequence corrected" });
    });
  });

  it("says when the person can't run workflows in the project", async () => {
    onProject({ run: [] });
    await renderApp("/projects/kinase-atlas/automation/workflows/new/");
    expect(await screen.findByText(/You can’t run workflows in Kinase Atlas/)).toBeInTheDocument();
  });
});
