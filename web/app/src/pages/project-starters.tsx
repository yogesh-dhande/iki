/**
 * A project's starters (ADR 0303): the installed plugins declare them, and each chooses the
 * review procedure new records of a type follow here (ADR 0302), such as an assay's results,
 * lot release testing or experiment sign-off. Its Admins choose a review flow, drawn as the
 * server compiles it for the type in this project (ADR 0306), the lab role that plays each of
 * the procedure's parts, and the members who hold those roles (ADR 0304). They preview the
 * changes before applying them. Its other members read what's installed and what's applied.
 */

import { isApiError, type Problem } from "@ikisci/sdk";
import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useId, useMemo, useRef, useState, type SubmitEvent } from "react";

import {
  fieldErrors,
  labRolesQuery,
  membersQuery,
  problemOf,
  useApiMutation,
  type Project,
} from "../api";
import { typeFlowQuery } from "../flow";
import { FlowDiagram, useRoleLabels } from "../flow-diagram";
import { usePageTitle } from "../layout";
import { useForm } from "../forms";
import { StaleNote } from "../observations";
import {
  applyStarter,
  canStaff,
  eligible,
  makesRegulated,
  planChanges,
  previewStarter,
  startersQuery,
  type Member,
  type Starter,
  type StarterPlan,
  type StarterSetup,
} from "../starters";
import {
  Badge,
  Button,
  CheckboxesField,
  ErrorSummary,
  Loading,
  ProblemAlert,
  RadioField,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { useProject } from "../project";

export function ProjectStarters() {
  const project = useProject();
  usePageTitle(`Starters · ${project.name}`);
  const starters = useQuery(startersQuery(project.id));
  const ready = useCardsRead(project, starters.data);
  return (
    <div className="columns">
      <section className="card card-wide starter-intro">
        <h2 className="section-title">Starters</h2>
        <p className="muted">
          A starter chooses the review flow for new work in {project.name}, such as assay results,
          lot release testing or experiments, and assigns the lab roles needed to run it.
        </p>
        <p>
          <Link to="/projects/$slug/settings/" params={{ slug: project.slug }}>
            Back to settings
          </Link>
        </p>
      </section>
      {starters.isPending || (starters.data && !ready) ? (
        <Loading label="Loading starters" />
      ) : null}
      {starters.error ? <ProblemAlert problem={problemOf(starters.error)} /> : null}
      {starters.data?.length === 0 ? (
        <section className="card card-wide">
          <p className="empty">No starters are installed. A plugin that offers one adds it here.</p>
        </section>
      ) : null}
      {(ready ? starters.data : undefined)?.map((s) =>
        project.can.manage && !project.archived ? (
          <ProcedureStarterCard key={s.id} starter={s} project={project} />
        ) : (
          <StarterCard key={s.id} starter={s} project={project} />
        ),
      )}
    </div>
  );
}

/**
 * Whether what the cards draw from has been read: each governed type's flows, and for its
 * Admins the members and lab roles they choose from. The cards are drawn once it has, in
 * one pass, so nothing on the page moves under the pointer as one card's flow diagram, role
 * pickers or members arrive after another's.
 */
function useCardsRead(project: Project, starters: readonly Starter[] | undefined): boolean {
  const manages = project.can.manage && !project.archived;
  const types = [...new Set((starters ?? []).flatMap((s) => s.types.slice(0, 1)))];
  const read = starters !== undefined;
  const flows = useQueries({
    queries: types.map((type) => ({
      ...typeFlowQuery(type, { project: project.id }),
      enabled: read,
    })),
  });
  const roles = useQuery({ ...labRolesQuery, enabled: read });
  const members = useQuery({ ...membersQuery(project.id), enabled: read && manages });
  // Settled either way: a card says what it couldn't read where it would draw it.
  return (
    read && flows.every((f) => !f.isPending) && !roles.isPending && (!manages || !members.isPending)
  );
}

/** The version of review stages composed in the app (ADR 0370) a choice is, if it's one. */
function composedVersion(procedure: string): string | null {
  return procedure.startsWith("app/") ? (procedure.split("@").pop() ?? null) : null;
}

/** Where a project's Admins change the review stages of the type a starter governs, and
 * its members read them and their versions (ADR 0370). */
function StagesLink({ starter, project }: { starter: Starter; project: Project }) {
  const type = starter.types[0];
  if (!type) return null;
  return (
    <p>
      <Link
        to="/projects/$slug/settings/review-stages/$/"
        params={{ slug: project.slug, _splat: type }}
      >
        {project.can.manage && !project.archived
          ? "Change the review stages"
          : "The review stages and their versions"}
      </Link>
    </p>
  );
}

/** What's applied, in a badge. */
function Applied({ starter }: { starter: Starter }) {
  const applied = starter.applied;
  const flowLabel = (flow: string) => starter.flows.find((f) => f.id === flow)?.label ?? flow;
  const composed = starter.chosen ? composedVersion(starter.chosen.procedure) : null;
  if (!applied && starter.chosen && composed) {
    return (
      <Badge>
        Changed here: {flowLabel(starter.chosen.flow)}, version {composed}
      </Badge>
    );
  }
  if (!applied && starter.chosen) {
    // Chosen another way: by another starter, or through the API.
    return <Badge>Chosen: {flowLabel(starter.chosen.flow)}</Badge>;
  }
  if (!applied && starter.default) {
    return <Badge muted>Deployment default: {flowLabel(starter.default.flow)}</Badge>;
  }
  if (!applied) return <Badge muted>Not applied here</Badge>;
  const flow = starter.flows.find((f) => f.id === applied.flow);
  return (
    <Badge>
      Applied: {flow?.label ?? applied.flow}, version {applied.version}
    </Badge>
  );
}

/** A starter as its members read it: its flows, drawn, and what's applied. */
function StarterCard({ starter, project }: { starter: Starter; project: Project }) {
  const id = useId();
  return (
    <section className="card card-wide starter" aria-labelledby={`${id}-title`}>
      <div className="section-header">
        <h2 className="section-title" id={`${id}-title`}>
          {starter.label}
        </h2>
        <span className="tags">
          <Badge muted>Version {starter.version}</Badge>
          <Applied starter={starter} />
        </span>
      </div>
      <p>{starter.description}</p>
      <p className="muted">
        {project.archived
          ? "Restore the project to set it up."
          : "Only the project’s Admins set it up. These are its review flows."}
      </p>
      <StagesLink starter={starter} project={project} />
      {starter.flows.map((flow) => (
        <div className="starter-flow" key={flow.id}>
          <h3 className="starter-flow-title">{flow.label}</h3>
          <p>{flow.summary}</p>
          {flow.readiness_problem ? (
            <p className="alert alert-warning">{flow.readiness_problem}</p>
          ) : null}
          <ProcedureFlow starter={starter} flow={flow.id} project={project} />
        </div>
      ))}
    </section>
  );
}

/** A starter's flow, drawn as the server compiles it for the governed type in this project
 * (ADR 0306): its route, who sets each state and who must be someone else. */
function ProcedureFlow({
  starter,
  flow: id,
  project,
}: {
  starter: Starter;
  flow: string;
  project: Project;
}) {
  const type = starter.types[0] ?? "";
  const drawn = useQuery(typeFlowQuery(type, { project: project.id }));
  const roles = useRoleLabels();
  if (drawn.isPending) return <Loading label="Loading its flow" />;
  const found = drawn.data?.review?.flows.find(
    (f) => f.procedure === starter.procedure && f.flow === id,
  );
  if (!found?.field) return null;
  return (
    <>
      <FlowDiagram flow={found.field} roles={roles} words="hidden" />
      <p className="starter-flow-more">
        <Link to="/types/$/" params={{ _splat: type }} search={{ project: project.slug }}>
          Every state and check of {drawn.data?.label ?? type}
        </Link>
      </p>
    </>
  );
}

function memberName(member: Member): string {
  const user = member.user;
  if (!user) return member.team?.name ?? "A team";
  return user.name || user.email;
}

const PROJECT_ROLE = { viewer: "Viewer", editor: "Editor", runner: "Runner", admin: "Admin" };

/**
 * A plugin's starter as a project's Admin applies it (ADRs 0302 to 0304): the review flow
 * for new records of its type, who plays each of the procedure's parts, and the members
 * who hold those roles. It starts from the project's choice, else the deployment's
 * default, else the flow the plugin suggests.
 */
function ProcedureStarterCard({ starter, project }: { starter: Starter; project: Project }) {
  const id = useId();
  const { say } = useMessages();
  const applied = starter.applied;
  const members = useQuery(membersQuery(project.id));
  const labRoles = useQuery(labRolesQuery);
  const [flowId, setFlowId] = useState(
    applied?.flow ?? starter.default?.flow ?? starter.suggested ?? starter.flows[0]?.id ?? "",
  );
  const flow = starter.flows.find((f) => f.id === flowId) ?? starter.flows[0];
  const slotsOf = useMemo(() => new Map(starter.slots.map((s) => [s.id, s])), [starter.slots]);
  // Who plays each part: as the project's choice (or the default) binds it, until changed.
  const [roles, setRoles] = useState<Record<string, string>>(() =>
    Object.fromEntries(starter.slots.map((s) => [s.id, s.role])),
  );
  const [picked, setPicked] = useState<Record<string, string[]> | null>(null);
  const [plan, setPlan] = useState<{ key: string; plan: StarterPlan } | null>(null);
  const [changes, setChanges] = useState<{ key: string; body: string }[] | null>(null);
  // Why, when applying makes the project regulated (ADR 0392).
  const [reason, setReason] = useState("");

  const roleLabels = useMemo(
    () => new Map((labRoles.data ?? []).map((r) => [r.name, r.label])),
    [labRoles.data],
  );
  const label = (role: string) =>
    roleLabels.get(role) ?? starter.roles.find((r) => r.id === role)?.label ?? role;
  const slots = (flow?.steps ?? [])
    .flatMap((step) => step.slots)
    .filter((slot, i, all) => all.indexOf(slot) === i)
    .flatMap((slot) => {
      const found = slotsOf.get(slot);
      return found ? [found] : [];
    });
  const minimumOf = (role: string) =>
    slots.some((s) => roles[s.id] === role && s.minimum_project_role === "editor")
      ? "editor"
      : "viewer";
  const bound = [...new Set(slots.map((s) => roles[s.id] ?? s.role))];
  const held = useMemo(() => {
    const out: Record<string, string[]> = {};
    for (const role of new Set(Object.values(roles))) {
      out[role] = (members.data ?? [])
        .filter((m) => m.lab_roles.some((g) => g.role === role))
        .map((m) => m.id);
    }
    return out;
  }, [members.data, roles]);
  // Who holds a role is chosen for it until the Admin chooses, or previews: a role bound
  // to a part later starts from its holders too.
  const chosen = { ...held, ...picked };
  const setup: StarterSetup = {
    project: project.id,
    version: starter.version,
    flow: flow?.id ?? "",
    role_assignments: Object.fromEntries(bound.map((r) => [r, [...(chosen[r] ?? [])].sort()])),
    slots: Object.fromEntries(
      starter.slots
        .filter((s) => roles[s.id] !== s.starter_role)
        .map((s) => [s.id, roles[s.id] ?? s.role]),
    ),
  };
  const key = JSON.stringify(setup);
  const previewed = plan?.key === key ? plan.plan : null;
  const preview = useApiMutation((s: StarterSetup) => previewStarter(starter.id, s));
  const apply = useApiMutation(
    ({
      setup: s,
      plan: reviewed,
      reason: why,
    }: {
      setup: StarterSetup;
      plan: string;
      reason: string;
    }) => applyStarter(starter.id, s, reviewed, why),
  );
  const problem =
    (apply.error ?? preview.error) ? problemOf(apply.error ?? preview.error) : undefined;
  const asksReason = previewed !== null && previewed.changed && makesRegulated(previewed);
  const refusedReason = asksReason ? fieldErrors(problem)["reason"] : undefined;
  const memberById = new Map((members.data ?? []).map((m) => [m.id, m]));
  const nameOf = (member: string) => {
    const found = memberById.get(member);
    return found ? memberName(found) : "someone";
  };
  const form = useForm(null, preview.isPending || apply.isPending);
  const reasonField = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (refusedReason) reasonField.current?.querySelector<HTMLElement>("textarea")?.focus();
  }, [refusedReason, problem]);
  // Once a preview shows what applying does, the next step is in view: the reason it asks
  // for, focused, or else Apply, below the plan, brought into view.
  const actions = useRef<HTMLDivElement>(null);
  const [previews, setPreviews] = useState(0);
  useEffect(() => {
    if (!previews) return;
    const reasonBox = reasonField.current?.querySelector<HTMLElement>("textarea");
    if (reasonBox) reasonBox.focus();
    else actions.current?.scrollIntoView({ block: "nearest" });
  }, [previews]);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const checks: Record<string, string | false> = {};
    const unstaffed = (flow?.steps ?? []).filter(
      (step) => !step.slots.some((slot) => (chosen[roles[slot] ?? ""] ?? []).length),
    );
    for (const step of unstaffed) {
      checks[`step:${step.state}`] = `Choose someone who can move records to ${step.label}.`;
    }
    checks["independent"] =
      !unstaffed.length &&
      flow !== undefined &&
      !canStaff(flow, roles, chosen) &&
      "Choose enough different people that each step’s signer can be someone other than the signers it must be independent of. One person may play several parts, so long as that holds.";
    checks["reason"] =
      asksReason && !reason.trim() && "Give a reason for making the project regulated.";
    if (!form.validate(checks)) return;
    if (!previewed) {
      apply.reset();
      setChanges(null);
      // Who was chosen is now the Admin's choice, not who holds each role as the members
      // were last read: reading them again (another Admin's change, the tab shown again)
      // leaves the plan previewed in place, and applying says what changed (ADR 0207).
      setPicked(chosen);
      preview.mutate(setup, {
        onSuccess: (result) => {
          setPlan({ key, plan: result });
          setPreviews((n) => n + 1);
        },
      });
      return;
    }
    const shown = previewed;
    setChanges(null);
    apply.mutate(
      { setup, plan: shown.plan, reason: asksReason ? reason.trim() : "" },
      {
        onError: (error) => {
          // What applying does changed: nothing was applied. Show it as it is now, and what
          // changed, to review; applying again applies that.
          const now = isApiError(error, "starter_plan_changed") ? error.problem.plan : undefined;
          if (now) {
            // Never the plan reviewed: the one Iki would apply now, to decide on again.
            apply.reset();
            setPlan({ key, plan: now });
            setChanges(planChanges(shown, now, label, nameOf));
          }
        },
        onSuccess: (result) => {
          setReason("");
          setPlan({ key, plan: { ...result, changed: false, grants_to_add: {} } });
          say(
            result.changed
              ? `Applied ${starter.label} with the ${flow?.label ?? ""} flow.`
              : `${starter.label} was already set up this way.`,
          );
        },
      },
    );
  }

  const roleOptions = (labRoles.data ?? []).map((r) => ({ value: r.name, label: r.label }));
  const unstaffedErrors = Object.entries(form.errors).filter(([k]) => k.startsWith("step:"));
  return (
    <section className="card card-wide starter" aria-labelledby={`${id}-title`}>
      <div className="section-header">
        <h2 className="section-title" id={`${id}-title`}>
          {starter.label}
        </h2>
        <span className="tags">
          <Badge muted>Version {starter.version}</Badge>
          <Applied starter={starter} />
        </span>
      </div>
      <p>{starter.description}</p>
      {!applied && starter.chosen ? (
        <p className="muted">
          {composedVersion(starter.chosen.procedure)
            ? `New ${starter.governs} in ${project.name} follow version ${composedVersion(starter.chosen.procedure) ?? ""} of the review stages changed here, saved by ${starter.chosen.chosen_by}.`
            : `New ${starter.governs} in ${project.name} follow ${starter.chosen.procedure}, chosen by ${starter.chosen.chosen_by}.`}{" "}
          Applying this starter replaces that choice.
        </p>
      ) : null}
      <StagesLink starter={starter} project={project} />
      {!applied && !starter.chosen && starter.default ? (
        <p className="muted">
          Until {project.name} chooses, new {starter.governs} follow the deployment’s default, set
          by {starter.default.chosen_by}: “{starter.default.reason}”
        </p>
      ) : null}
      <form {...form.props} onSubmit={submit}>
        <RadioField
          label="Review flow"
          value={flow?.id ?? ""}
          onChange={(value) => {
            setFlowId(value);
          }}
          options={starter.flows.map((f) => ({
            value: f.id,
            label:
              f.id === applied?.flow
                ? `${f.label} (applied now)`
                : f.id === starter.suggested && !applied
                  ? `${f.label} (suggested)`
                  : f.label,
            description: f.summary,
          }))}
        />
        {flow ? (
          <div className="starter-flow">
            <h3 className="starter-flow-title">How a {flow.label} record moves</h3>
            {flow.readiness_problem ? (
              <p className="alert alert-warning" role="note">
                {flow.readiness_problem}
              </p>
            ) : null}
            <ProcedureFlow starter={starter} flow={flow.id} project={project} />
          </div>
        ) : null}
        {applied && flow && applied.flow !== flow.id ? (
          <div className="alert alert-warning" role="note">
            <p>
              New {starter.governs} will use the {flow.label} flow. Existing ones keep the procedure
              they were made under.
            </p>
          </div>
        ) : null}

        <h3 className="starter-step">Who does what</h3>
        {slots.length ? (
          <p className="field-help starter-help">
            Choose the lab role that plays each part, and members of {project.name} who hold it. To
            add someone, open{" "}
            <Link to="/projects/$slug/members/" params={{ slug: project.slug }}>
              Members
            </Link>
            .
          </p>
        ) : (
          <p className="field-help starter-help">
            No one signs in {flow?.label ?? "this flow"}, so it grants no lab roles.
          </p>
        )}
        {members.isPending && slots.length ? <Loading label="Loading members" /> : null}
        {slots.map((slot) => {
          const role = roles[slot.id] ?? slot.role;
          const minimum = minimumOf(role);
          const options = eligible(members.data ?? [], minimum);
          return (
            <fieldset className="starter-slot" key={slot.id}>
              <legend className="starter-role">{slot.label}</legend>
              {slot.description ? <p className="field-help">{slot.description}</p> : null}
              {roleOptions.length > 1 ? (
                <SelectField
                  label={`Lab role that plays ${slot.label}`}
                  value={role}
                  onChange={(value) => {
                    setRoles({ ...roles, [slot.id]: value });
                  }}
                  options={roleOptions}
                />
              ) : null}
              {options.length ? (
                <CheckboxesField
                  label={`Members who hold ${label(role)}`}
                  literal={false}
                  value={chosen[role] ?? []}
                  onChange={(value) => {
                    setPicked({ ...chosen, [role]: value });
                  }}
                  help={`Needs ${PROJECT_ROLE[minimum]} or higher.`}
                  options={options.map((m) => ({
                    value: m.id,
                    label: memberName(m),
                    description: [
                      PROJECT_ROLE[m.role],
                      m.lab_roles.some((g) => g.role === role)
                        ? `holds ${label(role)} already`
                        : "",
                    ]
                      .filter(Boolean)
                      .join(" · "),
                  }))}
                />
              ) : (
                <p className="field-error">
                  No one here can be {label(role)}: it needs a membership of their own as{" "}
                  {PROJECT_ROLE[minimum]} or higher.
                </p>
              )}
            </fieldset>
          );
        })}
        {unstaffedErrors.map(([k, message]) => (
          <p className="field-error" role="alert" key={k}>
            {message}
          </p>
        ))}
        {form.errors["independent"] ? (
          <p className="field-error" role="alert">
            {form.errors["independent"]}
          </p>
        ) : null}

        <ErrorSummary message={refusal(problem, refusedReason !== undefined)} />
        {previewed && changes ? (
          <StaleNote
            changes={changes}
            what="What applying does"
            again={
              previewed.changed
                ? "If it’s still what you want, apply it."
                : "Nothing is left to apply."
            }
          />
        ) : null}
        {previewed ? (
          <Plan
            plan={previewed}
            starter={starter}
            project={project}
            label={label}
            memberName={nameOf}
          />
        ) : null}
        {asksReason ? (
          <div ref={reasonField}>
            <TextField
              label="Reason for making it regulated"
              value={reason}
              onChange={setReason}
              error={form.errors["reason"] ?? refusedReason}
              maxLength={2000}
              multiline
              help={`Applying makes ${project.name} regulated, so every correction there needs a reason. Only an Org Admin can turn it off. Your reason is kept in the project’s history.`}
            />
          </div>
        ) : null}
        <div className="actions" ref={actions}>
          <Button
            type="submit"
            variant="primary"
            disabled={previewed !== null && !previewed.changed}
            busy={preview.isPending || apply.isPending}
            busyText={preview.isPending ? "Previewing…" : "Applying…"}
          >
            {previewed ? "Apply" : "Preview"}
          </Button>
          {previewed ? (
            <Button
              variant="quiet"
              onClick={() => {
                setPlan(null);
                setChanges(null);
              }}
            >
              Change it
            </Button>
          ) : null}
        </div>
      </form>
    </section>
  );
}

