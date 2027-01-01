/**
 * Choosing who reviews a record (ADR 0340) on its page, against a fake API: each stage's
 * reviewer, rule and history; naming someone, or someone else with a reason; who can put
 * it right when nobody can review a stage; and naming each stage's reviewer as it's
 * submitted, from the assignments a return for correction kept.
 */

import type { Schemas } from "@ikisci/sdk";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { entity, field, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { leave } from "./pages/entity-signatures";
import { dueAt, type ReviewAssignment, type ReviewStage } from "./review-assignments";
import { answer, calls, ME, page, problem } from "./test-server";

const RECORD_ID = "00000000-0000-7000-8000-00000000a701";
const ANA = { id: "00000000-0000-7000-8000-0000000000a1", name: "Ana Ruiz" };
const RAJ = { id: "00000000-0000-7000-8000-0000000000a2", name: "Raj Patel" };
const DUE = dueAt("2027-01-15") ?? "";

const REVIEW = field({
  name: "review",
  label: "Review",
  type: "state",
  plugin: "acme/protein",
  initial: "recorded",
  states: [
    {
      name: "recorded",
      label: "Recorded",
      description: null,
      set_by: ["acme/protein.analyst"],
      locks: false,
      blocks_amount: false,
      reason: "required",
      signatures: [],
    },
  ],
});

const PURITY: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "acme/protein.PurityCheck",
  plugin: "acme/protein",
  label: "Purity check",
  label_plural: "Purity checks",
  description: null,
  hrid_prefix: "PUR",
  identity: [],
  fields: [...PROTEIN.fields.slice(0, 1), REVIEW],
};

const AUTHORSHIP: Schemas["SignatureCan"] = {
  index: 0,
  meaning: "authorship",
  meaning_label: "Authorship",
  label: "Authorship",
  statement: "I made this record and it is complete.",
  roles: ["acme/protein.analyst"],
  role_labels: ["Analyst"],
  given: null,
  allowed: true,
  why_not: null,
  lapsed: null,
};

function record(): Schemas["EntityOut"] {
  return entity({
    id: RECORD_ID,
    hrid: "PUR-000007",
    type: PURITY.name,
    title: "ABL1 purity",
    revision: 3,
    values: { name: "ABL1 purity", review: "recorded" },
    can: {
      edit: true,
      correct: false,
      edit_amount: false,
      draw: false,
      states: {},
      sign: [
        {
          field: "review",
          field_label: "Review",
          to: "submitted",
          to_label: "Submitted",
          reason: null,
          allowed: true,
          why_not: null,
          reversal: false,
          signatures: [AUTHORSHIP],
          evidence: [],
        },
      ],
    },
  });
}

function assignment(overrides: Partial<ReviewAssignment> = {}): ReviewAssignment {
  return {
    id: "00000000-0000-7000-8000-0000000000b1",
    entity: RECORD_ID,
    hrid: "PUR-000007",
    title: "ABL1 purity",
    entity_type: PURITY.name,
    project: "00000000-0000-7000-8000-0000000000p1",
    stage: "reviewed",
    stage_label: "Independently reviewed",
    assignee: ANA,
    assigned_by: { id: ME.id, name: ME.name },
    due_at: DUE,
    version: 1,
    status: "planned",
    invalid_reason: null,
    completed_revision: null,
    ...overrides,
  };
}

const REVIEWED: ReviewStage = {
  id: "reviewed",
  label: "Independently reviewed",
  ready: false,
  can_assign: true,
  roles: ["acme/protein.reviewer"],
  role_labels: ["Reviewer"],
  rule: "It must be signed by someone other than whoever created the record.",
  assignment: assignment(),
  history: [
    {
      id: "00000000-0000-7000-8000-0000000000e1",
      kind: "assigned",
      at: "2026-12-01T09:00:00Z",
      by: { id: ME.id, name: ME.name },
      agent: null,
      assignee: ANA,
      due_at: DUE,
      previous_assignee: null,
      previous_due_at: null,
      reason: null,
      revision: 3,
    },
  ],
};

const RELEASED: ReviewStage = {
  id: "released",
  label: "QA released",
  ready: false,
  can_assign: true,
  roles: ["acme/protein.qa"],
  role_labels: ["QA"],
  rule: null,
  assignment: null,
  history: [],
};

