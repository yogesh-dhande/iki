/**
 * People in records (ADR 0122) against a fake API: whom a record names and taking it,
 * whose work it is in its state fields' states (ADR 0125), My work, finding records by
 * whom they name, and reassigning many from the grid.
 */

import type { Schemas } from "@ikisci/sdk";
import { act, screen, waitFor, within } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { entity, field, KINASE, nth, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { ME as SEARCHER, searchWords, validateFilters } from "./filters";
import { narrowNameable } from "./people";
import { answer, calls, FakeEventSource, ME, page, problem, type Sent } from "./test-server";

const SAMPLE_ID = "00000000-0000-7000-8000-00000000e601";
const ANA = "00000000-0000-7000-8000-0000000000a1";
const BO = "00000000-0000-7000-8000-0000000000b0";

const RECEIVED: Schemas["StateOut"] = {
  name: "received",
  label: "Received",
  description: null,
  set_by: ["iki/lims.analyst"],
  locks: false,
  blocks_amount: false,
  reason: null,
  signatures: [],
};
const IN_TESTING: Schemas["StateOut"] = { ...RECEIVED, name: "in_testing", label: "In testing" };
const IN_REVIEW: Schemas["StateOut"] = { ...RECEIVED, name: "in_review", label: "In review" };

const STATUS = field({
  name: "status",
  label: "Status",
  type: "state",
  plugin: "iki/lims",
  initial: "received",
  states: [RECEIVED, IN_TESTING, IN_REVIEW],
});

const ANALYST = field({
  name: "analyst",
  label: "Analyst",
  type: "person",
  role: "iki/lims.analyst",
  role_label: "Analyst",
  assignment: true,
  assignment_field: "status",
  assignment_states: ["received", "in_testing"],
});
const REVIEWER = field({
  name: "reviewer",
  label: "Reviewer",
  type: "person",
  role: "iki/lims.reviewer",
  role_label: "Reviewer",
  assignment: true,
  assignment_field: "status",
  assignment_states: ["in_review"],
});

const SAMPLE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/lims.Sample",
  plugin: "iki/lims",
  label: "Sample",
  label_plural: "Samples",
  description: null,
  hrid_prefix: "SMP",
  identity: [],
  fields: [nth(PROTEIN.fields, 0), STATUS, ANALYST, REVIEWER],
};

function person(id: string, name: string, email: string | null = null): Schemas["PersonOut"] {
  return { id, name, email, active: true };
}

function sample(overrides: Partial<Schemas["EntityOut"]> = {}): Schemas["EntityOut"] {
  return entity({
    id: SAMPLE_ID,
    hrid: "SMP-000001",
    type: "iki/lims.Sample",
    title: "Lot 7",
    revision: 2,
    values: { name: "Lot 7", status: "in_testing", analyst: ANA, reviewer: null },
    people: { [ANA]: person(ANA, "Ana Lima", "ana@example.com") },
    needs_reassigning: [],
    can: {
      edit: true,
      correct: false,
      edit_amount: false,
      draw: false,
      take: [],
      states: {},
      sign: [],
    },
    ...overrides,
  });
}

function onSample(found: Schemas["EntityOut"] = sample()): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
  answer("GET /api/v1/entities/SMP-000001", found);
  answer("GET /api/v1/entities/SMP-000001/provenance", {});
  answer("GET /api/v1/entities/SMP-000001/projects", page([]));
}

