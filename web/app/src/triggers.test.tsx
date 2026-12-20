/**
 * A project's calculations and triggers, against a fake API: which calculations are on,
 * and an Admin turning one off with a reason (ADR 0310); which triggers are on, as whom;
 * turning them on and off; and what they fired (ADR 0080).
 */

import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { KINASE, renderApp, withTypes } from "./entity-fixtures";
import { answer, calls, made, page, project, respond } from "./test-server";
import type { Schemas } from "@ikisci/sdk";

const OFF: Schemas["ProjectTriggerOut"] = {
  name: "iki/protein.predict_new_protein_structures",
  plugin: "iki/protein",
  label: "Predict each new protein's structure",
  description: null,
  event: ["created"],
  format: "",
  file_param: "",
  field: [],
  to: [],
  from: [],
  where: null,
  type: "iki/protein.Protein",
  schedule: "",
  timezone: "",
  action: "iki/protein.predict_structure",
  action_label: "Predict structure",
  input: "protein",
  related: {},
  params: {},
  tier: "backend",
  runs_as_account: false,
  enabled: false,
  enabled_by: null,
  enabled_at: null,
  run_as: null,
  next_run_at: null,
  run_as_choices: [],
  disabled_by: null,
  disabled_at: null,
  disabled_reason: "",
  last_fired_at: null,
  why_not_enable: null,
  can: { enable: true, disable: false },
};

