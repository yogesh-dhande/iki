/**
 * Starters (ADR 0303): the installed plugins declare them, and a project's Admin applies one
 * to choose the review procedure new records of a type follow there (ADR 0302), such as an
 * assay's results or lot release testing: its review flow, the lab role that plays each of
 * its parts, and who holds those roles.
 * This is their data and the checks a setup screen makes before asking Iki, which makes
 * the same ones.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions } from "@tanstack/react-query";

import { everyPage, iki } from "./api";

export type Starter = Schemas["StarterOut"];
export type StarterFlow = Schemas["StarterFlowOut"];
export type StarterSetup = Schemas["StarterSetupIn"];
export type StarterPlan = Schemas["StarterSetupOut"];
export type Member = Schemas["ProjectMemberOut"];

export const STARTERS = ["starters"] as const;

/** The installed starters, and what's applied in a project its reader can read. */
export function startersQuery(projectId: string) {
  return queryOptions({
    queryKey: [...STARTERS, projectId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/starters", {
            params: { query: { project: projectId, ...page } },
            signal,
          }),
        ),
      ),
  });
}

/** What a project's new records of a type follow: its choice, or the deployment's default
 * (ADR 0302). Null when no one has chosen, and Iki refuses to make one. Applying a starter
 * or setting a default refreshes it, with the starters. */
export function reviewChoiceQuery(type: string, projectId: string) {
  return queryOptions({
    queryKey: [...STARTERS, "choice", type, projectId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/review-choices/{name}", {
          params: { path: { name: type }, query: { project: projectId } },
          signal,
        }),
      ).effective ?? null,
  });
}

export type OutputReviewBlocker = Schemas["OutputReviewBlockerOut"];

/** The output types of `action` that `projectId` has no review procedure for yet (ADR 0042):
 * Iki refuses to start the run until it has. Applying a starter refreshes it. */
export function outputReviewQuery(action: string, projectId: string) {
  return queryOptions({
    queryKey: [...STARTERS, "output-review", projectId, action],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/actions/{name}/output-review", {
          params: { path: { name: action }, query: { project: projectId } },
          signal,
        }),
      ).blockers,
  });
}

export async function previewStarter(id: string, setup: StarterSetup): Promise<StarterPlan> {
  return unwrap(
    await iki.POST("/api/v1/starters/{name}/preview", {
      params: { path: { name: id } },
      body: setup,
    }),
  );
}

/** Applies the plan a preview returned. If what applying does has changed since, nothing is
 * applied: Iki answers 409 `starter_plan_changed` with the plan as it is now (ADR 0207).
 * `reason` is why, when applying makes the project regulated (ADR 0392). */
export async function applyStarter(
  id: string,
  setup: StarterSetup,
  plan: string,
  reason = "",
): Promise<StarterPlan> {
  return unwrap(
    await iki.POST("/api/v1/starters/{name}/apply", {
      params: { path: { name: id } },
      // A reason is sent only with the change that needs one.
      body: { ...setup, plan, ...(reason ? { reason } : {}) },
    }),
  );
}

/** Whether applying a plan makes its project regulated, so it needs the Admin's reason. */
export function makesRegulated(plan: StarterPlan): boolean {
  return plan.regulated_after && !plan.regulated_before;
}

/** What a plan replaces, as a key that changes when any part of it does. */
function replacing(plan: StarterPlan): string {
  const r = plan.replaces;
  if (!r) return "";
  return JSON.stringify([r.source, r.type, r.choice_id, r.procedure, r.flow, r.starter, r.slots]);
}

/** Each lab role grant a plan adds, as `role member` pairs. */
function grantsOf(plan: StarterPlan): Set<string> {
  return new Set(
    Object.entries(plan.grants_to_add).flatMap(([role, ids]) => ids.map((m) => `${role} ${m}`)),
  );
}

/**
 * How what applying does changed between the plan previewed and the one Iki would apply
 * now: whether it makes the project regulated, what it replaces, each grant it now adds or
 * no longer adds, and whether someone applied it first. A sentence each, without its full
 * stop.
 */
