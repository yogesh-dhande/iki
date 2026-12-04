/**
 * The model behind choosing who reviews (ADR 0340): due dates as days, whom a stage can go
 * to in words, what its row says, its history as sentences, and what a change sends.
 */

import { describe, expect, it } from "vitest";

import {
  dayOf,
  dueAt,
  dueWords,
  eventWords,
  isChange,
  nobodyEligible,
  planStage,
  stageSummary,
  startingDraft,
  whoCanReview,
  type ReviewAssignment,
  type ReviewEvent,
  type ReviewStage,
} from "./review-assignments";

const ANA = { id: "00000000-0000-7000-8000-0000000000a1", name: "Ana Ruiz" };
const RAJ = { id: "00000000-0000-7000-8000-0000000000a2", name: "Raj Patel" };
const ED = { id: "00000000-0000-7000-8000-0000000000a3", name: "Ed Okafor" };
const DUE = dueAt("2027-01-15") ?? "";

function assignment(overrides: Partial<ReviewAssignment> = {}): ReviewAssignment {
  return {
    id: "00000000-0000-7000-8000-0000000000b1",
    entity: "00000000-0000-7000-8000-0000000000c1",
    hrid: "PUR-000007",
    title: "ABL1 purity",
    entity_type: "acme/protein.PurityCheck",
    project: "00000000-0000-7000-8000-0000000000d1",
    stage: "reviewed",
    stage_label: "Independently reviewed",
    assignee: ANA,
    assigned_by: ED,
    due_at: DUE,
    version: 1,
    status: "planned",
    invalid_reason: null,
    completed_revision: null,
    ...overrides,
  };
}

function stage(overrides: Partial<ReviewStage> = {}): ReviewStage {
  return {
    id: "reviewed",
    label: "Independently reviewed",
    ready: false,
    can_assign: true,
    roles: ["acme/protein.reviewer"],
    role_labels: ["Reviewer"],
    rule: "It must be signed by someone other than whoever created the record.",
    assignment: null,
    history: [],
    ...overrides,
  };
}

function event(overrides: Partial<ReviewEvent>): ReviewEvent {
  return {
    id: "00000000-0000-7000-8000-0000000000e1",
    kind: "assigned",
    at: "2026-12-01T09:00:00Z",
    by: ED,
    agent: null,
    assignee: ANA,
    due_at: DUE,
    previous_assignee: null,
    previous_due_at: null,
    reason: null,
    revision: 3,
    ...overrides,
  };
}

const PICKED_RAJ = { id: RAJ.id, hrid: "raj@example.com", title: RAJ.name };

describe("due dates", () => {
  it("are the end of the chosen day, here, and read back as that day", () => {
    const due = dueAt("2027-01-15");
    expect(due).not.toBeNull();
    const at = new Date(due ?? "");
    expect([at.getFullYear(), at.getMonth(), at.getDate(), at.getHours(), at.getMinutes()]).toEqual(
      [2027, 0, 15, 23, 59],
    );
    expect(dayOf(due ?? "")).toBe("2027-01-15");
    expect(dueWords(due ?? "", Date.UTC(2026, 11, 1)).text).toBe("15 Jan 2027");
  });

  it("refuse a day that doesn't exist", () => {
    expect(dueAt("2027-02-30")).toBeNull();
    expect(dueAt("15/01/2027")).toBeNull();
    expect(dueAt("")).toBeNull();
  });

  it("say a time when it's not the end of a day, and when it's past", () => {
    const set = "2027-01-15T10:30:00Z";
    expect(dueWords(set, Date.UTC(2027, 0, 16)).overdue).toBe(true);
    expect(dueWords(set, Date.UTC(2027, 0, 14)).overdue).toBe(false);
    expect(dueWords(set).text).not.toBe("15 Jan 2027");
  });
});

