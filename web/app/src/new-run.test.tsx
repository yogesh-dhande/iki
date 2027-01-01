/**
 * Starting a run from the web app, against a fake API: from an entity's page,
 * on one entity or on several at once.
 */

import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  entity,
  field,
  KINASE,
  NO_FACTS,
  PROTEIN,
  PROTEIN_ID,
  renderApp,
  STRUCTURE,
  withTypes,
} from "./entity-fixtures";
import { ACTION, batch, run } from "./run-fixtures";
import { answer, calls, CLEAN_SCAN, page, problem, project } from "./test-server";
import type { Schemas } from "@ikisci/sdk";

const SECOND_ID = "00000000-0000-7000-8000-00000000e002";
const FILE_ID = "00000000-0000-7000-8000-00000000f001";

const COMPUTE: Schemas["ActionOut"] = {
  ...ACTION,
  description: "Weighs a protein from its sequence.",
  updates: [{ input: "protein", fields: ["molecular_weight"], appends: [] }],
};

const PREDICT: Schemas["ActionOut"] = {
  ...ACTION,
  name: "structure_prediction.predict_structure",
  label: "Predict structure",
  tier: "vm",
  needs: "Runner",
  params: [],
};

const OFFLINE: Schemas["ActionOut"] = {
  ...ACTION,
  name: "iki/protein.relax",
  label: "Relax",
  available: false,
  unavailable_reason: "There are no backend workers for iki/protein.protein-tools.",
  params: [],
};

function onProject(can: Partial<Schemas["ProjectOut"]["can"]> = {}): void {
  withTypes();
  const atlas = project({ can: { ...KINASE.can, run: ["self_hosted", "backend"], ...can } });
  answer("GET /api/v1/projects", page([atlas]));
  answer("GET /api/v1/actions", page([COMPUTE, PREDICT, OFFLINE]));
  answer("POST /api/v1/entities/search", (r: { body: { where: { value: string[] } } }) =>
    page(
      [
        entity(),
        entity({ id: SECOND_ID, hrid: "PRT-000002", values: { name: "SRC kinase" } }),
      ].filter((e) => r.body.where.value.includes(e.hrid)),
    ),
  );
}

const VERIFY = "iki/plasmid.record_plasmid_verification";
const VERIFY_RUNS = `/api/v1/actions/${VERIFY}/runs`;
const VERIFY_CHECK = `${VERIFY_RUNS}/check`;
// The checks are the action's own, run by the server on the revisions the run would read.
const OVERRIDE = "Give a reason to record a match over differing or incomplete evidence.";

/** The launch checks' refusal of a match recorded without a reason, as Start's too. */
function refused(body: { params: Record<string, unknown> }): Response | undefined {
  return body.params["override_reason"]
    ? undefined
    : problem(422, "validation_failed", "Some inputs or params are invalid.", [
        { pointer: "#/params/override_reason", detail: OVERRIDE },
      ]);
}

/** Plasmid verification, on a prep, with an alignment that reports differences: Start, and
 * the launch checks, refuse a match without a reason for overriding the verdict. */
function onVerification(overrides: Partial<Schemas["ActionOut"]> = {}) {
  onProject();
  const prep = entity({ hrid: "PREP-000001", type: "iki/plasmid.PlasmidPrep" });
  const alignment = entity({
    id: SECOND_ID,
    hrid: "ALN-000001",
    type: "iki/core.Alignment",
    values: { name: "Synthetic alignment", verdict: "differs" },
  });
  const param = {
    default: null,
    min: null,
    max: null,
    min_length: null,
    max_length: null,
    pattern: null,
  };
  answer(
    "GET /api/v1/actions",
    page([
      {
        ...ACTION,
        name: VERIFY,
        label: "Record plasmid verification",
        has_launch_checks: true,
        inputs: [
          {
            name: "prep",
            label: "Physical prep",
            type: prep.type,
            optional: false,
            cardinality: "one",
            max: null,
            from_project: false,
            description: null,
          },
          {
            name: "alignment",
            label: "Alignment",
            type: alignment.type,
            optional: true,
            cardinality: "one",
            max: null,
            from_project: false,
            description: null,
          },
        ],
        params: [
          {
            ...param,
            ...field({
              name: "outcome",
              label: "Outcome",
              type: "enum",
              values: ["match", "discrepancy", "inconclusive"],
              required: true,
            }),
          },
          {
            ...param,
            ...field({
              name: "override_reason",
              label: "Reason for overriding the verdict",
              type: "string",
              description:
                "Required to record a match when the alignment reports differences or is incomplete.",
            }),
          },
        ],
        params_schema: {},
        ...overrides,
      },
    ]),
  );
  answer("POST /api/v1/entities/search", page([prep]));
  answer("GET /api/v1/entities", page([alignment]));
  answer(
    "POST " + VERIFY_RUNS,
    (r: { body: { params: Record<string, unknown> } }) =>
      refused(r.body) ?? run({ action: VERIFY }),
  );
  answer(
    "POST " + VERIFY_CHECK,
    (r: { body: { params: Record<string, unknown> } }) => refused(r.body) ?? { ok: true },
  );
  answer("GET /api/v1/runs/RUN-000001", run({ action: VERIFY }));
  answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
}

/** Opens plasmid verification on the prep, and records a match on the differing alignment. */
async function matchOnDifferingAlignment() {
  const opened = await renderApp(
    "/projects/kinase-atlas/runs/new/?entities=PREP-000001&action=" + VERIFY,
  );
  const { user } = opened;
  await user.type(await screen.findByRole("combobox", { name: /^Alignment/ }), "synthetic");
  await user.click(await screen.findByRole("option", { name: /Synthetic alignment/ }));
  await user.selectOptions(screen.getByRole("combobox", { name: "Outcome" }), "match");
  return opened;
}

/** Long enough for the form's pause before it checks, and the answer. */
const SETTLED = { timeout: 3000 };