/** What Iki refused a setup with, in its own words. Its errors point at the setup's role
 * assignments, which this form chooses as a whole, so there's no one field to highlight:
 * "Check the highlighted fields" would point at nothing, such as a flow the project's
 * members can't staff. A missing reason is said at its field, when `shownAtReason`. */
function refusal(problem: Problem | undefined, shownAtReason: boolean): string | undefined {
  if (!problem) return undefined;
  const errors = (problem.errors ?? []).filter((e) => !(shownAtReason && e.pointer === "#/reason"));
  if (shownAtReason && !errors.length) return undefined;
  const details = [...new Set(errors.map((e) => e.detail))];
  return details.length ? details.join(" ") : problem.detail;
}

/** Whether the project is regulated after applying, as the plan's line says it. */
function regulatedLine(plan: StarterPlan, project: string): string {
  if (makesRegulated(plan)) {
    return `${project} becomes regulated: every correction needs a reason from then on.`;
  }
  if (plan.regulated_after) return `${project} stays regulated: every correction needs a reason.`;
  return `${project} isn’t regulated, and applying doesn’t change that.`;
}

/** The flow, regulated corrections and role grants the admin is about to apply, and the
 * choice it replaces, wherever that was made, so nothing inherited changes unseen. */
function Plan({
  plan,
  starter,
  project,
  label,
  memberName,
}: {
  plan: StarterPlan;
  starter: Starter;
  project: Project;
  label: (role: string) => string;
  memberName: (membership: string) => string;
}) {
  const flowLabel = starter.flows.find((f) => f.id === plan.flow)?.label ?? plan.flow;
  const grants = Object.entries(plan.grants_to_add).flatMap(([role, ids]) =>
    ids.map((member) => `${memberName(member)} becomes ${label(role)}`),
  );
  return (
    <div className="starter-plan" role="status" aria-label="What applying will do">
      <h3 className="starter-step">What applying will do</h3>
      {!plan.changed ? (
        <p>This starter is already configured with these choices.</p>
      ) : (
        <>
          <ul>
            <li>{`New ${starter.governs} follow the ${flowLabel} flow.`}</li>
            <li>{regulatedLine(plan, project.name)}</li>
            {grants.map((g) => (
              <li key={g}>{g}.</li>
            ))}
          </ul>
          {plan.replaces ? (
            <Replaces
              replaces={plan.replaces}
              plan={plan}
              starter={starter}
              project={project}
              label={label}
            />
          ) : null}
        </>
      )}
    </div>
  );
}