describe("whom a stage can go to", () => {
  it("names its roles, then its rule", () => {
    expect(whoCanReview(stage())).toBe(
      "Someone with the Reviewer role in this project. It must be signed by someone other than whoever created the record.",
    );
    expect(whoCanReview(stage({ role_labels: ["Reviewer", "QA"], rule: null }))).toBe(
      "Someone with the Reviewer or QA role in this project.",
    );
  });

  it("says who can put it right when nobody can review it", () => {
    expect(nobodyEligible(stage())).toBe(
      "Nobody here can review Independently reviewed yet: it needs someone with the Reviewer role and meets its rule. A project Admin can give someone the role on the Members tab.",
    );
    expect(nobodyEligible(stage({ role_labels: [] }))).toContain("Ask your Org Admin");
  });
});

describe("a stage's row", () => {
  const now = Date.UTC(2026, 11, 1);

  it("says nobody's named, and that it's in no one's inbox", () => {
    expect(stageSummary(stage(), now)).toEqual({
      who: "Nobody named",
      where: "It’s in nobody’s inbox. Anyone who can review it can sign it.",
      due: null,
      flag: null,
    });
  });

  it("says whether it's reached their inbox, and when it's due", () => {
    const planned = stageSummary(stage({ assignment: assignment() }), now);
    expect(planned.who).toBe("Ana Ruiz");
    expect(planned.where).toBe("It reaches their inbox when the record gets to this stage.");
    expect(planned.due).toEqual({ text: "15 Jan 2027", overdue: false });
    const late = stageSummary(
      stage({ assignment: assignment({ status: "pending" }) }),
      Date.UTC(2027, 0, 17),
    );
    expect(late.where).toBe("In their inbox now.");
    expect(late.due?.overdue).toBe(true);
  });

  it("flags an assignee who can't review it any more, with why", () => {
    const flagged = stageSummary(
      stage({
        assignment: assignment({
          status: "needs_reassignment",
          invalid_reason: "The assigned reviewer edited the record, so they can't review it.",
        }),
      }),
      now,
    );
    expect(flagged.flag).toBe(
      "Ana Ruiz can’t review it any more. The assigned reviewer edited the record, so they can't review it.",
    );
  });

  it("says which revision decided it, with no due date", () => {
    const done = stageSummary(
      stage({ assignment: assignment({ status: "completed", completed_revision: 5 }) }),
      now,
    );
    expect(done).toMatchObject({ where: "Decided in revision 5.", due: null, flag: null });
  });
});

describe("its history", () => {
  const label = "Independently reviewed";

  it("tells who named whom, moved it and why", () => {
    expect(eventWords(event({}), label)).toBe("Ed Okafor named Ana Ruiz, due 15 Jan 2027.");
    const later = dueAt("2027-01-20") ?? "";
    expect(
      eventWords(
        event({
          kind: "changed",
          assignee: RAJ,
          previous_assignee: ANA,
          previous_due_at: DUE,
          due_at: later,
          reason: "Ana is on leave",
        }),
        label,
      ),
    ).toBe(
      "Ed Okafor moved it from Ana Ruiz to Raj Patel, due 20 Jan 2027. Reason: Ana is on leave",
    );
    expect(
      eventWords(
        event({ kind: "changed", previous_assignee: ANA, previous_due_at: DUE, due_at: later }),
        label,
      ),
    ).toBe("Ed Okafor moved its due date from 15 Jan 2027 to 20 Jan 2027.");
  });

  it("tells what Iki did, as Iki", () => {
    expect(
      eventWords(
        event({
          kind: "flagged",
          by: null,
          reason: "The assigned reviewer no longer holds an eligible project role.",
        }),
        label,
      ),
    ).toBe(
      "Ana Ruiz can’t review it any more. Reason: The assigned reviewer no longer holds an eligible project role.",
    );
    expect(eventWords(event({ kind: "ready", by: null }), label)).toBe(
      "It reached Ana Ruiz’s inbox.",
    );
    expect(eventWords(event({ kind: "completed", by: ANA, revision: 6 }), label)).toBe(
      "Ana Ruiz decided Independently reviewed, in revision 6.",
    );
    expect(
      eventWords(event({ kind: "returned", by: RAJ, reason: "Check the raw data" }), label),
    ).toBe("Raj Patel returned it for correction. Reason: Check the raw data");
  });
});

