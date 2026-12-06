/**
 * Choosing who reviews (ADR 0340): each signed stage of a record's pinned review procedure
 * names one person, from those its rules allow, with a due date. What the record page, the
 * submission and My work show of it, and what a change to one sends, worked out here.
 *
 * A due date is a day: the end of it, in the time zone of whoever chose it. A reviewer
 * elsewhere reads it in theirs, with its time.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import { iki } from "./api";
import { formatDateTime } from "./entities";
import type { Picked } from "./entity-values";
import { WORK } from "./people";
import type { IfMatch } from "./revisioned";

export type ReviewAssignments = Schemas["ReviewAssignmentsOut"];
export type ReviewStage = Schemas["ReviewStageOut"];
export type ReviewAssignment = Schemas["ReviewAssignmentOut"];
export type ReviewEvent = Schemas["ReviewAssignmentEventOut"];
export type AssignmentIn = Schemas["ReviewAssignmentIn"];

/** The reviews in a person's inbox, and those waiting for a substitute: on My work. */
export const REVIEW_INBOX = [...WORK, "reviews"] as const;
export const REVIEW_SUBSTITUTES = [...WORK, "substitutes"] as const;

// --- Due dates ---------------------------------------------------------------------------

const DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** A date input's day ("2027-01-15") as the instant it's due: the end of that day here. */
export function dueAt(day: string): string | null {
  const found = DATE.exec(day);
  if (!found) return null;
  const [year, month, date] = [Number(found[1]), Number(found[2]), Number(found[3])];
  const end = new Date(year, month - 1, date, 23, 59, 0, 0);
  if (end.getFullYear() !== year || end.getMonth() !== month - 1 || end.getDate() !== date) {
    return null;
  }
  return end.toISOString();
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

/** An instant's day here, as a date input takes it. */
export function dayOf(instant: string | number): string {
  const at = new Date(instant);
  return `${String(at.getFullYear())}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`;
}

/** When a review is due, as people read it, and whether it's past. Due at the end of a day
 * here, it's that day; otherwise the date and time, with the time zone. */
export function dueWords(
  instant: string,
  now: number = Date.now(),
): {
  text: string;
  overdue: boolean;
} {
  const at = new Date(instant);
  const endOfDay = at.getHours() === 23 && at.getMinutes() === 59;
  const text = endOfDay
    ? at.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })
    : formatDateTime(instant);
  return { text, overdue: at.getTime() < now };
}

// --- Who can review a stage --------------------------------------------------------------