describe("starting a run", () => {
  it("opens from an entity's page, for the entity", async () => {
    withTypes();
    answer("GET /api/v1/entities/PRT-000001", entity());
    answer("GET /api/v1/entities/PRT-000001/provenance", {});
    answer("GET /api/v1/entities/PRT-000001/projects", page([]));
    await renderApp("/entities/PRT-000001/");
    expect(screen.getByRole("link", { name: "Run action" })).toHaveAttribute(
      "href",
      "/projects/kinase-atlas/runs/new/?entities=PRT-000001",
    );
  });

  it("requires the operator's reason before launching on a reopened target", async () => {
    onProject();
    answer(
      "POST /api/v1/entities/search",
      page([entity({ can: { ...entity().can, edit_reason_required: true } })]),
    );
    const { user } = await renderApp(
      "/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=" + ACTION.name,
    );
    const reason = await screen.findByRole("textbox", { name: "Reason" });
    expect(reason).toBeRequired();
    await user.click(screen.getByRole("button", { name: "Start run" }));
    expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`)).toHaveLength(0);
    expect(reason).toHaveAccessibleDescription(
      "Give a reason for this run’s changes. Changes to PRT-000001 need a reason. Your reason is kept on each revision the run makes.",
    );
  });

  describe("on a target whose change needs a reason (ADR 0392)", () => {
    /** Approved, with its review signature given on the record's revision: pending. */
    const SIGNED: Schemas["SignCan"] = {
      field: "status",
      field_label: "Status",
      to: "approved",
      to_label: "Approved",
      reason: null,
      allowed: true,
      why_not: null,
      reversal: false,
      evidence: [],
      signatures: [
        {
          index: 0,
          meaning: "review",
          meaning_label: "Review",
          label: "Review",
          statement: "I reviewed this protein.",
          roles: [],
          role_labels: ["Reviewer"],
          given: {
            id: "00000000-0000-7000-8000-00000000e001",
            signer: { id: "00000000-0000-7000-8000-00000000a201", name: "Dana Okafor" },
            signed_at: "2026-12-18T15:20:00Z",
            manifestation: "Dana Okafor, 2026-12-18 15:20 UTC, Review",
          },
          allowed: false,
          why_not: null,
          lapsed: null,
        },
      ],
    };

    function onTarget(can: Partial<Schemas["EntityCan"]>, values?: Record<string, unknown>) {
      onProject();
      answer(
        "POST /api/v1/entities/search",
        page([entity({ ...(values ? { values } : {}), can: { ...entity().can, ...can } })]),
      );
      answer(`POST /api/v1/actions/${ACTION.name}/runs`, () => run());
      answer("GET /api/v1/runs/RUN-000001", run());
      answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
      return renderApp(
        "/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=" + ACTION.name,
      );
    }

    it("asks why a run changes a regulated record's saved value, and sends it", async () => {
      const { user } = await onTarget({ correction_reason_required: true });
      const reason = await screen.findByRole("textbox", { name: "Reason" });
      expect(reason).toBeRequired();
      expect(reason).toHaveAccessibleDescription(
        "This run changes saved values on PRT-000001, which is regulated. Your reason is kept on each revision the run makes.",
      );
      await user.click(screen.getByRole("button", { name: "Start run" }));
      await waitFor(() => {
        expect(reason).toHaveFocus();
      });
      expect(reason).toHaveAttribute("aria-invalid", "true");
      expect(screen.getByText("Give a reason for this run’s changes.")).toBeInTheDocument();
      expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`)).toHaveLength(0);
      await user.type(reason, "Recomputed after the sequence correction");
      await user.click(screen.getByRole("button", { name: "Start run" }));
      await waitFor(() => {
        expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`)).toHaveLength(1);
      });
      expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`)[0]?.body).toMatchObject({
        reason: "Recomputed after the sequence correction",
      });
    });

    it("fills a regulated record's empty field without asking why", async () => {
      await onTarget(
        { correction_reason_required: true },
        { name: "ABL1 kinase", sequence: "MLEICLKLVG", molecular_weight: null },
      );
      const reason = await screen.findByRole("textbox", { name: /^Reason/ });
      expect(reason).not.toBeRequired();
      expect(reason).toHaveAccessibleDescription(
        "Why, for the record. It’s kept with the run, and with what it changes.",
      );
    });

    it("says the run lapses a signature given on its target's revision", async () => {
      await onTarget({ edit_reason_required: true, sign: [SIGNED] });
      const reason = await screen.findByRole("textbox", { name: "Reason" });
      expect(reason).toBeRequired();
      expect(reason).toHaveAccessibleDescription(
        "Changing PRT-000001 lapses its pending signature. Your reason is kept on each revision the run makes.",
      );
    });

    describe("that only adds to a list", () => {
      const ADDS = { input: "protein", fields: [], appends: ["aliases"] };
      const BOTH = { input: "protein", fields: ["molecular_weight"], appends: ["aliases"] };
      const VALUES = { name: "ABL1 kinase", aliases: ["ABL"], molecular_weight: null };

      async function onUpdates(
        updates: Schemas["UpdatesOut"],
        can: Partial<Schemas["EntityCan"]>,
        values: Record<string, unknown> = VALUES,
      ) {
        onProject();
        answer(
          "GET /api/v1/entity-types",
          page([
            {
              ...PROTEIN,
              fields: [
                ...PROTEIN.fields,
                field({ name: "aliases", label: "Aliases", type: "list", items: "string" }),
              ],
            },
          ]),
        );
        answer("GET /api/v1/actions", page([{ ...COMPUTE, updates: [updates] }]));
        answer(
          "POST /api/v1/entities/search",
          page([entity({ values, can: { ...entity().can, ...can } })]),
        );
        answer(`POST /api/v1/actions/${ACTION.name}/runs`, () => run());
        answer("GET /api/v1/runs/RUN-000001", run());
        answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
        const { user } = await renderApp(
          "/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=" + ACTION.name,
        );
        return { user, reason: await screen.findByRole("textbox", { name: /^Reason/ }) };
      }

      it("says so, and starts without a reason", async () => {
        const { user, reason } = await onUpdates(ADDS, { correction_reason_required: true });
        expect(screen.getByText(/^It adds to/)).toHaveTextContent(
          "It adds to its aliases on the protein, keeping what’s there.",
        );
        expect(screen.queryByText(/^It changes/)).toBeNull();
        expect(reason).not.toBeRequired();
        await user.click(screen.getByRole("button", { name: "Start run" }));
        await waitFor(() => {
          expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`)).toHaveLength(1);
        });
        expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`)[0]?.body).toMatchObject({
          reason: "",
        });
      });

      it("says what it changes beside, which needs a reason once it holds a value", async () => {
        const { reason } = await onUpdates(BOTH, { correction_reason_required: true });
        expect(screen.getByText(/^It changes/)).toHaveTextContent(
          "It changes its molecular weight on the protein.",
        );
        expect(screen.getByText(/^It adds to/)).toHaveTextContent(
          "It adds to its aliases on the protein, keeping what’s there.",
        );
        expect(reason).not.toBeRequired();
      });

      it("asks why it replaces a saved value beside", async () => {
        const { reason } = await onUpdates(
          BOTH,
          { correction_reason_required: true },
          { ...VALUES, molecular_weight: 44_000 },
        );
        expect(reason).toBeRequired();
        expect(reason).toHaveAccessibleDescription(
          "This run changes saved values on PRT-000001, which is regulated. Your reason is kept on each revision the run makes.",
        );
      });

      it("asks why where the record was reopened or a pending signature lapses", async () => {
        const { reason } = await onUpdates(ADDS, {
          correction_reason_required: true,
          edit_reason_required: true,
          sign: [SIGNED],
        });
        expect(reason).toBeRequired();
        expect(reason).toHaveAccessibleDescription(
          "Changing PRT-000001 lapses its pending signature. Your reason is kept on each revision the run makes.",
        );
      });
    });

    it("asks why for a chosen input the run changes", async () => {
      onVerification({ updates: [{ input: "alignment", fields: ["verdict"], appends: [] }] });
      answer(
        "GET /api/v1/entities",
        page([
          entity({
            id: SECOND_ID,
            hrid: "ALN-000001",
            type: "iki/core.Alignment",
            values: { name: "Synthetic alignment", verdict: "differs" },
            can: { ...entity().can, correction_reason_required: true },
          }),
        ]),
      );
      const { user } = await renderApp(
        "/projects/kinase-atlas/runs/new/?entities=PREP-000001&action=" + VERIFY,
      );
      const reason = await screen.findByRole("textbox", { name: /^Reason\s*\(optional\)$/ });
      expect(reason).not.toBeRequired();
      await user.type(await screen.findByRole("combobox", { name: /^Alignment/ }), "synthetic");
      await user.click(await screen.findByRole("option", { name: /Synthetic alignment/ }));
      expect(screen.getByRole("textbox", { name: "Reason" })).toHaveAccessibleDescription(
        "This run changes saved values on ALN-000001, which is regulated. Your reason is kept on each revision the run makes.",
      );
    });
  });

  it("offers the actions that take it, then starts one run with its params", async () => {
    onProject();
    answer(`POST /api/v1/actions/${ACTION.name}/runs`, () => run());
    answer("GET /api/v1/runs/RUN-000001", run());
    answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
    const { user, router } = await renderApp(
      "/projects/kinase-atlas/runs/new/?entities=PRT-000001",
    );
    const select = await screen.findByRole("combobox", { name: "Action" });
    expect(calls("GET", "/api/v1/actions").at(-1)?.query.getAll("takes")).toEqual([
      "iki/protein.Protein",
    ]);
    expect(
      within(select)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Choose an action", "Compute properties"]);
    const more = screen.getByText("2 more actions you can’t run here").closest("details");
    expect(more).toHaveTextContent("Predict structure: needs the Runner role in Kinase Atlas.");
    expect(more).toHaveTextContent(
      "Relax: There are no backend workers for iki/protein.protein-tools.",
    );

    await user.selectOptions(select, "Compute properties");
    expect(await screen.findByText("Weighs a protein from its sequence.")).toBeInTheDocument();
    expect(screen.getByText(/^It runs on one of Iki’s backend workers/)).toHaveTextContent(
      "It runs on one of Iki’s backend workers, in the sequence-tools environment, for up to 10 minutes each time.",
    );
    expect(screen.getByText(/^It changes/)).toHaveTextContent(
      "It changes its molecular weight on the protein.",
    );
    expect(screen.getByText("It can’t reach the internet.")).toBeInTheDocument();
    const protein = screen.getByRole("group", { name: "Protein" });
    expect(within(protein).getByRole("link", { name: "PRT-000001" })).toBeInTheDocument();
    const ph = screen.getByRole("textbox", { name: /pH/ });
    expect(ph).toHaveValue("7");
    await user.clear(ph);
    await user.type(ph, "7.4");
    await user.type(screen.getByRole("textbox", { name: /Reason/ }), "Weekly batch");
    await user.click(screen.getByRole("button", { name: "Start run" }));

    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/runs/RUN-000001/");
    });
    expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`).at(-1)?.body).toEqual({
      project: KINASE.id,
      inputs: { protein: PROTEIN_ID },
      params: { ph: 7.4 },
      reason: "Weekly batch",
      reuse: true,
      add_to_project: false,
      labels: [],
      consent: [],
    });
    expect(await screen.findByText("Started RUN-000001.")).toBeVisible();
  });

  it("shows the action's launch checks on the params they name, then starts once they pass", async () => {
    // Start's own refusal, for an action the form doesn't check before it's pressed.
    onVerification({ has_launch_checks: false });
    const { user, router } = await matchOnDifferingAlignment();
    const reason = screen.getByRole("textbox", { name: /^Reason for overriding/ });
    expect(reason).toHaveAccessibleDescription(/Required to record a match/);
    await user.click(screen.getByRole("button", { name: "Start run" }));

    // Said on the field it names, which takes focus, with the form's summary above.
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toBeInvalid();
    expect(reason).toHaveAccessibleDescription(new RegExp(OVERRIDE));
    expect(screen.getByRole("alert")).toHaveTextContent("Check the highlighted fields.");
    expect(screen.queryByText(/The alignment reports/)).toBeNull();

    await user.type(reason, "The second report explains this discrepancy.");
    await user.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/runs/RUN-000001/");
    });
    expect(calls("POST", VERIFY_RUNS).map((c) => c.body)).toMatchObject([
      { inputs: { prep: PROTEIN_ID, alignment: SECOND_ID }, params: { outcome: "match" } },
      {
        inputs: { prep: PROTEIN_ID, alignment: SECOND_ID },
        params: {
          outcome: "match",
          override_reason: "The second report explains this discrepancy.",
        },
      },
    ]);
    // Nothing reads the alignment's verdict here: the action's checks do, on the server.
    expect(calls("GET", "/api/v1/entities/" + SECOND_ID)).toHaveLength(0);
    expect(calls("POST", VERIFY_CHECK)).toHaveLength(0);
  });

  it("offers to add inputs from other projects to this one, then starts the run", async () => {
    onProject();
    answer(
      `POST /api/v1/actions/${ACTION.name}/runs`,
      (r: { body: { add_to_project: boolean } }) =>
        r.body.add_to_project
          ? run()
          : problem(409, "inputs_outside_project", "PRT-000001 isn't in Kinase Atlas.", undefined, {
              entities: [{ id: PROTEIN_ID, hrid: "PRT-000001", type: "iki/protein.Protein" }],
            }),
    );
    answer("GET /api/v1/runs/RUN-000001", run());
    answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
    const { user, router } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${ACTION.name}`,
    );
    await user.click(await screen.findByRole("button", { name: "Start run" }));

    const dialog = await screen.findByRole("alertdialog", { name: "Add to Kinase Atlas?" });
    expect(dialog).toHaveTextContent(
      "PRT-000001 is in another project. A run reads only what’s in its project, so it’ll be " +
        "added to Kinase Atlas first, and its members will be able to read it.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Add and start run" }));

    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/runs/RUN-000001/");
    });
    const sent = calls("POST", `/api/v1/actions/${ACTION.name}/runs`).map(
      (c) => (c.body as { add_to_project: boolean }).add_to_project,
    );
    expect(sent).toEqual([false, true]);
  });

  it("starts one run for each of several, all or none", async () => {
    onProject();
    answer(`POST /api/v1/actions/${ACTION.name}/runs/batch`, () =>
      problem(422, "validation_failed", "Some inputs or params are invalid.", [
        { pointer: "#/entities", detail: "PRT-000002 is archived." },
      ]),
    );
    const { user } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001,PRT-000002&action=${ACTION.name}`,
    );
    expect(
      await screen.findByText("One run for each of these 2: if any can’t run, none is started."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Start 2 runs" }));
    expect(await screen.findByText("PRT-000002 is archived.")).toBeInTheDocument();
    expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs/batch`).at(-1)?.body).toEqual({
      project: KINASE.id,
      each: "protein",
      entities: [PROTEIN_ID, SECOND_ID],
      inputs: {},
      params: { ph: 7 },
      reason: "",
      reuse: true,
      add_to_project: false,
      labels: [],
      consent: [],
    });

    answer(`POST /api/v1/actions/${ACTION.name}/runs/batch`, () => ({
      batch: batch({ size: 2, statuses: { queued: 2 } }),
      runs: [run(), run({ hrid: "RUN-000002" })],
    }));
    answer("GET /api/v1/batches/BAT-000001", batch({ size: 2, statuses: { queued: 2 } }));
    answer("GET /api/v1/runs", page([]));
    await user.click(screen.getByRole("button", { name: "Start 2 runs" }));
    expect(
      await screen.findByText("Started 2 runs of Compute properties, as BAT-000001."),
    ).toBeVisible();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "Compute properties BAT-000001",
    );
  });

  it("reuses an identical run's results unless asked to run again", async () => {
    onProject();
    const first = { id: "00000000-0000-7000-8000-00000000a001", hrid: "RUN-000001" };
    // As Iki answers: a run that may reuse one that succeeded does, and runs nothing.
    answer(`POST /api/v1/actions/${ACTION.name}/runs`, (r: { body: { reuse: boolean } }) =>
      r.body.reuse
        ? run({
            hrid: "RUN-000002",
            status: "succeeded",
            reused: true,
            reused_from: { ...first, action: ACTION.name },
          })
        : run({ hrid: "RUN-000003" }),
    );
    for (const hrid of ["RUN-000002", "RUN-000003"]) {
      answer(`GET /api/v1/runs/${hrid}`, run({ hrid }));
      answer(`GET /api/v1/runs/${hrid}/attempts`, page([]));
    }
    const { user, router } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${ACTION.name}`,
    );
    const again = await screen.findByRole("checkbox", {
      name: "Run even if an identical run succeeded",
    });
    expect(again).not.toBeChecked();
    expect(again).toHaveAccessibleDescription(
      "Otherwise Iki reuses that run’s results, and runs nothing.",
    );
    await user.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/runs/RUN-000002/");
    });
    expect(await screen.findByText("RUN-000002 reused the results of RUN-000001.")).toBeVisible();

    // Asked to run again, on the same inputs: it does, and says it started.
    await router.navigate({
      to: "/projects/$slug/runs/new/",
      params: { slug: "kinase-atlas" },
      search: { entities: "PRT-000001", action: ACTION.name },
    });
    await user.click(
      await screen.findByRole("checkbox", { name: "Run even if an identical run succeeded" }),
    );
    await user.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/runs/RUN-000003/");
    });
    expect(await screen.findByText("Started RUN-000003.")).toBeVisible();
    expect(
      calls("POST", `/api/v1/actions/${ACTION.name}/runs`).map(
        (c) => (c.body as { reuse: boolean }).reuse,
      ),
    ).toEqual([true, false]);
  });

  it("runs each of several again when asked, even where an identical run succeeded", async () => {
    onProject();
    answer(`POST /api/v1/actions/${ACTION.name}/runs/batch`, () => ({
      batch: batch({ size: 2, statuses: { queued: 2 } }),
      runs: [run(), run({ hrid: "RUN-000002" })],
    }));
    answer("GET /api/v1/batches/BAT-000001", batch({ size: 2, statuses: { queued: 2 } }));
    answer("GET /api/v1/runs", page([]));
    const { user } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001,PRT-000002&action=${ACTION.name}`,
    );
    const again = await screen.findByRole("checkbox", {
      name: "Run each even if an identical run succeeded",
    });
    expect(again).toHaveAccessibleDescription(
      "Otherwise a run with an identical one reuses its results, and runs nothing.",
    );
    await user.click(again);
    await user.click(screen.getByRole("button", { name: "Start 2 runs" }));
    // None reused anything, so it says only that they started.
    expect(
      await screen.findByText("Started 2 runs of Compute properties, as BAT-000001."),
    ).toBeVisible();
    expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs/batch`).at(-1)?.body).toMatchObject({
      each: "protein",
      entities: [PROTEIN_ID, SECOND_ID],
      reuse: false,
    });
  });

  it("doesn't offer to run again for an action whose runs are never reused", async () => {
    onProject();
    answer("GET /api/v1/actions", page([{ ...COMPUTE, deterministic: false }]));
    answer(`POST /api/v1/actions/${ACTION.name}/runs`, () => run());
    answer("GET /api/v1/runs/RUN-000001", run());
    answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
    const { user, router } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${ACTION.name}`,
    );
    const start = await screen.findByRole("button", { name: "Start run" });
    expect(screen.queryByRole("checkbox", { name: /identical run/ })).toBeNull();
    await user.click(start);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/runs/RUN-000001/");
    });
    expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`).at(-1)?.body).toMatchObject({
      reuse: true,
    });
  });

  it("says what a run may cost, from its recent runs and its timeout", async () => {
    onProject({ run: ["self_hosted", "backend", "container"] });
    const RELAX: Schemas["ActionOut"] = {
      ...ACTION,
      tier: "container",
      estimate: {
        template: "container-small",
        price_per_hour: "1.8",
        currency: "USD",
        typical: "0.2",
        runs_seen: 12,
        timeout_cost: "0.3",
      },
    };
    answer("GET /api/v1/actions", page([RELAX]));
    await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001,PRT-000002&action=${ACTION.name}`,
    );
    expect(await screen.findByText(/^A run typically costs/)).toHaveTextContent(
      "A run typically costs about $0.20, $0.40 for all 2 (the median of its last 12 that succeeded), and at most $0.30 each if it runs for its whole timeout.",
    );
  });

  it("says what its machine costs an hour, before any run has", async () => {
    onProject({ run: ["self_hosted", "backend", "container"] });
    answer(
      "GET /api/v1/actions",
      page([
        {
          ...ACTION,
          tier: "container",
          estimate: {
            template: "container-small",
            price_per_hour: "1.8",
            currency: "USD",
            typical: null,
            runs_seen: 0,
            timeout_cost: "0.3",
          },
        },
      ]),
    );
    await renderApp(`/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${ACTION.name}`);
    expect(await screen.findByText(/^Its machine costs/)).toHaveTextContent(
      "Its machine costs $1.80 an hour: at most $0.30 if it runs for its whole timeout.",
    );
  });

  it("imports from a file in the project, with no entities to choose", async () => {
    onProject();
    const IMPORT: Schemas["ActionOut"] = {
      ...ACTION,
      name: "iki/protein.import_proteins",
      label: "Import proteins",
      inputs: [],
      creates: [
        { type: "iki/protein.Protein", cardinality: "many", derived_from: [] },
        { type: "iki/protein.Protein", cardinality: "one", derived_from: [] },
      ],
      updates: [],
      network: ["rest.uniprot.org"],
      secrets: [
        {
          name: "UNIPROT_TOKEN",
          required: false,
          description: "",
          key: "iki__protein.UNIPROT_TOKEN",
          set: true,
        },
        {
          name: "UNSET_TOKEN",
          required: false,
          description: "",
          key: "iki__protein.UNSET_TOKEN",
          set: false,
        },
      ],
      params: [
        {
          ...field({ name: "file", label: "FASTA file", type: "file", required: true }),
          default: null,
          min: null,
          max: null,
          min_length: null,
          max_length: null,
          pattern: null,
        },
      ],
      params_schema: {
        type: "object",
        properties: {
          file: {
            type: "string",
            format: "uuid",
            title: "FASTA file",
            "x-iki-media-types": ["chemical/seq-aa-fasta"],
          },
        },
        required: ["file"],
        additionalProperties: false,
      },
    };
    answer("GET /api/v1/actions", page([COMPUTE, IMPORT]));
    const fasta = {
      id: FILE_ID,
      name: "kinases.fasta",
      media_type: "chemical/seq-aa-fasta",
      size: 2048,
      sha256: "x".repeat(64),
      project: null,
      created_by: null,
      created_at: "2026-11-11T09:00:00Z",
      external: false,
      agent: null,
      acquired: null,
      facts: NO_FACTS,
      scan: CLEAN_SCAN,
      used_by: { entities: 0, runs: 0 },
    };
    answer("GET /api/v1/files", page([fasta]));
    answer("GET /api/v1/files/count", { total: 1, more_than_total: false });
    answer(
      "GET /api/v1/files/formats",
      page([
        {
          id: "iki/core.protein_fasta",
          label: "protein FASTA",
          media_type: "chemical/seq-aa-fasta",
          count: 1,
        },
      ]),
    );
    answer("POST /api/v1/actions/iki/protein.import_proteins/runs", () => run());
    answer("GET /api/v1/runs/RUN-000001", run());
    answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
    const { user, router } = await renderApp("/projects/kinase-atlas/runs/new/");

    await user.selectOptions(
      await screen.findByRole("combobox", { name: "Action" }),
      "Import proteins",
    );
    expect(await screen.findByText("It creates proteins and one protein.")).toBeInTheDocument();
    expect(screen.getByText("It can reach rest.uniprot.org on the internet.")).toBeInTheDocument();
    // Only the secrets this deployment has set: the others it runs without.
    expect(screen.getByText(/^It gets/)).toHaveTextContent(
      "It gets UNIPROT_TOKEN from this deployment’s secrets, which its log never shows.",
    );
    const file = screen.getByRole("group", { name: /FASTA file/ });
    await user.click(screen.getByRole("button", { name: "Start run" }));
    expect(await within(file).findByText("Choose FASTA file.")).toBeInTheDocument();
    // The picker: the project's files, as its Files tab finds them, held to what the
    // param takes.
    await user.click(within(file).getByRole("button", { name: "Or choose one already here" }));
    const picker = await screen.findByRole("dialog", { name: "Choose a file for FASTA file" });
    expect(
      within(picker).getByText("It takes protein FASTA (.fasta, .fa or .faa) files."),
    ).toBeInTheDocument();
    await user.click(await within(picker).findByRole("radio", { name: "kinases.fasta" }));
    expect(calls("GET", "/api/v1/files").at(-1)?.query.getAll("accepts")).toEqual([
      "chemical/seq-aa-fasta",
    ]);
    expect(calls("GET", "/api/v1/files").at(-1)?.query.get("project")).toBe(KINASE.id);
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(within(file).getByRole("status")).toHaveTextContent("Chosen: kinases.fasta");
    await user.click(screen.getByRole("button", { name: "Start run" }));

    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/runs/RUN-000001/");
    });
    expect(calls("POST", "/api/v1/actions/iki/protein.import_proteins/runs").at(-1)?.body).toEqual({
      project: KINASE.id,
      inputs: {},
      params: { file: FILE_ID },
      reason: "",
      reuse: true,
      add_to_project: false,
      labels: [],
      consent: [],
    });
  });

  it("narrows a self-hosted run to machines with the labels its launcher gives", async () => {
    const hplc: Schemas["ActionOut"] = {
      ...COMPUTE,
      tier: "self_hosted",
      environment: "chromatography",
      labels: ["chromeleon"],
    };
    onProject();
    answer("GET /api/v1/actions", page([hplc]));
    answer(`POST /api/v1/actions/${ACTION.name}/runs`, () => run());
    answer("GET /api/v1/runs/RUN-000001", run());
    answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
    const { user } = await renderApp("/projects/kinase-atlas/runs/new/?entities=PRT-000001");
    await user.selectOptions(
      await screen.findByRole("combobox", { name: "Action" }),
      "Compute properties",
    );
    expect(await screen.findByText(/^It runs on a machine/)).toHaveTextContent(
      "It runs on a machine its team registered with Iki labelled chromeleon, in the chromatography environment",
    );
    await user.type(screen.getByRole("textbox", { name: /Machine labels/ }), "Lab-3, bay-2");
    await user.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => {
      expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs`).at(-1)?.body).toMatchObject({
        labels: ["lab-3", "bay-2"],
      });
    });
  });

  it("asks for machine labels only for self-hosted runs", async () => {
    onProject();
    const { user } = await renderApp("/projects/kinase-atlas/runs/new/?entities=PRT-000001");
    await user.selectOptions(
      await screen.findByRole("combobox", { name: "Action" }),
      "Compute properties",
    );
    expect(await screen.findByText("Weighs a protein from its sequence.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: /Machine labels/ })).not.toBeInTheDocument();
  });

  it("says when the person can't run anything in the project", async () => {
    onProject({ run: [] });
    await renderApp("/projects/kinase-atlas/runs/new/?entities=PRT-000001");
    expect(screen.getByText(/You can’t run actions in Kinase Atlas\./)).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Action" })).not.toBeInTheDocument();
  });

  it("runs on the project's own record of an entry other projects hold too", async () => {
    // Registry entries are shared: DNA-000004 here is Kinase Atlas's record of pUC19, and
    // another project the person is in holds its own record of the same entry.
    withTypes();
    const atlas = project({ can: { ...KINASE.can, run: ["self_hosted", "backend"] } });
    answer("GET /api/v1/projects", page([atlas]));
    answer("GET /api/v1/actions", page([COMPUTE]));
    const ours = entity();
    const theirs = entity({
      id: SECOND_ID,
      values: { name: "Their ABL1" },
      owner_project: { id: "00000000-0000-7000-8000-0000000000f2", name: "Other", slug: "other" },
    });
    answer("POST /api/v1/entities/search", (r: { body: { project?: string } }) =>
      page(r.body.project === KINASE.id ? [ours] : [ours, theirs]),
    );
    await renderApp(`/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${ACTION.name}`);
    const protein = await screen.findByRole("group", { name: "Protein" });
    expect(within(protein).getAllByRole("listitem")).toHaveLength(1);
    expect(within(protein).getByRole("listitem")).toHaveTextContent("PRT-000001 ABL1 kinase");
    expect(screen.getByRole("button", { name: "Start run" })).toBeInTheDocument();
    expect(calls("POST", "/api/v1/entities/search").map((c) => c.body)).toEqual([
      {
        where: { field: "hrid", op: "in", value: ["PRT-000001"] },
        project: KINASE.id,
        exact_type: false,
        limit: 100,
      },
    ]);
  });

  it("offers the project's own record first, and says whose another project's is", async () => {
    // One registry entry's records: Kinase Atlas's, and another project's the person sees.
    withTypes();
    const atlas = project({ can: { ...KINASE.can, run: ["self_hosted", "backend"] } });
    answer("GET /api/v1/projects", page([atlas]));
    answer("GET /api/v1/actions", page([COMPUTE]));
    const ours = entity({ values: { name: "ABL1 kinase" } });
    const theirs = entity({
      id: SECOND_ID,
      values: { name: "Their ABL1" },
      owner_project: { id: "00000000-0000-7000-8000-0000000000f2", name: "Atlas", slug: "atlas" },
    });
    answer("GET /api/v1/entities", (call: { query: URLSearchParams }) =>
      page(call.query.get("project") === KINASE.id ? [ours] : [theirs, ours]),
    );
    answer(
      `POST /api/v1/actions/${ACTION.name}/runs`,
      (r: { body: { add_to_project: boolean } }) =>
        r.body.add_to_project
          ? run()
          : problem(409, "inputs_outside_project", "PRT-000001 isn't in Kinase Atlas.", undefined, {
              entities: [{ id: SECOND_ID, hrid: "PRT-000001", type: "iki/protein.Protein" }],
            }),
    );
    const { user } = await renderApp(`/projects/kinase-atlas/runs/new/?action=${ACTION.name}`);
    const picker = await screen.findByRole("combobox", { name: /^Protein/ });
    await user.click(picker);
    const here = await screen.findByRole("group", { name: "In this project" });
    expect(within(here).getByRole("option")).toHaveTextContent(
      "ABL1 kinase PRT-000001 · Kinase Atlas",
    );
    const elsewhere = screen.getByRole("group", { name: "In other projects" });
    expect(within(elsewhere).getByRole("option")).toHaveTextContent(
      "Their ABL1 PRT-000001 · Atlas",
    );
    // Chosen on purpose, it says whose it is, and that it's added to the project to run.
    await user.click(within(elsewhere).getByRole("option"));
    expect(picker).toHaveValue("Their ABL1 (PRT-000001 · Atlas)");
    await user.click(screen.getByRole("button", { name: "Start run" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Add to Kinase Atlas?" });
    expect(dialog).toHaveTextContent(
      "PRT-000001 (Atlas) is in another project. A run reads only what’s in its project, so " +
        "it’ll be added to Kinase Atlas first, and its members will be able to read it.",
    );
  });

  it("looks in other projects for what this one doesn't hold, and never guesses", async () => {
    withTypes();
    const atlas = project({ can: { ...KINASE.can, run: ["self_hosted", "backend"] } });
    answer("GET /api/v1/projects", page([atlas]));
    answer("GET /api/v1/actions", page([COMPUTE]));
    const elsewhere = (id: string, hrid: string, slug: string) =>
      entity({
        id,
        hrid,
        owner_project: { id: `00000000-0000-7000-8000-0000000000${slug}`, name: slug, slug },
      });
    answer("POST /api/v1/entities/search", (r: { body: { project?: string } }) =>
      page(
        r.body.project
          ? []
          : [
              elsewhere(PROTEIN_ID, "PRT-000001", "f2"),
              elsewhere(SECOND_ID, "PRT-000002", "f2"),
              elsewhere("00000000-0000-7000-8000-00000000e003", "PRT-000002", "f3"),
            ],
      ),
    );
    await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001,PRT-000002&action=${ACTION.name}`,
    );
    expect(
      await screen.findByText(
        "PRT-000002 is in more than one of your other projects, so it’s left out: add the " +
          "record you mean to Kinase Atlas, then start the run here.",
      ),
    ).toBeInTheDocument();
    const protein = screen.getByRole("group", { name: "Protein" });
    expect(within(protein).getAllByRole("listitem")).toHaveLength(1);
    expect(within(protein).getByRole("listitem")).toHaveTextContent("PRT-000001");
  });

  it("says why an action it's opened for can't run here, before anything is filled in", async () => {
    withTypes();
    const atlas = project({ can: { ...KINASE.can, run: ["self_hosted", "backend"] } });
    answer("GET /api/v1/projects", page([atlas]));
    const why =
      "It needs the iki/dna plugin's `ncbi_email` setting, which this deployment hasn't " +
      "set. An Iki administrator can set it in the plugin's settings, in the deployment's " +
      "config repository.";
    const FETCH: Schemas["ActionOut"] = {
      ...ACTION,
      name: "iki/dna.fetch_sequences",
      label: "Fetch DNA sequences from NCBI",
      inputs: [],
      available: false,
      unavailable_reason: why,
    };
    answer("GET /api/v1/actions", page([COMPUTE, FETCH]));
    await renderApp("/projects/kinase-atlas/runs/new/?action=iki/dna.fetch_sequences");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(`Fetch DNA sequences from NCBI can’t run here. ${why}`);
    expect(screen.queryByRole("button", { name: "Start run" })).not.toBeInTheDocument();
    expect(screen.getByText("1 more action you can’t run here")).toBeInTheDocument();
  });

  it("says which entities it can't read", async () => {
    onProject();
    await renderApp("/projects/kinase-atlas/runs/new/?entities=PRT-000001,PRT-999999");
    expect(
      await screen.findByText("PRT-999999 isn’t an entity you can read, so it’s left out."),
    ).toBeInTheDocument();
  });

  it("gives an input from the project every record it keeps, never chosen", async () => {
    onProject();
    const ranking: Schemas["ActionOut"] = {
      ...ACTION,
      name: "acme/request_priority.rank_proteins",
      label: "Rank proteins",
      params: [],
      params_schema: {},
      inputs: [
        {
          name: "ranking",
          label: "Ranking",
          description: "The projects this core serves, and their ranks.",
          type: "iki/protein.Protein",
          cardinality: "many",
          max: null,
          optional: false,
          from_project: true,
        },
        ...ACTION.inputs,
      ],
    };
    answer("GET /api/v1/actions", page([ranking]));
    const path = `/api/v1/actions/${ranking.name}/runs`;
    answer(`POST ${path}`, () =>
      problem(422, "validation_failed", "Some inputs or params are invalid.", [
        { pointer: "#/inputs/ranking", detail: "Kinase Atlas has no proteins of its own yet." },
      ]),
    );
    const { user } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${ranking.name}`,
    );
    expect(
      await screen.findByText(/^Every protein Kinase Atlas keeps, as each is now\./),
    ).toHaveTextContent("The projects this core serves, and their ranks.");
    // The entity goes to the input that's chosen, not to the project's.
    const protein = screen.getByRole("group", { name: "Protein" });
    expect(within(protein).getByRole("link", { name: "PRT-000001" })).toBeInTheDocument();
    // It's said, not chosen: nothing in it to pick.
    const given = screen.getByRole("group", { name: "Ranking" });
    expect(within(given).queryByRole("combobox")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Start run" }));
    expect(await screen.findByText("Kinase Atlas has no proteins of its own yet.")).toBeVisible();
    const sent = calls("POST", path).at(-1)?.body as { inputs: Record<string, unknown> };
    expect(sent.inputs).toEqual({ protein: PROTEIN_ID });
  });
});

const SUMMARY_TYPE: Schemas["EntityTypeOut"] = {
  ...STRUCTURE,
  name: "iki/sequencing.FastqQualitySummary",
  label: "FASTQ quality summary",
  label_plural: "FASTQ quality summaries",
};

/** Summarises a run's FASTQ reads into one quality summary record. */
const SUMMARISE: Schemas["ActionOut"] = {
  ...ACTION,
  name: "iki/sequencing.summarize_fastq_quality",
  label: "Summarize FASTQ quality",
  creates: [{ type: SUMMARY_TYPE.name, cardinality: "one", derived_from: [] }],
};

const NO_SUMMARY_REVIEW = {
  type: SUMMARY_TYPE.name,
  detail:
    "FASTQ quality summary has no review procedure in Kinase Atlas. A project Admin chooses " +
    "one in Project settings → Starters, from “FASTQ quality summaries”.",
};

const REVIEW_PATH = `/api/v1/actions/${SUMMARISE.name}/output-review`;

function onSummaries(can: Partial<Schemas["ProjectOut"]["can"]> = {}): void {
  onProject(can);
  answer("GET /api/v1/entity-types", page([PROTEIN, STRUCTURE, SUMMARY_TYPE]));
  answer("GET /api/v1/actions", page([SUMMARISE]));
}

describe("what a run creates", () => {
  it("says what one action creates: one record, several, or none", async () => {
    onSummaries();
    const several: Schemas["ActionOut"] = {
      ...SUMMARISE,
      name: "iki/sequencing.summarize_each_fastq",
      label: "Summarize each FASTQ",
      creates: [
        { type: SUMMARY_TYPE.name, cardinality: "many", derived_from: [] },
        { type: PROTEIN.name, cardinality: "one", derived_from: [] },
      ],
    };
    answer("GET /api/v1/actions", page([SUMMARISE, several, COMPUTE]));
    answer(`GET ${REVIEW_PATH}`, { blockers: [] });
    answer(`GET /api/v1/actions/${several.name}/output-review`, { blockers: [] });
    const { user } = await renderApp("/projects/kinase-atlas/runs/new/?entities=PRT-000001");
    const select = await screen.findByRole("combobox", { name: "Action" });

    await user.selectOptions(select, "Summarize FASTQ quality");
    expect(await screen.findByText("It creates one FASTQ quality summary.")).toBeInTheDocument();
    await user.selectOptions(select, "Summarize each FASTQ");
    expect(
      await screen.findByText("It creates FASTQ quality summaries and one protein."),
    ).toBeInTheDocument();
    await user.selectOptions(select, "Compute properties");
    expect(await screen.findByText("Weighs a protein from its sequence.")).toBeInTheDocument();
    expect(screen.queryByText(/^It creates/)).toBeNull();
    // Only an action that creates records asks whether the project can review them.
    expect(calls("GET", `/api/v1/actions/${COMPUTE.name}/output-review`)).toHaveLength(0);
  });

  it("can't start until the project can review what it creates, and says where to choose", async () => {
    onSummaries();
    answer(`GET ${REVIEW_PATH}`, { blockers: [NO_SUMMARY_REVIEW] });
    const { user } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${SUMMARISE.name}`,
    );
    const notice = await screen.findByRole("region", {
      name: "This run can’t start until its results have a review procedure.",
    });
    expect(notice).toHaveTextContent(NO_SUMMARY_REVIEW.detail);
    expect(calls("GET", REVIEW_PATH).at(-1)?.query.get("project")).toBe(KINASE.id);
    expect(within(notice).getByRole("link", { name: "Open Starters" })).toHaveAttribute(
      "href",
      `/projects/${KINASE.slug}/settings/starters/`,
    );
    const start = screen.getByRole("button", { name: "Start run" });
    expect(start).toHaveAttribute("aria-disabled", "true");
    expect(start).toHaveAccessibleDescription(
      `This run can’t start until its results have a review procedure. ${NO_SUMMARY_REVIEW.detail}`,
    );
    await user.click(start);
    // Nor by submitting the form another way.
    const form = start.closest("form");
    if (form) fireEvent.submit(form);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(calls("POST", `/api/v1/actions/${SUMMARISE.name}/runs`)).toHaveLength(0);
  });

  it("asks someone who can't change the project's setup to ask its Admin", async () => {
    onSummaries({ manage: false });
    answer(`GET ${REVIEW_PATH}`, { blockers: [NO_SUMMARY_REVIEW] });
    await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${SUMMARISE.name}`,
    );
    const notice = await screen.findByRole("region", {
      name: "This run can’t start until its results have a review procedure.",
    });
    expect(notice).toHaveTextContent("Ask a project Admin to choose a review procedure.");
    expect(within(notice).queryByRole("link")).toBeNull();
  });

  it("shows Start's refusal in the same notice when setup changed since the form read it", async () => {
    onSummaries();
    answer(`GET ${REVIEW_PATH}`, { blockers: [] });
    const path = `/api/v1/actions/${SUMMARISE.name}/runs`;
    answer(`POST ${path}`, () =>
      problem(409, "output_review_unready", NO_SUMMARY_REVIEW.detail, undefined, {
        output_review_blockers: [NO_SUMMARY_REVIEW],
      }),
    );
    const { user } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${SUMMARISE.name}`,
    );
    await waitFor(() => {
      expect(calls("GET", REVIEW_PATH)).toHaveLength(1);
    });
    const start = await screen.findByRole("button", { name: "Start run" });
    expect(start).not.toHaveAttribute("aria-disabled");
    await user.click(start);

    const notice = await screen.findByRole("region", {
      name: "This run can’t start until its results have a review procedure.",
    });
    expect(notice).toHaveTextContent(NO_SUMMARY_REVIEW.detail);
    await waitFor(() => {
      expect(notice).toHaveFocus();
    });
    // Said once, in the notice, not again in the form's alert.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "Start run" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "Start run" }));
    expect(calls("POST", path)).toHaveLength(1);
  });

  it("closes the offer to add records when the run then can't start for review setup", async () => {
    onSummaries();
    answer(`GET ${REVIEW_PATH}`, { blockers: [] });
    answer(
      `POST /api/v1/actions/${SUMMARISE.name}/runs`,
      (r: { body: { add_to_project: boolean } }) =>
        r.body.add_to_project
          ? problem(409, "output_review_unready", NO_SUMMARY_REVIEW.detail, undefined, {
              output_review_blockers: [NO_SUMMARY_REVIEW],
            })
          : problem(409, "inputs_outside_project", "PRT-000001 isn't in Kinase Atlas.", undefined, {
              entities: [{ id: PROTEIN_ID, hrid: "PRT-000001", type: "iki/protein.Protein" }],
            }),
    );
    const { user } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${SUMMARISE.name}`,
    );
    await waitFor(() => {
      expect(calls("GET", REVIEW_PATH)).toHaveLength(1);
    });
    await user.click(await screen.findByRole("button", { name: "Start run" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Add to Kinase Atlas?" });
    await user.click(within(dialog).getByRole("button", { name: "Add and start run" }));

    const notice = await screen.findByRole("region", {
      name: "This run can’t start until its results have a review procedure.",
    });
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
    await waitFor(() => {
      expect(notice).toHaveFocus();
    });
    // The closed dialog doesn't take focus back to Start.
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(notice).toHaveFocus();
  });
});

describe("an action's launch checks, before Start", () => {
  it("says what they'd refuse on the field they name, before Start, without moving focus", async () => {
    onVerification();
    await matchOnDifferingAlignment();
    const outcome = screen.getByRole("combobox", { name: "Outcome" });
    const reason = screen.getByRole("textbox", { name: /^Reason for overriding/ });

    await waitFor(() => {
      expect(reason).toHaveAccessibleDescription(new RegExp(OVERRIDE));
    }, SETTLED);
    expect(reason).toBeInvalid();
    // Heard once, politely, while focus stays where the person is.
    expect(screen.getByText(OVERRIDE, { selector: "[role=status]" })).toBeInTheDocument();
    expect(outcome).toHaveFocus();
    // Not Start's refusal: no summary, and nothing launched.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(calls("POST", VERIFY_RUNS)).toHaveLength(0);
    // The run Start would send, but nothing only Start sends.
    expect(calls("POST", VERIFY_CHECK).at(-1)?.body).toEqual({
      project: KINASE.id,
      inputs: { prep: PROTEIN_ID, alignment: SECOND_ID },
      params: { outcome: "match" },
      reason: "",
      add_to_project: false,
    });
  });

  it("clears the message once the checks pass, and asks once the person pauses", async () => {
    onVerification();
    const { user } = await matchOnDifferingAlignment();
    const reason = screen.getByRole("textbox", { name: /^Reason for overriding/ });
    await waitFor(() => {
      expect(reason).toBeInvalid();
    }, SETTLED);
    const asked = calls("POST", VERIFY_CHECK).length;

    await user.type(reason, "Second report explains it.");
    await waitFor(() => {
      expect(reason).toBeValid();
    }, SETTLED);
    expect(screen.queryByText(OVERRIDE)).toBeNull();
    expect(reason).not.toHaveAccessibleDescription(new RegExp(OVERRIDE));
    // One question for what was typed, not one a key.
    expect(calls("POST", VERIFY_CHECK).length - asked).toBe(1);
    expect(calls("POST", VERIFY_CHECK).at(-1)?.body).toMatchObject({
      params: { outcome: "match", override_reason: "Second report explains it." },
    });
    expect(reason).toHaveFocus();
  });

  it("shows only the latest answer, not one that comes after it", async () => {
    onVerification();
    let release: (() => void) | undefined;
    answer("POST " + VERIFY_CHECK, (r: { body: { params: Record<string, unknown> } }) => {
      const answered = refused(r.body) ?? { ok: true };
      // The first question, for a match without a reason, is answered last.
      if (release === undefined && r.body.params["outcome"] === "match") {
        return new Promise((resolve) => {
          release = () => {
            resolve(answered);
          };
        });
      }
      return answered;
    });
    const { user } = await matchOnDifferingAlignment();
    await waitFor(() => {
      expect(release).toBeDefined();
    }, SETTLED);
    const reason = screen.getByRole("textbox", { name: /^Reason for overriding/ });
    await user.type(reason, "Second report explains it.");
    await waitFor(() => {
      expect(calls("POST", VERIFY_CHECK).at(-1)?.body).toMatchObject({
        params: { override_reason: "Second report explains it." },
      });
    }, SETTLED);

    release?.();
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.queryByText(OVERRIDE)).toBeNull();
    expect(reason).toBeValid();
  });

  it("says nothing when the check itself fails, and Start still starts", async () => {
    onVerification();
    answer("POST " + VERIFY_CHECK, () => problem(500, "internal_error", "Something went wrong."));
    const { user, router } = await matchOnDifferingAlignment();
    const reason = screen.getByRole("textbox", { name: /^Reason for overriding/ });
    await user.type(reason, "Second report explains it.");
    await waitFor(() => {
      expect(calls("POST", VERIFY_CHECK).at(-1)?.body).toMatchObject({
        params: { override_reason: "Second report explains it." },
      });
    }, SETTLED);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Something went wrong.")).toBeNull();
    expect(reason).toBeValid();

    await user.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/runs/RUN-000001/");
    });
    expect(calls("POST", VERIFY_RUNS)).toHaveLength(1);
  });

  it("leaves Start's refusal as it was: on the field, which takes focus, with the summary", async () => {
    onVerification();
    const { user } = await matchOnDifferingAlignment();
    const reason = screen.getByRole("textbox", { name: /^Reason for overriding/ });
    await waitFor(() => {
      expect(reason).toBeInvalid();
    }, SETTLED);
    expect(reason).not.toHaveFocus();

    await user.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(screen.getByRole("alert")).toHaveTextContent("Check the highlighted fields.");
    expect(reason).toHaveAccessibleDescription(new RegExp(OVERRIDE));
    // Said once on the field: Start's, not the checks' as well, and not heard twice.
    expect(screen.getAllByText(OVERRIDE, { selector: ".field-error" })).toHaveLength(1);
    expect(screen.queryByText(OVERRIDE, { selector: "[role=status]" })).toBeNull();
    expect(calls("POST", VERIFY_RUNS)).toHaveLength(1);

    // Put right, it's the checks' answer for what changed that the form shows, summary and all.
    await user.type(reason, "Second report explains it.");
    await waitFor(() => {
      expect(reason).toBeValid();
    }, SETTLED);
    expect(screen.queryByText(OVERRIDE)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(calls("POST", VERIFY_RUNS)).toHaveLength(1);
  });

  it("isn't asked for an action without launch checks", async () => {
    onProject();
    const { user } = await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001&action=${ACTION.name}`,
    );
    const ph = await screen.findByRole("textbox", { name: /pH/ });
    await user.clear(ph);
    await user.type(ph, "7.4");
    await new Promise((resolve) => setTimeout(resolve, 600));
    expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs/check`)).toHaveLength(0);
  });

  it("isn't asked for several runs at once, which Start checks together", async () => {
    onProject();
    answer("GET /api/v1/actions", page([{ ...COMPUTE, has_launch_checks: true }]));
    await renderApp(
      `/projects/kinase-atlas/runs/new/?entities=PRT-000001,PRT-000002&action=${ACTION.name}`,
    );
    await screen.findByRole("button", { name: "Start 2 runs" });
    await new Promise((resolve) => setTimeout(resolve, 600));
    expect(calls("POST", `/api/v1/actions/${ACTION.name}/runs/check`)).toHaveLength(0);
  });
});
