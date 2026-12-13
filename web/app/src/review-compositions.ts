/**
 * A type's review stages, composed in the app (ADR 0370): the flow new records of the type
 * follow in a project, or by the deployment's default, as steps an Admin edits. Each step
 * is one stage, or several signed in parallel by different people. Saving installs the
 * next version, owned by the app, which records made from then on follow; records already
 * made keep theirs.
 *
 * The server checks a draft the way it checks a plugin's procedure file, and the page asks
 * it as the Admin edits: its problems, a sentence each with the step they concern, what
 * saving would change, and the flow to preview.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions } from "@tanstack/react-query";

import { iki } from "./api";
import { fetchPageRead } from "./page-reads";

export type Composition = Schemas["CompositionOut"];
export type CompositionDraft = Schemas["CompositionDraft"];
export type CompositionStep = Schemas["CompositionStep"];
export type CompositionStage = Schemas["CompositionStage"];
export type CompositionProblem = Schemas["CompositionProblemOut"];
export type CompositionCheck = Schemas["CompositionCheckOut"];
export type CompositionVersion = Schemas["CompositionVersionOut"];
export type Meaning = CompositionStage["meaning"];

export const COMPOSITIONS = ["review-compositions"] as const;

/** Where: a project's ID, or undefined for the deployment's default. */
export function compositionQuery(type: string, project: string | undefined) {
  return queryOptions({
    queryKey: [...COMPOSITIONS, type, project ?? null],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/review-compositions/{name}", {
          params: { path: { name: type }, query: project ? { project } : {} },
          signal,
        }),
      ),
  });
}

/** A draft as saving would check it. Nothing is saved. */
export function compositionCheckQuery(
  type: string,
  project: string | undefined,
  draft: CompositionDraft,
) {
  return queryOptions({
    queryKey: [...COMPOSITIONS, type, project ?? null, "check", draft],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.POST("/api/v1/review-compositions/{name}/check", {
          params: { path: { name: type }, query: project ? { project } : {} },
          body: { draft },
          // A read, though it's sent as a POST: it stops with the page, as reads do.
          fetch: fetchPageRead,
          signal,
        }),
      ),
    staleTime: Infinity,
  });
}

/** Saves the draft as the next version. Refused (409 `review_composition_changed`) when
 * what new records follow changed since `basedOn` was read, and (409
 * `review_composition_invalid`) with each problem when the draft has any. */
export async function saveComposition(
  type: string,
  project: string | undefined,
  draft: CompositionDraft,
  reason: string,
  basedOn: string,
): Promise<Composition> {
  return unwrap(
    await iki.PUT("/api/v1/review-compositions/{name}", {
      params: { path: { name: type }, query: project ? { project } : {} },
      body: { draft, reason, based_on: basedOn },
    }),
  );
}

/** What each signature means (21 CFR 11.50), as people read it. */
export const MEANINGS: readonly { value: Meaning; label: string }[] = [
  { value: "review", label: "Review" },
  { value: "approval", label: "Approval" },
  { value: "verification", label: "Verification" },
  { value: "responsibility", label: "Responsibility" },
  { value: "witness", label: "Witness" },
  { value: "authorship", label: "Authorship" },
  { value: "", label: "No signature" },
];

/** The most steps after the first state, and stages in one step, a draft can have. */
export const MAX_STEPS = 9;
export const MAX_STAGES = 5;

/** A step's earlier steps it can be kept apart from: those before it. */
function earlierKeys(steps: readonly CompositionStep[], index: number): Set<string> {
  return new Set(steps.slice(0, index).map((s) => s.key));
}

/** Each step kept apart only from steps still before it. */
function keepApartFromEarlier(steps: CompositionStep[]): CompositionStep[] {
  return steps.map((s, i) => {
    const earlier = earlierKeys(steps, i);
    const apart = (s.apart_from ?? []).filter((k) => earlier.has(k));
    return apart.length === (s.apart_from ?? []).length ? s : { ...s, apart_from: apart };
  });
}

/** The steps with the one at `index` moved by `by` (−1 up, +1 down). A step moved before
 * one it was kept apart from can no longer be: who signs later isn't known yet. */
export function moveStep(
  steps: readonly CompositionStep[],
  index: number,
  by: -1 | 1,
): CompositionStep[] {
  const to = index + by;
  if (to < 0 || to >= steps.length) return [...steps];
  const next = [...steps];
  const [moved] = next.splice(index, 1);
  if (moved) next.splice(to, 0, moved);
  return keepApartFromEarlier(next);
}