describe("whom a record names", () => {
  it("shows its assignees, whose work it is now, and who needs replacing", async () => {
    onSample(
      sample({
        values: { name: "Lot 7", status: "in_testing", analyst: ANA, reviewer: BO },
        people: {
          [ANA]: person(ANA, "Ana Lima", "ana@example.com"),
          [BO]: { ...person(BO, "Bo Chen"), active: false },
        },
        needs_reassigning: [{ field: "reviewer", person: BO, why: "They were deactivated." }],
      }),
    );
    await renderApp("/entities/SMP-000001/");
    const card = await screen.findByRole("region", { name: "Assigned" });
    const rows = within(card).getAllByRole("listitem");
    expect(nth(rows, 0)).toHaveTextContent("Analyst: Ana Lima");
    expect(nth(rows, 0)).toHaveTextContent("Their work now: its Status is In testing.");
    expect(nth(rows, 1)).toHaveTextContent("Reviewer: Bo Chen (deactivated) Needs reassigning");
    expect(nth(rows, 1)).toHaveTextContent("Their work once its Status is In review.");
    expect(within(card).getByRole("note")).toHaveTextContent(
      "Bo Chen (deactivated) can’t be Reviewer any more (They were deactivated.)",
    );
  });

  it("lets someone with the field's lab role take open work", async () => {
    onSample(
      sample({
        values: { name: "Lot 7", status: "in_review", analyst: ANA, reviewer: null },
        can: {
          edit: true,
          correct: false,
          edit_amount: false,
          draw: false,
          take: ["reviewer"],
          states: {},
          sign: [],
        },
      }),
    );
    const taken = sample({
      revision: 3,
      values: { name: "Lot 7", status: "in_review", analyst: ANA, reviewer: ME.id },
      people: {
        [ANA]: person(ANA, "Ana Lima", "ana@example.com"),
        [ME.id]: person(ME.id, ME.name, ME.email),
      },
      can: {
        edit: true,
        correct: false,
        edit_amount: false,
        draw: false,
        take: [],
        states: {},
        sign: [],
      },
    });
    answer(`POST /api/v1/entities/${SAMPLE_ID}/take`, taken);
    const { user } = await renderApp("/entities/SMP-000001/");
    const card = await screen.findByRole("region", { name: "Assigned" });
    await user.click(within(card).getByRole("button", { name: "Take it as Reviewer" }));
    expect(await screen.findByText("SMP-000001 is yours, as Reviewer.")).toBeInTheDocument();
    const sent = calls("POST", `/api/v1/entities/${SAMPLE_ID}/take`);
    expect(sent.at(-1)?.body).toEqual({ field: "reviewer" });
    expect(sent.at(-1)?.headers.get("If-Match")).toBe('"2"');
  });

  it("asks for the reason Iki refuses a take without, then takes it with one", async () => {
    const open = sample({
      values: { name: "Lot 7", status: "in_review", analyst: ANA, reviewer: null },
    });
    onSample({ ...open, can: { ...open.can, take: ["reviewer"] } });
    const refused = "Give a reason for changing a saved value on this record.";
    answer(
      `POST /api/v1/entities/${SAMPLE_ID}/take`,
      problem(422, "validation_failed", refused, [{ pointer: "#/reason", detail: refused }]),
    );
    const { user } = await renderApp("/entities/SMP-000001/");
    const card = await screen.findByRole("region", { name: "Assigned" });
    await user.click(within(card).getByRole("button", { name: "Take it as Reviewer" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Take SMP-000001 as Reviewer?",
    });
    expect(within(card).queryByText("Check the highlighted fields.")).not.toBeInTheDocument();
    answer(`POST /api/v1/entities/${SAMPLE_ID}/take`, sample({ revision: 3 }));
    await user.type(
      within(dialog).getByRole("textbox", { name: "Reason" }),
      "Covering review while Bo Chen is away.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Take it" }));
    expect(await screen.findByText("SMP-000001 is yours, as Reviewer.")).toBeInTheDocument();
    expect(calls("POST", `/api/v1/entities/${SAMPLE_ID}/take`).map((c) => c.body)).toEqual([
      { field: "reviewer" },
      { field: "reviewer", reason: "Covering review while Bo Chen is away." },
    ]);
  });
});

describe("naming someone", () => {
  it("picks from the project's people with the field's role", async () => {
    onSample();
    answer(`GET /api/v1/entities/SMP-000001/provenance`, {});
    answer(`GET /api/v1/entities/SMP-000001/projects`, page([]));
    answer(
      `GET /api/v1/projects/${KINASE.id}/people`,
      page([{ id: BO, name: "Bo Chen", email: "bo@example.com" }]),
    );
    answer(`PATCH /api/v1/entities/${SAMPLE_ID}`, sample({ revision: 3 }));
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    const picker = await screen.findByRole("combobox", { name: /^Reviewer/ });
    expect(picker).toHaveAccessibleDescription(
      /^Type a name or email address: someone with the Reviewer role in this project\./,
    );
    await user.type(picker, "Bo");
    await user.click(await screen.findByRole("option", { name: /Bo Chen/ }));
    const asked = calls("GET", `/api/v1/projects/${KINASE.id}/people`);
    expect(asked.at(-1)?.query.get("role")).toBe("iki/lims.reviewer");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 3 of SMP-000001.");
    const sent = calls("PATCH", `/api/v1/entities/${SAMPLE_ID}`);
    expect(sent.at(-1)?.body).toEqual({ values: { reviewer: BO }, reason: "" });
  });
});