describe("naming someone", () => {
  const today = "2026-12-01";

  it("sends nothing until someone's chosen, then who and when", () => {
    const fresh = stage();
    expect(planStage(fresh, startingDraft(fresh), today)).toEqual({ send: null, errors: {} });
    expect(planStage(fresh, { assignee: PICKED_RAJ, due: "", reason: "" }, today).errors).toEqual({
      due: "Choose when it’s due.",
    });
    expect(
      planStage(fresh, { assignee: null, due: "2027-01-15", reason: "" }, today).errors,
    ).toEqual({ assignee: "Choose who reviews it, or clear its due date." });
    expect(
      planStage(fresh, { assignee: PICKED_RAJ, due: "2026-11-30", reason: "" }, today).errors,
    ).toEqual({ due: "Choose today or a later day." });
    expect(
      planStage(fresh, { assignee: PICKED_RAJ, due: "2027-01-15", reason: "" }, today),
    ).toEqual({
      send: { assignee: RAJ.id, due_at: DUE, version: null, reason: "" },
      errors: {},
    });
  });

  it("starts from whoever's kept, and sends nothing if they stay", () => {
    const kept = stage({ assignment: assignment({ due_at: "2027-01-15T18:00:00Z" }) });
    const draft = startingDraft(kept);
    expect(draft.assignee?.id).toBe(ANA.id);
    expect(draft.due).toBe(dayOf("2027-01-15T18:00:00Z"));
    expect(isChange(kept, draft)).toBe(false);
    expect(planStage(kept, draft, today)).toEqual({ send: null, errors: {} });
  });

  it("asks for a reason to change who or when, and keeps an unchanged time to the second", () => {
    const kept = stage({ assignment: assignment({ due_at: "2027-01-15T18:00:00Z", version: 4 }) });
    const moved = { ...startingDraft(kept), assignee: PICKED_RAJ };
    expect(isChange(kept, moved)).toBe(true);
    expect(planStage(kept, moved, today).errors).toEqual({
      reason: "Say why it’s changing. It’s kept in its history.",
    });
    expect(planStage(kept, { ...moved, reason: " Ana is on leave " }, today).send).toEqual({
      assignee: RAJ.id,
      due_at: "2027-01-15T18:00:00Z",
      version: 4,
      reason: "Ana is on leave",
    });
  });

  it("can't remove a reviewer, only change them", () => {
    const kept = stage({ assignment: assignment() });
    expect(planStage(kept, { ...startingDraft(kept), assignee: null }, today).errors).toEqual({
      assignee: "Choose who reviews it. A reviewer can be changed, not removed.",
    });
  });

  it("keeps the due date, not the assignee, of someone who can't review it any more", () => {
    const flagged = stage({
      assignment: assignment({ status: "needs_reassignment", invalid_reason: "Edited it." }),
    });
    const draft = startingDraft(flagged);
    expect(draft).toEqual({ assignee: null, due: "2027-01-15", reason: "" });
    // Left as it is, it stays flagged; someone else, with a reason, is sent.
    expect(planStage(flagged, draft, today)).toEqual({ send: null, errors: {} });
    expect(
      planStage(flagged, { ...draft, assignee: PICKED_RAJ, reason: "Ana edited it" }, today).send,
    ).toEqual({ assignee: RAJ.id, due_at: DUE, version: 1, reason: "Ana edited it" });
  });

  it("sends nothing for a stage its reader can't assign, or one already decided", () => {
    expect(
      planStage(
        stage({ can_assign: false }),
        { assignee: PICKED_RAJ, due: "2027-01-15", reason: "" },
        today,
      ),
    ).toEqual({ send: null, errors: {} });
    const done = stage({ assignment: assignment({ status: "completed", completed_revision: 5 }) });
    expect(startingDraft(done)).toEqual({ assignee: null, due: "", reason: "" });
  });
});