/** The steps with the one at `index` removed, and no step kept apart from it. */
export function removeStep(steps: readonly CompositionStep[], index: number): CompositionStep[] {
  return keepApartFromEarlier(steps.filter((_, i) => i !== index));
}

/** A new key for a step, unlike any step's: saving names its state from its label. */
export function newKey(steps: readonly CompositionStep[]): string {
  const keys = new Set(steps.map((s) => s.key));
  let n = steps.length + 1;
  while (keys.has(`new-${String(n)}`)) n += 1;
  return `new-${String(n)}`;
}

/** A step added at the end: one stage, kept apart from whoever created, edited or signed
 * the record before it, as a review step usually is. */
export function addStep(steps: readonly CompositionStep[], role: string): CompositionStep[] {
  return [
    ...steps,
    {
      key: newKey(steps),
      label: "",
      stages: [{ label: "", role, meaning: "review" }],
      creator: true,
      editors: true,
      apart_from: steps.map((s) => s.key),
      can_return: false,
    },
  ];
}

/** The step at `index` signed in parallel with the one after it: one step whose stages are
 * both of theirs, kept apart from what either was. */
export function joinWithNext(steps: readonly CompositionStep[], index: number): CompositionStep[] {
  const step = steps[index];
  const next = steps[index + 1];
  if (!step || !next) return [...steps];
  const joined: CompositionStep = {
    ...step,
    stages: [...step.stages, ...next.stages].map((s) =>
      s.meaning ? s : { ...s, meaning: "review" },
    ),
    creator: step.creator || next.creator,
    editors: step.editors || next.editors,
    apart_from: [
      ...new Set(
        [...(step.apart_from ?? []), ...(next.apart_from ?? [])].filter((k) => k !== step.key),
      ),
    ],
    can_return: step.can_return || next.can_return,
  };
  // A step that was kept apart from the one joined in is now kept apart from the joined one.
  const out = steps
    .filter((_, i) => i !== index + 1)
    .map((s, i) => (i === index ? joined : s))
    .map((s) =>
      (s.apart_from ?? []).includes(next.key)
        ? {
            ...s,
            apart_from: [
              ...new Set((s.apart_from ?? []).map((k) => (k === next.key ? step.key : k))),
            ],
          }
        : s,
    );
  return keepApartFromEarlier(out);
}

/** The stage at `stage` of the step at `index` made a step of its own, just after it, kept
 * apart from what its step was and from the step it leaves. */
export function splitStage(
  steps: readonly CompositionStep[],
  index: number,
  stage: number,
): CompositionStep[] {
  const step = steps[index];
  const taken = step?.stages[stage];
  if (!step || !taken || step.stages.length < 2) return [...steps];
  const own: CompositionStep = {
    key: newKey(steps),
    label: taken.label,
    stages: [taken],
    creator: step.creator,
    editors: step.editors,
    apart_from: [...(step.apart_from ?? []), step.key],
    can_return: step.can_return,
  };
  const kept: CompositionStep = { ...step, stages: step.stages.filter((_, i) => i !== stage) };
  return [...steps.slice(0, index), kept, own, ...steps.slice(index + 1)];
}

/** Each problem by where it is: the flow's own, each step's, and each stage's. */
export function problemsByPlace(problems: readonly CompositionProblem[]): {
  flow: CompositionProblem[];
  step: Map<number, CompositionProblem[]>;
  stage: Map<string, CompositionProblem[]>;
} {
  const flow: CompositionProblem[] = [];
  const step = new Map<number, CompositionProblem[]>();
  const stage = new Map<string, CompositionProblem[]>();
  for (const p of problems) {
    if (p.step === null) flow.push(p);
    else if (p.stage === null) step.set(p.step, [...(step.get(p.step) ?? []), p]);
    else {
      const key = `${String(p.step)}.${String(p.stage)}`;
      stage.set(key, [...(stage.get(key) ?? []), p]);
    }
  }
  return { flow, step, stage };
}

/** What a regulated flow's last step must be, naming it: Iki checks that it's an
 * independent approval, not which role signs it. */
export function regulatedWords(composition: Pick<Composition, "draft">): string {
  const last = composition.draft?.steps.at(-1)?.label;
  const step = last ? `its last step, “${last}”,` : "its last step";
  return (
    `It’s a regulated flow: ${step} is an approval by someone other than whoever created, ` +
    "edited or signed the record before. Make it the step that releases records, signed by " +
    "the role that does, such as QA."
  );
}