const ON: Schemas["ProjectTriggerOut"] = {
  ...OFF,
  enabled: true,
  enabled_by: { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Admin" },
  enabled_at: "2026-03-14T09:00:00Z",
  last_fired_at: "2026-03-14T10:00:00Z",
  can: { enable: true, disable: true },
};

const RELAX: Schemas["ProjectTriggerOut"] = {
  ...OFF,
  name: "iki/protein.relax_changed_structures",
  label: "Relax changed structures",
  event: ["changed"],
  type: "iki/protein.ProteinStructure",
  field: ["coordinates", "chains"],
  action: "iki/protein.relax_structure",
  action_label: "Relax structure",
  tier: "container",
};

const ROBOT = { id: "00000000-0000-7000-8000-0000000000b7", name: "Nightly robot" };

const NIGHTLY: Schemas["ProjectTriggerOut"] = {
  ...OFF,
  name: "iki/protein.fetch_hemoglobin_nightly",
  label: "Fetch hemoglobin nightly",
  event: ["schedule"],
  type: "",
  schedule: "0 3 * * *",
  timezone: "Europe/Zurich",
  action: "iki/protein.fetch_proteins",
  action_label: "Fetch proteins",
  input: "",
  runs_as_account: true,
  run_as_choices: [{ id: "00000000-0000-7000-8000-0000000000b6", name: "Ingest bot" }, ROBOT],
};

const FIRING: Schemas["FiringOut"] = {
  enabled_by: null,
  id: "00000000-0000-7000-8000-0000000000f1",
  trigger: OFF.name,
  label: OFF.label,
  event: "created",
  entity: { id: "00000000-0000-7000-8000-0000000000e1", hrid: "PRT-000007", type: OFF.type },
  revision: 1,
  source: null,
  source_revision: null,
  by_reference: false,
  scheduled_for: null,
  since: null,
  state: "launched",
  related: null,
  run: { id: "00000000-0000-7000-8000-0000000000r9", hrid: "RUN-000009", status: "queued" },
  error: null,
  created_at: "2026-03-14T10:00:00Z",
  fired_at: "2026-03-14T10:00:01Z",
};

/** One that gives its runs what's related (ADR 0123): a tube's derived stock. */
const HOLD: Schemas["ProjectTriggerOut"] = {
  ...OFF,
  name: "iki/inventory.hold_derived_tubes",
  label: "Hold all stock derived from withdrawn stock",
  event: ["changed"],
  type: "iki/inventory.Container",
  field: ["on_hold"],
  to: [true],
  action: "iki/inventory.hold_withdrawn",
  action_label: "Hold stock derived from a withdrawn container",
  input: "source",
  related: {
    tubes: { direction: "downstream", depth: 10, edges: ["aliquot", "transfer"] },
  },
};

function must<T>(value: T | undefined): T {
  if (value === undefined) throw new Error("missing");
  return value;
}

function onProject(
  triggers: Schemas["ProjectTriggerOut"][],
  firings = [FIRING],
  calculations: Schemas["ProjectCalculationOut"][] = [],
): void {
  withTypes();
  answer("GET /api/v1/projects", page([project()]));
  answer(`GET /api/v1/projects/${KINASE.id}/calculations`, page(calculations));
  answer(`GET /api/v1/projects/${KINASE.id}/triggers`, page(triggers));
  answer(`GET /api/v1/projects/${KINASE.id}/trigger-firings`, page(firings));
}

describe("a project's triggers", () => {
  it("says what each fires, whether it's on and as whom", async () => {
    onProject([ON, RELAX]);
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Triggers" });
    const [first, second] = within(rows).getAllByRole("listitem");
    expect(first).toHaveTextContent(
      "Each new protein in Kinase Atlas starts a run of Predict structure.",
    );
    expect(first).toHaveTextContent(/On since .*, running as Alice Admin · last fired/);
    expect(within(must(first)).getByText("On")).toBeInTheDocument();
    expect(within(must(first)).getByRole("button", { name: "Run as me" })).toBeInTheDocument();
    expect(second).toHaveTextContent(
      "A change to a protein structure’s coordinates or chains in Kinase Atlas starts a run of " +
        "Relax structure, on the container tier: each waits for approval.",
    );
    expect(within(must(second)).getByText("Off")).toBeInTheDocument();
  });

  it("says a trigger's events, the values it watches and that conditions narrow it", async () => {
    onProject([
      {
        ...RELAX,
        event: ["created", "changed"],
        field: ["resolution"],
        from: ["low"],
        to: ["high", "atomic"],
        where: { field: "resolution", op: "lte", value: 3 },
      },
    ]);
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Triggers" });
    expect(within(rows).getByRole("listitem")).toHaveTextContent(
      "Each new protein structure, and each protein structure whose resolution changes from " +
        "low to high or atomic, that its conditions find, in Kinase Atlas starts a run of Relax " +
        "structure",
    );
  });

  it("names the record a firing's record refers to, when that's what changed", async () => {
    const structure = { id: "00000000-0000-7000-8000-0000000000e2", hrid: "PST-000002", type: "" };
    onProject(
      [ON],
      [
        {
          ...FIRING,
          event: "changed",
          entity: structure,
          source: FIRING.entity,
          by_reference: true,
        },
        { ...FIRING, id: "f2", event: "changed", entity: structure, by_reference: true },
      ],
    );
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    const firings = await screen.findByRole("list", { name: "Firings" });
    const [seen, hidden] = within(firings).getAllByRole("listitem");
    expect(seen).toHaveTextContent("PST-000002 refers to PRT-000007, which changed");
    expect(within(must(seen)).getByRole("link", { name: "PRT-000007" })).toHaveAttribute(
      "href",
      "/entities/PRT-000007/",
    );
    expect(hidden).toHaveTextContent("PST-000002 refers to a record you can’t read, which changed");
  });

  it("turns one on, saying it runs as you", async () => {
    onProject([OFF]);
    answer(`POST /api/v1/projects/${KINASE.id}/triggers/${OFF.name}/enable`, () => ({
      ...ON,
      can: { enable: false, disable: true },
    }));
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    await user.click(await screen.findByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(
      "Each new protein in Kinase Atlas will start a run of Predict structure, launched as you",
    );
    expect(dialog).toHaveTextContent("start without asking");
    await user.click(within(dialog).getByRole("button", { name: "Turn on" }));
    await waitFor(() => {
      expect(
        calls("POST", `/api/v1/projects/${KINASE.id}/triggers/${OFF.name}/enable`),
      ).toHaveLength(1);
    });
    expect(
      await screen.findByText("“Predict each new protein's structure” is on, and runs as you."),
    ).toBeInTheDocument();
  });

  it("says what else a trigger gives its runs, and how many each got", async () => {
    const held: Schemas["FiringOut"] = {
      ...FIRING,
      trigger: HOLD.name,
      label: HOLD.label,
      event: "changed",
      entity: { id: "00000000-0000-7000-8000-0000000000e2", hrid: "TUB-000001", type: HOLD.type },
      related: { tubes: 3 },
    };
    onProject([HOLD], [held]);
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Triggers" });
    expect(rows).toHaveTextContent(
      "Each run is also given, from Kinase Atlas: tubes, what was derived from it, up to 10 steps away",
    );
    const fired = await screen.findByRole("list", { name: "Firings" });
    expect(fired).toHaveTextContent("given 3 tubes");
    await user.click(within(rows).getByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(
      "Each run is also given what you can read in Kinase Atlas of: tubes,",
    );
    expect(dialog).toHaveTextContent("If there are more than its action takes");
  });

  it("turns one off", async () => {
    onProject([{ ...ON, can: { enable: false, disable: true } }]);
    answer(`POST /api/v1/projects/${KINASE.id}/triggers/${OFF.name}/disable`, () => OFF);
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    await user.click(await screen.findByRole("button", { name: "Turn off" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Runs it already started carry on");
    await user.click(within(dialog).getByRole("button", { name: "Turn off" }));
    await waitFor(() => {
      expect(
        calls("POST", `/api/v1/projects/${KINASE.id}/triggers/${OFF.name}/disable`),
      ).toHaveLength(1);
    });
  });

  it("says why Iki turned one off, and why you can't turn it on", async () => {
    onProject([
      {
        ...OFF,
        enabled_by: ON.enabled_by,
        enabled_at: ON.enabled_at,
        disabled_at: "2026-03-15T09:00:00Z",
        disabled_reason:
          "Alice Admin can no longer run `iki/protein.predict_structure` in Kinase Atlas.",
        why_not_enable:
          "Its runs would be launched as you, and you can't run backend-tier actions in this project.",
        can: { enable: false, disable: false },
      },
    ]);
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Triggers" });
    expect(rows).toHaveTextContent(/Iki turned it off .*: Alice Admin can no longer run/);
    expect(rows).toHaveTextContent("You can’t turn it on: Its runs would be launched as you");
    expect(within(rows).queryByRole("button")).not.toBeInTheDocument();
  });

  it("says when a scheduled one runs, as which service account", async () => {
    onProject([
      {
        ...NIGHTLY,
        enabled: true,
        enabled_by: ON.enabled_by,
        enabled_at: ON.enabled_at,
        run_as: ROBOT,
        next_run_at: "2026-03-15T02:00:00Z",
        can: { enable: true, disable: true },
      },
    ]);
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Triggers" });
    const [row] = within(rows).getAllByRole("listitem");
    expect(row).toHaveTextContent(
      "On the schedule 0 3 * * * (Europe/Zurich), it starts a run of Fetch proteins in Kinase Atlas.",
    );
    expect(row).toHaveTextContent(/running as Nightly robot on Alice Admin’s authority · next /);
    expect(within(must(row)).getByRole("button", { name: "Change" })).toBeInTheDocument();
  });

  it("turns a scheduled one on as the service account you choose", async () => {
    onProject([NIGHTLY]);
    const path = `/api/v1/projects/${KINASE.id}/triggers/${NIGHTLY.name}/enable`;
    answer(`POST ${path}`, () => ({ ...NIGHTLY, enabled: true, run_as: ROBOT }));
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    await user.click(await screen.findByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("as the service account you choose, on your authority");
    expect(dialog).toHaveTextContent("One never starts while the last is still running");
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "Runs as" }), ROBOT.name);
    await user.click(within(dialog).getByRole("button", { name: "Turn on" }));
    await waitFor(() => {
      expect(calls("POST", path)).toHaveLength(1);
    });
    expect(calls("POST", path)[0]?.body).toEqual({ run_as: ROBOT.id });
    expect(
      await screen.findByText("“Fetch hemoglobin nightly” is on, and runs as Nightly robot."),
    ).toBeInTheDocument();
  });

  it("lists a scheduled firing by the time it was for", async () => {
    onProject(
      [NIGHTLY],
      [
        {
          ...FIRING,
          trigger: NIGHTLY.name,
          label: NIGHTLY.label,
          event: "schedule",
          entity: null,
          revision: null,
          scheduled_for: "2026-03-14T02:00:00Z",
          since: "2026-03-13T02:00:00Z",
        },
        {
          ...FIRING,
          id: "f3",
          trigger: NIGHTLY.name,
          label: NIGHTLY.label,
          event: "schedule",
          entity: null,
          revision: null,
          scheduled_for: "2026-03-15T02:00:00Z",
          since: null,
          state: "skipped",
          run: null,
          error: { code: "still_running", message: "Its last run hadn't finished." },
        },
      ],
    );
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    const firings = await screen.findByRole("list", { name: "Firings" });
    const [launched, skipped] = within(firings).getAllByRole("listitem");
    expect(launched).toHaveTextContent(/Scheduled for .*since the run for/);
    expect(launched).not.toHaveTextContent("revision");
    expect(skipped).toHaveTextContent("Its last run hadn't finished.");
  });

  it("names the Admin each firing ran on, not whoever has the trigger now", async () => {
    const alice = { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Admin" };
    const bruno = { id: "00000000-0000-7000-8000-00000000b20c", name: "Bruno Admin" };
    onProject(
      [{ ...ON, enabled_by: bruno }],
      [
        { ...FIRING, enabled_by: alice },
        { ...FIRING, id: "f2", enabled_by: null },
        { ...FIRING, id: "f3", enabled_by: null, state: "pending", run: null, fired_at: null },
      ],
    );
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    expect(await screen.findByText(/running as Bruno Admin/)).toBeInTheDocument();
    const firings = await screen.findByRole("list", { name: "Firings" });
    const [handedOver, unknown, pending] = within(firings).getAllByRole("listitem");
    expect(handedOver).toHaveTextContent("RUN-000009 · on Alice Admin’s authority");
    expect(handedOver).not.toHaveTextContent("Bruno");
    expect(unknown).toHaveTextContent("RUN-000009 · the Admin who authorised it isn’t recorded");
    expect(unknown).not.toHaveTextContent("Bruno");
    expect(pending).not.toHaveTextContent(/authority|authorised/);
  });

  it("lists what they fired, and narrows it to one trigger", async () => {
    onProject(
      [ON],
      [
        FIRING,
        {
          ...FIRING,
          id: "f2",
          state: "failed",
          run: null,
          error: { code: "invalid", message: "Its run couldn't start: no." },
        },
      ],
    );
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    const firings = await screen.findByRole("list", { name: "Firings" });
    const [launched, failed] = within(firings).getAllByRole("listitem");
    expect(within(must(launched)).getByRole("link", { name: "PRT-000007" })).toHaveAttribute(
      "href",
      "/entities/PRT-000007/",
    );
    expect(launched).toHaveTextContent("PRT-000007 was created");
    expect(within(must(launched)).getByRole("link", { name: "RUN-000009" })).toHaveAttribute(
      "href",
      "/runs/RUN-000009/",
    );
    expect(within(must(launched)).getByText("Launched")).toBeInTheDocument();
    expect(failed).toHaveTextContent("Its run couldn't start: no.");
    expect(within(must(failed)).getByText("Failed")).toBeInTheDocument();

    await user.selectOptions(screen.getByRole("combobox", { name: "Trigger" }), ON.label);
    await waitFor(() => {
      expect(
        calls("GET", `/api/v1/projects/${KINASE.id}/trigger-firings`).at(-1)?.query.get("trigger"),
      ).toBe(ON.name);
    });
  });
});

/** One that fires as another project sends the project a request (ADR 0232). */
const RANKING: Schemas["ProjectTriggerOut"] = {
  ...OFF,
  name: "acme/request_priority.rank_arriving_requests",
  plugin: "acme/request_priority",
  label: "Rank requests as they arrive",
  event: ["received"],
  type: "iki/requests.Request",
  action: "acme/request_priority.rank_requests",
  action_label: "Rank requests by project",
  input: "requests",
  runs_as_account: true,
  run_as_choices: [ROBOT],
};

/** A lab's trigger on its own subtype that runs Protein's structure prediction (ADR 0298). */
const NANOBODIES: Schemas["ProjectTriggerOut"] = {
  ...OFF,
  name: "acme/nanobodies.predict_new_nanobodies",
  plugin: "acme/nanobodies",
  label: "Predict new nanobodies",
  type: "acme/nanobodies.Nanobody",
};

describe("a trigger that runs another plugin's action", () => {
  it("says whose action it runs, in its row and before it's turned on", async () => {
    onProject([NANOBODIES], []);
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Triggers" });
    const [row] = within(rows).getAllByRole("listitem");
    expect(row).toHaveTextContent("starts a run of Predict structure, from the iki/protein plugin");
    await user.click(await screen.findByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(
      "Predict structure is an action of the iki/protein plugin. Its runs are that plugin’s, as it declares them",
    );
  });

  it("says nothing of the kind for its own plugin's action", async () => {
    onProject([OFF], []);
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Triggers" });
    const [row] = within(rows).getAllByRole("listitem");
    expect(row).not.toHaveTextContent("from the iki/protein plugin");
    await user.click(await screen.findByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).not.toHaveTextContent("is an action of the");
  });
});

describe("a trigger on a request's arrival", () => {
  it("runs as the service account you choose, on your authority", async () => {
    onProject([RANKING], []);
    const path = `/api/v1/projects/${KINASE.id}/triggers/${RANKING.name}/enable`;
    answer(`POST ${path}`, () => ({ ...RANKING, enabled: true, run_as: ROBOT }));
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Triggers" });
    const [row] = within(rows).getAllByRole("listitem");
    expect(row).toHaveTextContent(
      /^Rank requests as they arrive.*another project sends to Kinase Atlas starts a run of Rank requests by project\./,
    );
    await user.click(await screen.findByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("as the service account you choose, on your authority");
    expect(dialog).toHaveTextContent("Another project sent the request");
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "Runs as" }), ROBOT.name);
    await user.click(within(dialog).getByRole("button", { name: "Turn on" }));
    await waitFor(() => {
      expect(calls("POST", path)).toHaveLength(1);
    });
    expect(calls("POST", path)[0]?.body).toEqual({ run_as: ROBOT.id });
    expect(
      await screen.findByText("“Rank requests as they arrive” is on, and runs as Nightly robot."),
    ).toBeInTheDocument();
  });

  it("lists a firing by the request that arrived", async () => {
    onProject(
      [
        {
          ...RANKING,
          enabled: true,
          run_as: ROBOT,
          enabled_by: ON.enabled_by,
          enabled_at: ON.enabled_at,
        },
      ],
      [
        {
          ...FIRING,
          trigger: RANKING.name,
          label: RANKING.label,
          event: "received",
          entity: { id: FIRING.entity?.id ?? "", hrid: "SEQ-000041", type: RANKING.type },
        },
      ],
    );
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    expect(await screen.findByText(/arrived/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "SEQ-000041" })).toBeInTheDocument();
  });
});

/** A lot's concentration, worked out from its absorbance and its protein's coefficient. */
const LOT_CONCENTRATION: Schemas["ProjectCalculationOut"] = {
  name: "iki/protein.compute_protein_lot",
  plugin: "iki/protein",
  label: "Compute a protein lot's concentration",
  description: null,
  type: "iki/protein.Protein",
  input: "lot",
  reads: ["a280", "path_length", "protein.extinction_coefficient_reduced"],
  writes: ["concentration"],
  recheck: null,
  registry: false,
  tier: "backend",
  enabled: true,
  revision: null,
  changed_by: null,
  changed_at: null,
  reason: "",
  flagged: 0,
  can: { disable: true, enable: false },
};

const ALICE = { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Admin" };

describe("a project's calculations", () => {
  it("says what each works out from, and that it's on", async () => {
    onProject(
      [],
      [],
      [{ ...LOT_CONCENTRATION, flagged: 2, can: { disable: false, enable: false } }],
    );
    await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Calculations" });
    const [row] = within(rows).getAllByRole("listitem");
    expect(row).toHaveTextContent(
      "Works out each protein’s concentration from its a280, its path length and its protein’s " +
        "extinction coefficient reduced, from the iki/protein plugin.",
    );
    expect(row).toHaveTextContent(
      "On, as in every project · 2 records wait to be worked out again",
    );
    expect(within(must(row)).queryByRole("button")).not.toBeInTheDocument();
  });

  it("turns one off with a reason, from the setting as it was read", async () => {
    const reason = "The plate reader reports concentrations directly this month";
    const path = `/api/v1/projects/${KINASE.id}/calculations/${LOT_CONCENTRATION.name}/disable`;
    onProject([], [], [LOT_CONCENTRATION]);
    answer(`POST ${path}`, () => ({
      ...LOT_CONCENTRATION,
      enabled: false,
      revision: 1,
      changed_by: ALICE,
      changed_at: "2026-11-28T09:00:00Z",
      reason,
      can: { disable: false, enable: true },
    }));
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Calculations" });
    await user.click(within(rows).getByRole("button", { name: "Turn off" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Changes to what it reads still flag the records");
    const confirm = within(dialog).getByRole("button", { name: "Turn off" });
    expect(confirm).toHaveAttribute("aria-disabled", "true");
    await user.type(within(dialog).getByRole("textbox", { name: /Why turn it off here/ }), reason);
    await user.click(confirm);
    await waitFor(() => {
      expect(calls("POST", path)).toHaveLength(1);
    });
    const [sent] = calls("POST", path);
    // Never changed here: made with If-None-Match: *, so a change meanwhile refuses it.
    expect(sent?.headers.get("If-None-Match")).toBe("*");
    expect(sent?.body).toEqual({ reason });
    expect(
      await screen.findByText("“Compute a protein lot's concentration” is off in Kinase Atlas."),
    ).toBeInTheDocument();
  });

  it("turns one on again from its setting's revision", async () => {
    const off = {
      ...LOT_CONCENTRATION,
      enabled: false,
      revision: 3,
      changed_by: ALICE,
      changed_at: "2026-11-28T09:00:00Z",
      reason: "Checking the coefficients",
      can: { disable: false, enable: true },
    };
    const path = `/api/v1/projects/${KINASE.id}/calculations/${off.name}/enable`;
    onProject([], [], [off]);
    answer(`POST ${path}`, () =>
      respond(412, {
        status: 412,
        code: "stale",
        title: "Stale",
        detail: "Someone changed it.",
        type: "about:blank",
      }),
    );
    const { user } = await renderApp("/projects/kinase-atlas/automation/triggers/");
    const rows = await screen.findByRole("list", { name: "Calculations" });
    expect(rows).toHaveTextContent("Alice Admin turned it off");
    expect(rows).toHaveTextContent(": Checking the coefficients");
    await user.click(within(rows).getByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Turn on" }));
    await waitFor(() => {
      expect(calls("POST", path)).toHaveLength(1);
    });
    expect(made(must(calls("POST", path)[0]))).toEqual({ "If-Match": '"3"' });
  });
});