function either(words: readonly string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} or ${words[words.length - 1] ?? ""}`;
}

/** Whom a stage can go to, in words: its roles, then its rule. */
export function whoCanReview(stage: Pick<ReviewStage, "role_labels" | "rule">): string {
  const roles = stage.role_labels.length
    ? `Someone with the ${either(stage.role_labels)} role in this project.`
    : "Nobody: no lab role can sign it.";
  return stage.rule ? `${roles} ${stage.rule}` : roles;
}

/** Why nobody can be named, and who can fix it. */
export function nobodyEligible(stage: Pick<ReviewStage, "label" | "role_labels" | "rule">): string {
  const roles = stage.role_labels.length ? either(stage.role_labels) : "";
  const rule = stage.rule ? " and meets its rule" : "";
  return roles
    ? `Nobody here can review ${stage.label} yet: it needs someone with the ${roles} role${rule}. A project Admin can give someone the role on the Members tab.`
    : `Nobody can review ${stage.label}: no lab role can sign it. Ask your Org Admin to check the review procedure.`;
}

// --- A stage's assignment, as people read it ---------------------------------------------

export interface StageSummary {
  /** Who: their name, or that nobody's named. */
  who: string;
  /** Where it is: waiting for its stage, in their inbox, decided, or needing a substitute. */
  where: string;
  due: { text: string; overdue: boolean } | null;
  /** Its assignee can't review it any more, and why. */
  flag: string | null;
}

export function stageSummary(stage: ReviewStage, now: number = Date.now()): StageSummary {
  const a = stage.assignment;
  if (!a) {
    return {
      who: "Nobody named",
      where: "It’s in nobody’s inbox. Anyone who can review it can sign it.",
      due: null,
      flag: null,
    };
  }
  const due = a.status === "completed" ? null : dueWords(a.due_at, now);
  const where = {
    planned: "It reaches their inbox when the record gets to this stage.",
    pending: "In their inbox now.",
    needs_reassignment: "It’s out of their inbox until someone else is named.",
    completed: `Decided in revision ${String(a.completed_revision ?? "")}.`,
  }[a.status];
  return {
    who: a.assignee.name,
    where,
    due,
    flag:
      a.status === "needs_reassignment"
        ? `${a.assignee.name} can’t review it any more. ${a.invalid_reason ?? ""}`.trim()
        : null,
  };
}

/** One change to a stage's assignment, as its history tells it. */
export function eventWords(event: ReviewEvent, stage: string): string {
  const by = event.by?.name ?? "Iki";
  const who = event.assignee?.name ?? "someone you can’t see";
  const due = event.due_at ? dueWords(event.due_at).text : "";
  const was = event.previous_assignee?.name ?? "someone you can’t see";
  const reason = event.reason ? ` Reason: ${event.reason}` : "";
  switch (event.kind) {
    case "assigned":
      return `${by} named ${who}, due ${due}.${reason}`;
    case "changed": {
      const moved = event.previous_assignee?.id !== event.assignee?.id;
      const redated = event.previous_due_at !== event.due_at;
      const before = event.previous_due_at ? dueWords(event.previous_due_at).text : "";
      if (moved && redated) return `${by} moved it from ${was} to ${who}, due ${due}.${reason}`;
      if (moved) return `${by} moved it from ${was} to ${who}.${reason}`;
      return `${by} moved its due date from ${before} to ${due}.${reason}`;
    }
    case "ready":
      return `It reached ${who}’s inbox.`;
    case "flagged":
      return `${who} can’t review it any more.${reason}`;
    case "returned":
      return `${by} returned it for correction.${reason}`;
    case "completed":
      return `${by} decided ${stage}${event.revision ? `, in revision ${String(event.revision)}` : ""}.`;
  }
}

// --- Naming someone ----------------------------------------------------------------------

/** What someone's chosen for a stage, before it's sent. */
export interface StageDraft {
  assignee: Picked | null;
  /** A date input's day, or "". */
  due: string;
  reason: string;
}

export interface StageErrors {
  assignee?: string;
  due?: string;
  reason?: string;
}

export function pickedPerson(person: { id: string; name: string; email?: string }): Picked {
  return { id: person.id, hrid: person.email ?? person.name, title: person.name };
}

export interface EligibleReviewer {
  id: string;
  name: string;
  email: string;
  signed_in: boolean;
}

/** Someone who can review it, as the picker offers them: by name and email, and saying
 * so if they haven't signed in yet, when Iki may know only their email. */
export function reviewerPicked(person: EligibleReviewer): Picked {
  const picked = pickedPerson(person);
  if (person.signed_in) return picked;
  const away = "hasn’t signed in yet";
  return { ...picked, hrid: person.name === person.email ? away : `${person.email}, ${away}` };
}

/**
 * Where a stage's editor starts: who's named and when it's due, kept as they were (on a
 * return for correction, say). An assignee who can't review it any more isn't kept: the
 * picker asks for someone else, and the due date stays.
 */
export function startingDraft(stage: ReviewStage): StageDraft {
  const a = stage.assignment;
  if (!a || a.status === "completed") return { assignee: null, due: "", reason: "" };
  return {
    assignee: a.status === "needs_reassignment" ? null : pickedPerson(a.assignee),
    due: dayOf(a.due_at),
    reason: "",
  };
}

/** Whether the draft changes the stage's current assignment: who or when. */
export function isChange(stage: ReviewStage, draft: StageDraft): boolean {
  const a = stage.assignment;
  if (!a || a.status === "completed") return false;
  return draft.assignee?.id !== a.assignee.id || draft.due !== dayOf(a.due_at);
}

/**
 * What to send for a stage, if anything, or why not yet. Naming nobody leaves it as it is
 * (nobody, or whoever's named). A change to who or when needs a reason, as the server
 * says. A new due date is today or later; one kept as it was is sent as it was, to the
 * second.
 */
export function planStage(
  stage: ReviewStage,
  draft: StageDraft,
  today: string = dayOf(Date.now()),
): { send: AssignmentIn | null; errors: StageErrors } {
  const a = stage.assignment && stage.assignment.status !== "completed" ? stage.assignment : null;
  if (!stage.can_assign) return { send: null, errors: {} };
  if (!draft.assignee) {
    if (a && a.status !== "needs_reassignment") {
      return {
        send: null,
        errors: { assignee: "Choose who reviews it. A reviewer can be changed, not removed." },
      };
    }
    if (draft.due && !a) {
      return { send: null, errors: { assignee: "Choose who reviews it, or clear its due date." } };
    }
    return { send: null, errors: {} };
  }
  // Kept as it was, it's sent as it was, to the second.
  const kept = a !== null && draft.due === dayOf(a.due_at) ? a.due_at : null;
  const errors: StageErrors = {};
  const due = kept ?? dueAt(draft.due);
  if (!draft.due) errors.due = "Choose when it’s due.";
  else if (!due) errors.due = "Enter a real date.";
  else if (!kept && draft.due < today) errors.due = "Choose today or a later day.";
  const changed = a !== null && isChange(stage, draft);
  if (a && !changed) return { send: null, errors };
  if (changed && !draft.reason.trim()) {
    errors.reason = "Say why it’s changing. It’s kept in its history.";
  }
  if (Object.keys(errors).length || !due) return { send: null, errors };
  return {
    send: {
      assignee: draft.assignee.id,
      due_at: due,
      version: a?.version ?? null,
      reason: changed ? draft.reason.trim() : "",
    },
    errors,
  };
}

// --- Reads and the change ----------------------------------------------------------------

/** The people who can review a stage: the first page of those matching `q`. */
export function eligibleQuery(ref: string, stage: string, q: string) {
  return queryOptions({
    queryKey: ["review-assignments", ref, stage, "eligible", q.trim()] as const,
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/review-assignments/{stage}/eligible", {
          params: {
            path: { ref, stage },
            query: { limit: 20, ...(q.trim() ? { q: q.trim() } : {}) },
          },
          signal,
        }),
      ),
    staleTime: 30_000,
  });
}

/** Names someone for a stage: from the record's revision as it was read (`header`), and
 * the assignment's version, in `body`. */
export async function assignReviewer(
  ref: string,
  stage: string,
  header: IfMatch,
  body: AssignmentIn,
): Promise<ReviewAssignment> {
  return unwrap(
    await iki.PUT("/api/v1/entities/{ref}/review-assignments/{stage}", {
      params: { path: { ref, stage }, header },
      body,
    }),
  );
}

/** A page at a time: your reviews, soonest due first. */
export function inboxQuery(project: string | undefined) {
  return infiniteQueryOptions({
    queryKey: [...REVIEW_INBOX, project ?? null],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/me/review-assignments", {
          params: {
            query: {
              limit: 50,
              ...(project ? { project } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** A page at a time: reviews in projects you administer whose reviewer can't review them
 * any more, soonest due first. */
export function substitutesQuery(project: string | undefined) {
  return infiniteQueryOptions({
    queryKey: [...REVIEW_SUBSTITUTES, project ?? null],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/review-assignments", {
          params: {
            query: {
              limit: 50,
              status: ["needs_reassignment"],
              ...(project ? { project } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}