export function planChanges(
  shown: StarterPlan,
  now: StarterPlan,
  label: (role: string) => string,
  memberName: (membership: string) => string,
): { key: string; body: string }[] {
  if (!now.changed) return [{ key: "nothing", body: "It’s set up this way already" }];
  const out: { key: string; body: string }[] = [];
  if (makesRegulated(now) !== makesRegulated(shown)) {
    out.push(
      makesRegulated(now)
        ? { key: "regulated", body: "Applying now also makes the project regulated" }
        : { key: "regulated", body: "Someone else made the project regulated already" },
    );
  }
  if (replacing(now) !== replacing(shown)) {
    out.push(
      now.replaces
        ? { key: "replaces", body: "What applying replaces changed: check it below" }
        : { key: "replaces", body: "Applying no longer replaces another choice" },
    );
  }
  const before = grantsOf(shown);
  const after = grantsOf(now);
  const said = (grant: string) => {
    const [role = "", member = ""] = grant.split(" ");
    return `${memberName(member)} becomes ${label(role)}`;
  };
  for (const grant of after)
    if (!before.has(grant))
      out.push({ key: `+${grant}`, body: `Applying now also: ${said(grant)}` });
  for (const grant of before)
    if (!after.has(grant))
      out.push({ key: `-${grant}`, body: `Applying no longer does: ${said(grant)}` });
  if (!out.length) out.push({ key: "else", body: "What’s set up changed" });
  return out;
}

const RANK = { viewer: 0, editor: 1, runner: 2, admin: 3 } as const;

/** The members a lab role can be given to: people with a membership of their own, active,
 * whose project role is at least the one the lab role's work needs. Not a team's grant:
 * a lab role given there would be every member's. */
export function eligible(
  members: readonly Member[],
  minimum: keyof typeof RANK,
): (Member & { user: NonNullable<Member["user"]> })[] {
  return members.filter(
    (m): m is Member & { user: NonNullable<Member["user"]> } =>
      m.team === null &&
      m.user !== null &&
      m.user.kind === "person" &&
      m.user.active &&
      RANK[m.role] >= RANK[minimum],
  );
}

/** The installed lab roles a starter's slot may be played by. */
export type SlotRoles = Readonly<Record<string, string>>;

/**
 * Whether the people chosen can sign a plugin starter's flow (ADR 0303), as Iki checks it:
 * someone for every step, from the roles playing any of its slots, with each pair of steps
 * the procedure keeps apart signed by different people. One person may play several
 * slots, so long as that holds. A flow has a handful of steps, so it tries every way.
 */
export function canStaff(
  flow: Pick<StarterFlow, "steps" | "apart">,
  roles: SlotRoles,
  chosen: Readonly<Record<string, readonly string[]>>,
): boolean {
  const steps = flow.steps;
  const apart = new Set(flow.apart.map(([a = "", b = ""]) => [a, b].sort().join(" ")));
  const signer: string[] = [];
  const candidates = (index: number) => [
    ...new Set(
      (steps[index]?.slots ?? []).flatMap((slot) => {
        const role = roles[slot];
        return role ? (chosen[role] ?? []) : [];
      }),
    ),
  ];
  const place = (index: number): boolean => {
    if (index === steps.length) return true;
    const state = steps[index]?.state ?? "";
    for (const person of candidates(index)) {
      const clash = steps
        .slice(0, index)
        .some(
          (other, i) => signer[i] === person && apart.has([state, other.state].sort().join(" ")),
        );
      if (clash) continue;
      signer[index] = person;
      if (place(index + 1)) return true;
    }
    return false;
  };
  return place(0);
}

/** Sets a plugin's starter as the deployment's default for its type (ADR 0302). */
export async function setStarterDefault(
  id: string,
  body: Schemas["StarterDefaultIn"],
): Promise<Schemas["StarterDefaultOut"]> {
  return unwrap(
    await iki.POST("/api/v1/starters/{name}/default", {
      params: { path: { name: id } },
      body,
    }),
  );
}

/** Clears the deployment's default for a starter's type, with a reason. */
export async function clearStarterDefault(
  id: string,
  reason: string,
): Promise<Schemas["StarterDefaultOut"]> {
  return unwrap(
    await iki.POST("/api/v1/starters/{name}/default/clear", {
      params: { path: { name: id } },
      body: { reason },
    }),
  );
}

/** The installed starters, for an Org Admin choosing the deployment's defaults. */
export const deploymentStartersQuery = queryOptions({
  queryKey: [...STARTERS, "deployment"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(await iki.GET("/api/v1/starters", { params: { query: page }, signal })),
    ),
});