function onRecord(stages: ReviewStage[] = [REVIEWED, RELEASED]): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, PURITY]));
  answer("GET /api/v1/entities/PUR-000007", record());
  answer("GET /api/v1/entities/PUR-000007/signatures", { signatures: [], missing: [] });
  answer(`GET /api/v1/entities/${RECORD_ID}/review-assignments`, {
    entity: RECORD_ID,
    revision: 3,
    field: "review",
    stages,
  });
  answer(`GET /api/v1/entities/${RECORD_ID}/review-assignments/reviewed/eligible`, page([]));
  answer(
    `GET /api/v1/entities/${RECORD_ID}/review-assignments/released/eligible`,
    page([{ ...RAJ, email: "raj@example.com", signed_in: true }]),
  );
  answer("GET /api/v1/me/signing", {
    can_sign: true,
    why_not: null,
    acknowledged: true,
    acknowledgment: "",
    provider: "Acme SSO",
    requires_second_factor: false,
    locked: false,
  });
}

async function choose(
  user: Awaited<ReturnType<typeof renderApp>>["user"],
  scope: HTMLElement,
  label: string,
  name: string,
) {
  const picker = within(scope).getByRole("combobox", { name: new RegExp(`^${label}`) });
  await user.click(picker);
  await user.click(await screen.findByRole("option", { name: new RegExp(name) }));
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("who reviews a record", () => {
  it("shows each stage's reviewer, due date, rule and history", async () => {
    onRecord();
    const { user } = await renderApp("/entities/PUR-000007/");
    const section = await screen.findByRole("region", { name: "Reviewers" });
    const stages = within(section).getByRole("list", { name: "Review stages" });
    const [reviewed, released] = within(stages).getAllByRole("listitem");
    expect(reviewed).toHaveTextContent("Independently reviewed: Ana Ruiz");
    expect(reviewed).toHaveTextContent(
      "Due 15 Jan 2027. It reaches their inbox when the record gets to this stage. Named by",
    );
    expect(reviewed).toHaveTextContent(
      "Someone with the Reviewer role in this project. It must be signed by someone other than whoever created the record.",
    );
    expect(released).toHaveTextContent("QA released: Nobody named");
    expect(released).toHaveTextContent("It’s in nobody’s inbox.");
    const history = within(section).getByRole("button", {
      name: "History: Independently reviewed",
    });
    expect(history).toHaveAttribute("aria-expanded", "false");
    await user.click(history);
    const told = within(section).getByRole("list", { name: "History of Independently reviewed" });
    expect(told).toHaveTextContent(`${ME.name} named Ana Ruiz, due 15 Jan 2027.`);
  });

  it("names a reviewer from those who can review it, with a due date", async () => {
    onRecord();
    answer(
      `PUT /api/v1/entities/${RECORD_ID}/review-assignments/released`,
      assignment({
        stage: "released",
        assignee: RAJ,
      }),
    );
    const { user } = await renderApp("/entities/PUR-000007/");
    const section = await screen.findByRole("region", { name: "Reviewers" });
    await user.click(within(section).getByRole("button", { name: "Name reviewer: QA released" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Name reviewer: QA released of PUR-000007",
    });
    // Its due date goes with a reviewer, and says so before it's missed.
    expect(within(dialog).getByLabelText("Due date")).toHaveAccessibleDescription(
      "Set with a reviewer. Due by the end of that day, your time.",
    );
    await choose(user, dialog, "Reviewer", "Raj Patel");
    expect(within(dialog).getByLabelText("Due date")).toHaveAccessibleDescription(
      "Needed for the reviewer. Due by the end of that day, your time.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Name reviewer" }));
    expect(await within(dialog).findByText("Choose when it’s due.")).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Due date"), {
      target: { value: "2027-01-15" },
    });
    await user.click(within(dialog).getByRole("button", { name: "Name reviewer" }));
    await waitFor(() => {
      expect(
        calls("PUT", `/api/v1/entities/${RECORD_ID}/review-assignments/released`),
      ).toHaveLength(1);
    });
    const sent = calls("PUT", `/api/v1/entities/${RECORD_ID}/review-assignments/released`)[0];
    expect(sent?.headers.get("If-Match")).toBe('"3"');
    expect(sent?.body).toEqual({ assignee: RAJ.id, due_at: DUE, version: null, reason: "" });
    expect(
      await screen.findByText("Raj Patel reviews QA released of PUR-000007."),
    ).toBeInTheDocument();
  });

  it("offers someone who hasn't signed in yet by their email, and says so", async () => {
    onRecord();
    const priya = { id: "00000000-0000-7000-8000-0000000000a5", email: "priya.raman@example.org" };
    answer(
      `GET /api/v1/entities/${RECORD_ID}/review-assignments/released/eligible`,
      page([
        { ...RAJ, email: "raj@example.com", signed_in: true },
        { ...priya, name: priya.email, signed_in: false },
      ]),
    );
    const { user } = await renderApp("/entities/PUR-000007/");
    const section = await screen.findByRole("region", { name: "Reviewers" });
    await user.click(within(section).getByRole("button", { name: "Name reviewer: QA released" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Name reviewer: QA released of PUR-000007",
    });
    await user.click(within(dialog).getByRole("combobox", { name: /^Reviewer/ }));
    const priyaOption = await screen.findByRole("option", { name: /priya\.raman@example\.org/ });
    expect(priyaOption).toHaveTextContent("priya.raman@example.org hasn’t signed in yet");
    expect(screen.getByRole("option", { name: /Raj Patel/ })).toHaveTextContent(
      "Raj Patel raj@example.com",
    );
    await user.click(priyaOption);
    expect(within(dialog).getByRole("combobox", { name: /^Reviewer/ })).toHaveValue(
      "priya.raman@example.org",
    );
  });

  it("moves a review to someone else only with a reason, and keeps earlier decisions", async () => {
    onRecord([REVIEWED, { ...RELEASED, assignment: assignment({ stage: "released" }) }]);
    answer(
      `PUT /api/v1/entities/${RECORD_ID}/review-assignments/released`,
      assignment({
        stage: "released",
        assignee: RAJ,
        version: 2,
      }),
    );
    const { user } = await renderApp("/entities/PUR-000007/");
    const section = await screen.findByRole("region", { name: "Reviewers" });
    await user.click(within(section).getByRole("button", { name: "Change: QA released" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Change: QA released of PUR-000007",
    });
    expect(dialog).toHaveTextContent("Earlier decisions and signatures stay as they are.");
    await choose(user, dialog, "Reviewer", "Raj Patel");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(
      await within(dialog).findByText("Say why it’s changing. It’s kept in its history."),
    ).toBeInTheDocument();
    expect(calls("PUT")).toHaveLength(0);
    await user.type(within(dialog).getByRole("textbox", { name: "Reason" }), "Ana is on leave");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(calls("PUT")).toHaveLength(1);
    });
    expect(calls("PUT")[0]?.body).toEqual({
      assignee: RAJ.id,
      due_at: DUE,
      version: 1,
      reason: "Ana is on leave",
    });
  });

  it("says who can put it right when nobody can review a stage", async () => {
    onRecord([{ ...REVIEWED, assignment: null, history: [] }, RELEASED]);
    const { user } = await renderApp("/entities/PUR-000007/");
    const section = await screen.findByRole("region", { name: "Reviewers" });
    await user.click(
      within(section).getByRole("button", { name: "Name reviewer: Independently reviewed" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText(/Nobody here can review Independently reviewed yet/),
    ).toHaveTextContent(
      "it needs someone with the Reviewer role and meets its rule. A project Admin can give someone the role on the Members tab.",
    );
    expect(within(dialog).getByRole("link", { name: "Open Members" })).toHaveAttribute(
      "href",
      "/projects/kinase-atlas/members/",
    );
    expect(within(dialog).queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("flags a reviewer who can't review it any more, until someone else is named", async () => {
    const reason = "The assigned reviewer no longer holds an eligible project role.";
    onRecord([
      {
        ...REVIEWED,
        assignment: assignment({
          status: "needs_reassignment",
          invalid_reason: reason,
          version: 2,
        }),
      },
      RELEASED,
    ]);
    answer(
      `GET /api/v1/entities/${RECORD_ID}/review-assignments/reviewed/eligible`,
      page([{ ...RAJ, email: "raj@example.com", signed_in: true }]),
    );
    answer(`PUT /api/v1/entities/${RECORD_ID}/review-assignments/reviewed`, () =>
      problem(409, "reviewer_ineligible", "This person is not eligible to sign this review stage."),
    );
    const { user } = await renderApp("/entities/PUR-000007/");
    const section = await screen.findByRole("region", { name: "Reviewers" });
    expect(within(section).getByRole("note")).toHaveTextContent(
      `Independently reviewed: Ana Ruiz can’t review it any more. ${reason} Name someone else below.`,
    );
    expect(within(section).getByText("Needs someone else")).toBeInTheDocument();
    await user.click(
      within(section).getByRole("button", { name: "Name someone else: Independently reviewed" }),
    );
    const dialog = await screen.findByRole("dialog");
    // The due date is kept; the person isn't, and someone else needs a reason.
    expect(within(dialog).getByLabelText("Due date")).toHaveValue("2027-01-15");
    await choose(user, dialog, "Reviewer", "Raj Patel");
    await user.type(within(dialog).getByRole("textbox", { name: "Reason" }), "Ana moved teams");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    // Refused as Raj lost eligibility meanwhile: said at the picker.
    expect(
      await within(dialog).findByText("This person is not eligible to sign this review stage."),
    ).toBeInTheDocument();
    expect(calls("PUT")[0]?.body).toMatchObject({ assignee: RAJ.id, version: 2 });
  });
});

describe("submitting it for review", () => {
  it("starts from the reviewers kept, names the rest, then signs", async () => {
    // Returned for correction: Ana's kept for review, and nobody's named for release yet.
    onRecord();
    answer(
      `PUT /api/v1/entities/${RECORD_ID}/review-assignments/released`,
      assignment({ stage: "released", assignee: RAJ }),
    );
    answer(`POST /api/v1/entities/${RECORD_ID}/signatures`, {
      id: "00000000-0000-7000-8000-00000000e7b1",
      status: "started",
      message: "",
      entity: RECORD_ID,
      hrid: "PUR-000007",
      field: "review",
      field_label: "Review",
      to: "submitted",
      to_label: "Submitted",
      index: 0,
      sign_in_url: "/accounts/signing/x/",
      expires_at: "2026-11-18T14:13:22Z",
      signature: null,
      set: false,
      state: "recorded",
    });
    const left = vi.spyOn(leave, "to").mockImplementation(() => undefined);
    const { user } = await renderApp("/entities/PUR-000007/");
    const signatures = await screen.findByRole("region", { name: "Signatures" });
    await user.click(within(signatures).getByRole("button", { name: "Sign: Authorship" }));
    const dialog = await screen.findByRole("dialog", { name: "Sign PUR-000007: Authorship" });
    const route = within(dialog).getByRole("region", { name: "Who reviews it" });
    const reviewed = within(route).getByRole("group", { name: "Independently reviewed" });
    expect(within(reviewed).getByRole("combobox", { name: /^Reviewer for/ })).toHaveValue(
      "Ana Ruiz",
    );
    expect(within(reviewed).getByLabelText("Due date for Independently reviewed")).toHaveValue(
      "2027-01-15",
    );
    const released = within(route).getByRole("group", { name: "QA released" });
    await choose(user, released, "Reviewer for", "Raj Patel");
    const go = within(dialog).getByRole("button", { name: "Sign in again to sign" });
    await user.click(go);
    expect(await within(released).findByText("Choose when it’s due.")).toBeInTheDocument();
    expect(calls("POST", `/api/v1/entities/${RECORD_ID}/signatures`)).toHaveLength(0);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Check the highlighted fields.",
    );
    await waitFor(() => {
      expect(within(released).getByLabelText("Due date for QA released")).toHaveFocus();
    });
    fireEvent.change(within(released).getByLabelText("Due date for QA released"), {
      target: { value: "2027-01-15" },
    });
    await user.click(go);
    await waitFor(() => {
      expect(left).toHaveBeenCalledWith("/accounts/signing/x/");
    });
    // Ana, kept, isn't sent again; Raj is named before the signing starts.
    expect(calls("PUT").map((c) => c.path)).toEqual([
      `/api/v1/entities/${RECORD_ID}/review-assignments/released`,
    ]);
    expect(calls("PUT")[0]?.body).toEqual({
      assignee: RAJ.id,
      due_at: DUE,
      version: null,
      reason: "",
    });
    const order = calls("PUT").concat(calls("POST", `/api/v1/entities/${RECORD_ID}/signatures`));
    expect(order.map((c) => c.method)).toEqual(["PUT", "POST"]);
  });
});