/** The choice a plan replaces: the project's own, or one it inherits from the deployment's
 * default or from a type its records' type comes from (ADR 0302). */
function Replaces({
  replaces,
  plan,
  starter,
  project,
  label,
}: {
  replaces: NonNullable<StarterPlan["replaces"]>;
  plan: StarterPlan;
  starter: Starter;
  project: Project;
  label: (role: string) => string;
}) {
  // Its flow is this starter's only when it's the same procedure.
  const same = replaces.procedure === plan.procedure;
  const flow = same
    ? (starter.flows.find((f) => f.id === replaces.flow)?.label ?? replaces.flow)
    : replaces.flow;
  const composed = composedVersion(replaces.procedure);
  const parts = Object.entries(replaces.slots).map(
    ([slot, role]) => `${replaces.slot_labels[slot] ?? slot}: ${label(role)}`,
  );
  const [stamp = "", version = ""] = (replaces.starter ?? "").split("@");
  const by = !replaces.starter
    ? "Chosen directly, not by a starter"
    : stamp === starter.id
      ? `This starter, version ${version}`
      : replaces.starter;
  return (
    <>
      <p>{`It replaces what new ${starter.governs} follow now:`}</p>
      <dl className="summary">
        <dt>Chosen in</dt>
        <dd>{replaces.source === "project" ? project.name : "The deployment’s defaults"}</dd>
        <dt>For type</dt>
        <dd>
          {replaces.type_label}
          {replaces.type !== plan.result_type ? `, which ${starter.governs} inherit it from` : null}
        </dd>
        <dt>Procedure</dt>
        <dd>
          {composed ? (
            `The review stages changed here, version ${composed}`
          ) : (
            <code>{replaces.procedure}</code>
          )}
        </dd>
        <dt>Flow</dt>
        <dd>{flow}</dd>
        <dt>Who plays each part</dt>
        <dd>{parts.length ? parts.join(", ") : "The procedure’s own lab roles"}</dd>
        <dt>Set by</dt>
        <dd>{by}</dd>
      </dl>
    </>
  );
}