describe("suggesting people as they're typed", () => {
  const ana = { id: ANA, name: "Ana Lima", email: "ana@example.com" };
  const bo = { id: BO, name: "Bo Chen", email: "bo@example.com" };
  const cy = { id: `${BO.slice(0, -1)}c`, name: "Cy Bolt", email: "cy@example.com" };

  it("works out the server's answer from a whole earlier one, in its order", () => {
    // Those starting with the text first ("Bolt" starts a word), then by name.
    expect(narrowNameable(page([ana, bo, cy]), "", "bo")).toEqual(page([bo, cy]));
    expect(narrowNameable(page([cy, bo]), "b", "BO ")).toEqual(page([bo, cy]));
    expect(narrowNameable(page([ana, bo, cy]), "", "lima")).toEqual(page([ana]));
    expect(narrowNameable(page([ana, bo, cy]), "", "example")).toEqual(page([ana, bo, cy]));
    expect(narrowNameable(page([ana, bo, cy]), "", "zed")).toEqual(page([]));
  });

  it("doesn't guess when the earlier answer can't hold everyone who matches", () => {
    // Other text, not more of it: people it left out may match.
    expect(narrowNameable(page([bo]), "bo", "b")).toBeUndefined();
    expect(narrowNameable(page([bo]), "bo", "ana")).toBeUndefined();
    // Not the last page: others may match too, however few this one holds.
    expect(narrowNameable({ items: [bo], next_cursor: "more" }, "", "bo")).toBeUndefined();
  });

  it("shows only those matching what's typed, which stay put when the server answers", async () => {
    onSample();
    let release = (): void => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    answer(`GET /api/v1/projects/${KINASE.id}/people`, async (call: Sent) => {
      if (!call.query.get("q")) return page([ana, bo, cy]);
      await held;
      return narrowNameable(page([ana, bo, cy]), "", call.query.get("q") ?? "");
    });
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    const picker = await screen.findByRole("combobox", { name: /^Reviewer/ });
    await user.click(picker);
    await screen.findByRole("option", { name: /Ana Lima/ });
    await user.type(picker, "bo");
    // The server hasn't answered "bo" yet, and Ana, who doesn't match, is gone already.
    const shown = screen.getAllByRole("option");
    expect(shown.map((o) => o.textContent)).toEqual([
      "Bo Chen bo@example.com",
      "Cy Bolt cy@example.com",
    ]);
    expect(screen.queryByText("Searching…")).not.toBeInTheDocument();
    await act(async () => {
      release();
      await held;
    });
    await waitFor(() => {
      expect(calls("GET", `/api/v1/projects/${KINASE.id}/people`).at(-1)?.query.get("q")).toBe(
        "bo",
      );
    });
    // The same options, in the same place: none moved under the pointer.
    expect(screen.getAllByRole("option")).toEqual(shown);
    await user.click(screen.getByRole("option", { name: /Bo Chen/ }));
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(picker).toHaveValue("Bo Chen (bo@example.com)");
  });

  it("closes on Escape, keeping what's typed, and clears it on leaving if nobody's chosen", async () => {
    onSample();
    answer(`GET /api/v1/projects/${KINASE.id}/people`, (call: Sent) =>
      narrowNameable(page([ana, bo, cy]), "", call.query.get("q") ?? ""),
    );
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    const picker = await screen.findByRole("combobox", { name: /^Reviewer/ });
    await user.type(picker, "bo");
    expect(await screen.findByRole("option", { name: /Bo Chen/ })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(picker).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(picker).toHaveValue("bo");
    await user.tab();
    expect(picker).toHaveValue("");
    expect(picker).toHaveAttribute("aria-expanded", "false");
  });

  it("says it's searching, rather than show people another text found", async () => {
    onSample();
    const many = Array.from({ length: 20 }, (_, i) => ({
      id: `${BO.slice(0, -2)}${String(10 + i)}`,
      name: `Person ${String(10 + i)}`,
      email: `p${String(10 + i)}@example.com`,
    }));
    answer(`GET /api/v1/projects/${KINASE.id}/people`, async (call: Sent) => {
      if (!call.query.get("q")) return { items: many, next_cursor: "more" };
      return new Promise(() => undefined);
    });
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    const picker = await screen.findByRole("combobox", { name: /^Reviewer/ });
    await user.click(picker);
    await screen.findByRole("option", { name: /Person 10/ });
    await user.type(picker, "bo");
    expect(await screen.findByText("Searching…")).toBeInTheDocument();
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
  });
});

describe("My work", () => {
  it("lists what's assigned to you, soonest due first, and filters it", async () => {
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer(
      "GET /api/v1/me/work-items",
      page([
        { entity: sample(), fields: ["analyst"], due: "2020-01-02" },
        {
          entity: sample({ id: `${SAMPLE_ID.slice(0, -1)}2`, hrid: "SMP-000002", title: "Lot 8" }),
          fields: ["analyst"],
          due: null,
        },
      ]),
    );
    const { router, user } = await renderApp("/work/");
    const list = await screen.findByRole("list", { name: "Your work" });
    const rows = within(list).getAllByRole("listitem");
    expect(nth(rows, 0)).toHaveTextContent("Lot 7 (SMP-000001) In testing Overdue");
    expect(nth(rows, 0)).toHaveTextContent("You’re its Analyst · Due");
    expect(within(nth(rows, 1)).queryByText("Overdue")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Assigned to me" })).toHaveAttribute(
      "aria-current",
      "page",
    );

    await user.selectOptions(screen.getByRole("combobox", { name: "Type" }), "Samples");
    await user.selectOptions(screen.getByRole("combobox", { name: "State" }), "Status: In testing");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        type: "iki/lims.Sample",
        state: "status.in_testing",
      });
    });
    const sent = calls("GET", "/api/v1/me/work-items");
    expect(sent.at(-1)?.query.getAll("type")).toEqual(["iki/lims.Sample"]);
    expect(sent.at(-1)?.query.getAll("state")).toEqual(["status.in_testing"]);
    expect(sent.at(-1)?.query.get("sort")).toBe("due");
  });

  it("asks why before taking work whose field needs a reason, and never sends a blank one", async () => {
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
    answer("GET /api/v1/projects", page([KINASE]));
    const open = sample({
      values: { name: "Lot 7", status: "in_review", analyst: ANA, reviewer: null },
    });
    answer(
      "GET /api/v1/me/open-work-items",
      page([
        {
          entity: { ...open, can: { ...open.can, take_reason_required: ["reviewer"] } },
          fields: ["reviewer"],
          due: null,
        },
      ]),
    );
    answer(`POST /api/v1/entities/${SAMPLE_ID}/take`, sample({ revision: 3 }));
    const { user } = await renderApp("/work/?open=true");
    const list = await screen.findByRole("list", { name: "Open work" });
    await user.click(within(list).getByRole("button", { name: "Take SMP-000001 as Reviewer" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Take SMP-000001 as Reviewer?",
    });
    expect(dialog).toHaveTextContent("You’ll be its Reviewer. This change to it needs a reason.");
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await user.type(reason, "   ");
    await user.click(within(dialog).getByRole("button", { name: "Take it" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(
      "Give a reason for this change. Why, for the record. It’s kept in its history.",
    );
    expect(calls("POST", `/api/v1/entities/${SAMPLE_ID}/take`)).toEqual([]);
    await user.clear(reason);
    await user.type(reason, "Bo Chen left; I review lot 7 from today.");
    await user.click(within(dialog).getByRole("button", { name: "Take it" }));
    expect(await screen.findByText("SMP-000001 is yours, as Reviewer.")).toBeInTheDocument();
    expect(calls("POST", `/api/v1/entities/${SAMPLE_ID}/take`).map((c) => c.body)).toEqual([
      { field: "reviewer", reason: "Bo Chen left; I review lot 7 from today." },
    ]);
  });

  it("offers work open to your lab roles to take", async () => {
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer(
      "GET /api/v1/me/open-work-items",
      page([
        {
          entity: sample({
            values: { name: "Lot 7", status: "in_review", analyst: ANA, reviewer: null },
          }),
          fields: ["reviewer"],
          due: null,
        },
      ]),
    );
    answer(`POST /api/v1/entities/${SAMPLE_ID}/take`, sample({ revision: 3 }));
    const { user } = await renderApp("/work/?open=true");
    const list = await screen.findByRole("list", { name: "Open work" });
    expect(list).toHaveTextContent("Open as Reviewer");
    await user.click(within(list).getByRole("button", { name: "Take SMP-000001 as Reviewer" }));
    expect(await screen.findByText("SMP-000001 is yours, as Reviewer.")).toBeInTheDocument();
  });

  describe("after events were missed", () => {
    afterEach(() => {
      vi.unstubAllGlobals();
    });

    it.each(["resync", "ready"])(
      "reads it again on %s, so work reassigned meanwhile goes",
      async (event) => {
        FakeEventSource.opened = [];
        vi.stubGlobal("EventSource", FakeEventSource);
        withTypes();
        answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
        answer("GET /api/v1/projects", page([KINASE]));
        let work = [{ entity: sample(), fields: ["analyst"], due: null }];
        answer("GET /api/v1/me/work-items", () => page(work));
        await renderApp("/work/");
        const list = await screen.findByRole("list", { name: "Your work" });
        expect(within(list).getAllByRole("listitem")).toHaveLength(1);
        const stream = FakeEventSource.current();
        expect(stream).toBeDefined();

        // Reassigned while the server dropped this tab's events (or its stream was down):
        // no `work` event comes.
        work = [];
        act(() => {
          stream?.send(event, event === "ready" ? { unread: 0 } : {});
        });
        expect(
          await screen.findByRole("heading", { name: "Nothing’s assigned to you" }),
        ).toBeInTheDocument();
      },
    );
  });

  it("says when nothing is yours", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/me/work-items", page([]));
    await renderApp("/work/");
    expect(
      await screen.findByRole("heading", { name: "Nothing’s assigned to you" }),
    ).toBeInTheDocument();
  });
});

describe("finding records by whom they name", () => {
  it("reads people's words in the search box as conditions", () => {
    expect(searchWords("assigned:me lot 7")).toEqual({
      text: "lot 7",
      conditions: [{ field: "assigned", op: "eq", value: SEARCHER }],
    });
    expect(searchWords("assigned:none needs:reassigning").conditions).toEqual([
      { field: "assigned", op: "is_set", value: false },
      { field: "needs_reassigning", op: "eq", value: true },
    ]);
    expect(searchWords("reviewer:@ana@example.com").conditions).toEqual([
      { field: "reviewer", op: "eq", value: "ana@example.com" },
    ]);
    // Anything else is text, as typed.
    expect(searchWords("http://x ratio:1:2 @ana")).toEqual({
      text: "http://x ratio:1:2 @ana",
      conditions: [],
    });
  });

  it("keeps “is me” in the address, for whoever opens it", () => {
    const filters = [{ field: "analyst", op: "eq", value: SEARCHER }];
    expect(validateFilters(filters)).toEqual(filters);
  });
});

describe("reassigning from the grid", () => {
  const sizes = { clientHeight: 600, clientWidth: 1000, offsetHeight: 600, offsetWidth: 1000 };
  const saved: Record<string, PropertyDescriptor | undefined> = {};
  beforeAll(() => {
    for (const [name, value] of Object.entries(sizes)) {
      saved[name] = Object.getOwnPropertyDescriptor(HTMLElement.prototype, name);
      Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get: () => value });
    }
  });
  afterAll(() => {
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(HTMLElement.prototype, name, descriptor);
    }
  });

  it("names someone in the picked records, and says what it left as it was", async () => {
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
    answer("GET /api/v1/projects", page([KINASE]));
    const second = sample({ id: `${SAMPLE_ID.slice(0, -1)}2`, hrid: "SMP-000002", revision: 4 });
    answer(
      "POST /api/v1/entities/search",
      page([
        sample({ needs_reassigning: [{ field: "analyst", person: ANA, why: "They left." }] }),
        second,
      ]),
    );
    answer(
      `GET /api/v1/projects/${KINASE.id}/people`,
      page([{ id: BO, name: "Bo Chen", email: "bo@example.com" }]),
    );
    answer("POST /api/v1/entities/assign", {
      changed: [SAMPLE_ID],
      skipped: [{ entity: second.id, hrid: "SMP-000002", why: "Its state locks it." }],
      group: "g1",
    });
    const { user } = await renderApp("/projects/kinase-atlas/entities/?type=iki/lims.Sample");
    const grid = await screen.findByRole("table", { name: "2 samples" });
    const rows = within(grid).getAllByRole("row");
    expect(nth(rows, 1)).toHaveTextContent("Ana LimaNeeds reassigning");
    await user.click(within(nth(rows, 1)).getByRole("checkbox"));
    await user.click(within(nth(rows, 2)).getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Reassign" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Reassign 2 samples" });
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "Field" }), "Analyst");
    await user.type(within(dialog).getByRole("combobox", { name: /^Analyst/ }), "Bo");
    await user.click(await screen.findByRole("option", { name: /Bo Chen/ }));
    await user.type(within(dialog).getByRole("textbox", { name: /Reason/ }), "Ana left");
    await user.click(within(dialog).getByRole("button", { name: "Reassign" }));
    const done = await screen.findByRole("alertdialog", { name: "Reassigned 1 of 2" });
    expect(done).toHaveTextContent("SMP-000002: Its state locks it.");
    expect(calls("POST", "/api/v1/entities/assign").at(-1)?.body).toEqual({
      entities: [SAMPLE_ID, second.id],
      expected_revisions: { [SAMPLE_ID]: 2, [second.id]: 4 },
      field: "analyst",
      person: BO,
      op: "set",
      reason: "Ana left",
    });
  });

  it("asks why a regulated record's saved person changes, not why one is added", async () => {
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
    answer("GET /api/v1/projects", page([KINASE]));
    const can = { ...sample().can, correction_reason_required: true };
    const second = `${SAMPLE_ID.slice(0, -1)}2`;
    answer(
      "POST /api/v1/entities/search",
      page([
        sample({ can }),
        sample({
          id: second,
          hrid: "SMP-000002",
          can,
          values: { ...sample().values, analyst: null },
        }),
      ]),
    );
    answer(
      `GET /api/v1/projects/${KINASE.id}/people`,
      page([{ id: BO, name: "Bo Chen", email: "bo@example.com" }]),
    );
    answer("POST /api/v1/entities/assign", { changed: [second], skipped: [], group: "g1" });
    const { user } = await renderApp("/projects/kinase-atlas/entities/?type=iki/lims.Sample");
    const rows = within(await screen.findByRole("table", { name: "2 samples" })).getAllByRole(
      "row",
    );
    const reassign = async (...picked: number[]) => {
      for (const n of picked) await user.click(within(nth(rows, n)).getByRole("checkbox"));
      await user.click(screen.getByRole("button", { name: "Reassign" }));
      const dialog = await screen.findByRole("alertdialog", { name: /^Reassign / });
      await user.selectOptions(within(dialog).getByRole("combobox", { name: "Field" }), "Analyst");
      await user.type(within(dialog).getByRole("combobox", { name: /^Analyst/ }), "Bo");
      await user.click(await screen.findByRole("option", { name: /Bo Chen/ }));
      return { dialog, reason: within(dialog).getByRole("textbox", { name: /^Reason/ }) };
    };
    const { dialog, reason } = await reassign(1, 2);
    expect(reason).toBeRequired();
    expect(reason).toHaveAccessibleDescription(
      "This changes saved values on SMP-000001, which is regulated. Your reason is kept in each one’s history.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Reassign" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(/^Give a reason for these changes\./);
    expect(calls("POST", "/api/v1/entities/assign")).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));

    // Only the record that names nobody yet: a first fill.
    const only = await reassign(1);
    expect(only.reason).not.toBeRequired();
    await user.click(within(only.dialog).getByRole("button", { name: "Reassign" }));
    await waitFor(() => {
      expect(calls("POST", "/api/v1/entities/assign")).toHaveLength(1);
    });
  });

  it("assigns nothing if a picked record changed, and reassigns once the selection is refreshed", async () => {
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
    answer("GET /api/v1/projects", page([KINASE]));
    const first = sample();
    const second = sample({ id: `${SAMPLE_ID.slice(0, -1)}2`, hrid: "SMP-000002", revision: 4 });
    answer("POST /api/v1/entities/search", page([first, second]));
    answer(
      `GET /api/v1/projects/${KINASE.id}/people`,
      page([{ id: BO, name: "Bo Chen", email: "bo@example.com" }]),
    );
    answer(
      "POST /api/v1/entities/assign",
      problem(
        412,
        "stale",
        "These records changed since you read them: SMP-000002. Refresh the selection and review it before reassigning.",
        undefined,
        {
          stale: [{ id: second.id, hrid: "SMP-000002", expected_revision: 4, current_revision: 5 }],
        },
      ),
    );
    const { user } = await renderApp("/projects/kinase-atlas/entities/?type=iki/lims.Sample");
    const grid = await screen.findByRole("table", { name: "2 samples" });
    const rows = within(grid).getAllByRole("row");
    await user.click(within(nth(rows, 1)).getByRole("checkbox"));
    await user.click(within(nth(rows, 2)).getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Reassign" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Reassign 2 samples" });
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "Field" }), "Analyst");
    await user.type(within(dialog).getByRole("combobox", { name: /^Analyst/ }), "Bo");
    await user.click(await screen.findByRole("option", { name: /Bo Chen/ }));
    await user.type(within(dialog).getByRole("textbox", { name: /Reason/ }), "Ana left");
    await user.click(within(dialog).getByRole("button", { name: "Reassign" }));

    const refused = await within(dialog).findByRole("alert");
    expect(refused).toHaveTextContent(
      "Nothing was reassigned: one of these records changed after you selected it.",
    );
    const changed = within(refused).getByRole("list", { name: "Changed since you selected them" });
    expect(within(changed).getByRole("listitem")).toHaveTextContent(
      "SMP-000002: revision 4 when you selected it, revision 5 now.",
    );
    expect(within(changed).getByRole("link", { name: "SMP-000002" })).toHaveAttribute(
      "href",
      "/entities/SMP-000002/audit/",
    );
    expect(within(dialog).getByRole("button", { name: "Reassign" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );

    answer("POST /api/v1/entities/search", page([first, { ...second, revision: 5 }]));
    answer("POST /api/v1/entities/assign", {
      changed: [SAMPLE_ID, second.id],
      skipped: [],
      group: "g1",
    });
    // The next frame can come before React renders what the refresh read (a busy browser):
    // the note still takes focus once it's shown.
    const frame = vi.spyOn(window, "requestAnimationFrame").mockImplementation((callback) => {
      queueMicrotask(() => {
        callback(performance.now());
      });
      return 0;
    });
    try {
      await user.click(within(refused).getByRole("button", { name: "Refresh the selection" }));
      const refreshed = await within(dialog).findByRole("status");
      expect(refreshed).toHaveTextContent(
        "The selection is up to date. Check the record that changed before you reassign: SMP-000002.",
      );
      await waitFor(() => {
        expect(refreshed).toHaveFocus();
      });
    } finally {
      frame.mockRestore();
    }
    // Nothing is sent again until the person reassigns.
    expect(calls("POST", "/api/v1/entities/assign")).toHaveLength(1);
    expect(within(dialog).getByRole("textbox", { name: /Reason/ })).toHaveValue("Ana left");
    await user.click(within(dialog).getByRole("button", { name: "Reassign" }));
    await screen.findByRole("alertdialog", { name: "Reassigned 2 of 2" });
    expect(calls("POST", "/api/v1/entities/assign").at(-1)?.body).toEqual({
      entities: [SAMPLE_ID, second.id],
      expected_revisions: { [SAMPLE_ID]: 2, [second.id]: 5 },
      field: "analyst",
      person: BO,
      op: "set",
      reason: "Ana left",
    });
  });
});
