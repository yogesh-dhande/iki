/**
 * A project's calculations and triggers. Calculations (ADR 0310) keep records' computed
 * values current by themselves, as whoever made the change: on unless an Admin turns one
 * off here, with a reason. Triggers (ADR 0080) are automation: the installed plugins'
 * triggers, which of them are on here and as whom, and what each change fired. Its Admins
 * turn them on and off, as GitHub's repository settings allow Actions and Slack's admins
 * allow workflows.
 */

import { isStale as isStaleProblem, unwrap } from "@ikisci/sdk";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useState } from "react";

import { iki, problemOf, useApiMutation, type Project } from "../api";
import {
  inSentence,
  stateLabel,
  typeLabel,
  typesQuery,
  type EntityType,
  type FieldDef,
} from "../entities";
import { usePageTitle } from "../layout";
import { changedProblem, useRevisioned, type Precondition } from "../revisioned";
import {
  actionsQuery,
  fromPlugin,
  pluginOf,
  projectCalculationsQuery,
  projectTriggersQuery,
  runCredentialsQuery,
  RUNS,
  triggerFiringsQuery,
  type Firing,
  type ProjectCalculation,
  type ProjectTrigger,
  type RunBudgetKind,
  type RunCredential,
} from "../runs";
import {
  Button,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RelativeTime,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { listed } from "../views";
import { useProject } from "../project";
import { FIRING_STATE } from "../status-words";
import { RunBudgetSection } from "./run-budget";

/** How often the firings are read again while some wait to be fired. */
const FIRINGS_REFRESH_MS = 5_000;

function firingTone(state: Firing["state"]): string {
  switch (state) {
    case "launched":
      return "good";
    case "failed":
      return "bad";
    case "skipped":
      return "quiet";
    default:
      return "busy";
  }
}

/** Tiers whose runs wait for the approval of the Admin a trigger runs as. */
function waits(trigger: ProjectTrigger): boolean {
  return trigger.tier === "container" || trigger.tier === "vm";
}

/** What a run budget for the trigger covers unless its Admin chooses otherwise: its tier.
 * Priced outside APIs agree to send data, so they're the Admin's own choice. */
function budgetKinds(trigger: ProjectTrigger): RunBudgetKind[] {
  return trigger.tier === "container" || trigger.tier === "vm" ? [trigger.tier] : [];
}

/** Why its runs wait for approval unless a run budget covers them, after its action's
 * name: “, on the vm tier”; "" if they don't. */
function costlyWords(trigger: ProjectTrigger, priced: boolean): string {
  if (waits(trigger)) return `, on the ${trigger.tier ?? ""} tier`;
  return priced ? ", which calls priced outside APIs" : "";
}

/** "a, b or c". */
function either(items: string[]): string {
  return items.length < 2
    ? (items[0] ?? "")
    : `${items.slice(0, -1).join(", ")} or ${items[items.length - 1] ?? ""}`;
}

/**
 * What a trigger's `field` names, in words: “status”, or for `ref.field`, a field of the record
 * a reference names, “protein’s LIMS ID” (ADR 0312).
 */
function fieldWords(
  name: string,
  type: EntityType | undefined,
  types: EntityType[] | undefined,
): { words: string; field: FieldDef | undefined } {
  const [ref, inner] = name.includes(".") ? name.split(".", 2) : [undefined, name];
  const owner = ref
    ? types?.find((t) => t.name === type?.fields.find((f) => f.name === ref)?.to[0])
    : type;
  const field = owner?.fields.find((f) => f.name === inner);
  const words = inSentence(field?.label ?? inner.replaceAll("_", " "));
  if (!ref) return { words, field };
  const via = type?.fields.find((f) => f.name === ref);
  return { words: `${inSentence(via?.label ?? ref.replaceAll("_", " "))}’s ${words}`, field };
}

/**
 * "Each new protein", "Each sample whose status is set from reviewed to released", "A change
 * to a protein’s organism or sequence": what fires it, as its selector says (ADR 0312).
 */
function firedBy(
  trigger: ProjectTrigger,
  typeLabel: string,
  type: EntityType | undefined,
  types?: EntityType[],
): string {
  if (trigger.event.includes("file_added")) return `Each new ${trigger.format || "matching"} file`;
  if (trigger.event.includes("schedule")) return `Each time its schedule comes round`;
  if (trigger.event.includes("received")) return `Each ${typeLabel} another project sends`;
  const phrases = trigger.event.map((event) => {
    if (event === "created") return `Each new ${typeLabel}`;
    if (event === "registered") return `Each ${typeLabel} new to the registry`;
    if (trigger.field.length === 0) return `Each change to a ${typeLabel}`;
    const named = trigger.field.map((f) => fieldWords(f, type, types));
    if (named.length > 1 || (trigger.to.length === 0 && trigger.from.length === 0)) {
      return `A change to a ${typeLabel}’s ${either(named.map((n) => n.words))}`;
    }
    const [{ words, field }] = named as [ReturnType<typeof fieldWords>];
    const value = (v: string | boolean) =>
      typeof v === "boolean"
        ? v
          ? "yes"
          : "no"
        : inSentence(field?.type === "state" ? stateLabel(field, v) : v);
    const verb = field?.type === "state" ? "is set" : "changes";
    const from = trigger.from.length ? ` from ${either(trigger.from.map(value))}` : "";
    const to = trigger.to.length ? ` to ${either(trigger.to.map(value))}` : "";
    return `Each ${typeLabel} whose ${words} ${verb}${from}${to}`;
  });
  const [first, ...rest] = phrases;
  const fires = [first, ...rest.map((p) => inSentence(p))].join(", and ");
  // Its conditions narrow it (`where`): said, not spelled out.
  return trigger.where ? `${fires}, that its conditions find,` : fires;
}

/** What happened to the record a firing names, by its event (ADR 0311). */
const EVENT_WORDS: Record<Firing["event"], string> = {
  created: "was created",
  registered: "was registered",
  changed: "changed",
  received: "arrived",
  schedule: "was scheduled",
  file_added: "was added",
};

const EDGE_WORDS: Record<string, string> = {
  reference: "references",
  run: "runs",
  file: "files runs read",
};

/** What else each of its runs is given (ADR 0123): "samples, what was derived from it, up
 * to 2 steps away, through references". Empty if nothing. */
export function relatedText(trigger: ProjectTrigger): string {
  const parts = Object.entries(trigger.related).map(([input, r]) => {
    const which =
      r.direction === "downstream" ? "what was derived from it" : "what it was derived from";
    const far = `up to ${String(r.depth)} ${r.depth === 1 ? "step" : "steps"} away`;
    const through = r.edges.length
      ? `, through ${listed(r.edges.map((e) => EDGE_WORDS[e] ?? e))}`
      : "";
    return `${input.replaceAll("_", " ")}, ${which}, ${far}${through}`;
  });
  return parts.join("; ");
}

/** How many related entities each input of a firing's run was given: "2 samples and 0
 * structures". */
function givenText(related: Record<string, number>): string {
  return listed(
    Object.entries(related).map(([input, n]) => `${String(n)} ${input.replaceAll("_", " ")}`),
  );
}

export function ProjectTriggers() {
  const project = useProject();
  usePageTitle(`Triggers · ${project.name}`);
  const triggers = useQuery(projectTriggersQuery(project.id));
  const types = useQuery(typesQuery).data;
  const actions = useQuery(actionsQuery).data;
  // The run budgets of the triggers the reader turned on here (ADR 0050).
  const anyOn = triggers.data?.some((t) => t.enabled) ?? false;
  const credentials = useQuery({ ...runCredentialsQuery, enabled: anyOn });
  const credentialOf = (trigger: ProjectTrigger) =>
    credentials.data?.find(
      (c) => c.kind === "trigger" && c.project === project.id && c.label === trigger.name,
    );
  const priced = (trigger: ProjectTrigger) =>
    actions?.find((a) => a.name === trigger.action)?.apis.some((api) => api.priced) ?? false;
  const label = (name: string) => inSentence(typeLabel(types, name));
  return (
    <>
      <Calculations project={project} label={label} />
      <h2 className="section-title">Triggers</h2>
      <p className="muted">
        A trigger runs one of a plugin’s actions by itself when entities in {project.name} are
        created or change, when a file is added, when another project sends it a request, or on a
        schedule. It’s off until one of the project’s Admins turns it on, and its runs are launched
        as that Admin, or for a schedule or a request as the service account they choose. Runs on
        the container and VM tiers, and runs that call priced outside APIs, wait for the Admin’s
        approval, unless the Admin gives the trigger a monthly run budget. What a triggered run
        changes never fires a trigger, so triggers can’t set each other off.
      </p>
      {triggers.isPending ? <Loading label="Loading triggers…" /> : null}
      {triggers.error ? <ProblemAlert problem={problemOf(triggers.error)} /> : null}
      {anyOn && credentials.isPending ? <Loading label="Loading run budgets…" /> : null}
      {credentials.error ? <ProblemAlert problem={problemOf(credentials.error)} /> : null}
      {triggers.data?.length === 0 ? (
        <p className="muted empty">No installed plugin has a trigger.</p>
      ) : null}
      {triggers.data?.length ? (
        <ul className="rows" aria-label="Triggers">
          {triggers.data.map((t) => (
            <TriggerRow
              key={t.name}
              project={project}
              trigger={t}
              credential={credentialOf(t)}
              priced={priced(t)}
              fires={firedBy(
                t,
                label(t.type),
                types?.find((type) => type.name === t.type),
                types,
              )}
            />
          ))}
        </ul>
      ) : null}
      {triggers.data?.length ? <Firings project={project} triggers={triggers.data} /> : null}
    </>
  );
}

/** The installed calculations, and whether each is on here. */
function Calculations({ project, label }: { project: Project; label: (type: string) => string }) {
  const calculations = useQuery(projectCalculationsQuery(project.id));
  if (calculations.isPending) return <Loading label="Loading calculations…" />;
  if (calculations.error) return <ProblemAlert problem={problemOf(calculations.error)} />;
  if (!calculations.data.length) return null;
  return (
    <section aria-labelledby="calculations-title">
      <h2 className="section-title" id="calculations-title">
        Calculations
      </h2>
      <p className="muted">
        A calculation keeps a record’s computed values current by itself: it runs as each record is
        made, and again whenever what it reads changes, as whoever made the change, where they may
        run it. Elsewhere the record says it needs working out again. They’re on in every project;
        an Admin can turn one off here, with a reason the audit trail keeps.
      </p>
      <ul className="rows" aria-label="Calculations">
        {calculations.data.map((c) => (
          <CalculationRow key={c.name} project={project} calculation={c} type={label(c.type)} />
        ))}
      </ul>
    </section>
  );
}

/** "sequence, and its protein’s molecular weight": what a calculation reads. */
function readsText(calculation: ProjectCalculation): string {
  return listed(
    calculation.reads.map((read) => {
      const [first, ...rest] = read.split(".");
      const words = (s: string) => s.replaceAll("_", " ");
      return rest.length
        ? `its ${words(first ?? "")}’s ${words(rest.join(" "))}`
        : `its ${words(read)}`;
    }),
  );
}

function CalculationRow({
  project,
  calculation,
  type,
}: {
  project: Project;
  calculation: ProjectCalculation;
  type: string;
}) {
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const { say } = useMessages();
  const turningOff = calculation.enabled;
  const change = useApiMutation(async (header: Precondition) => {
    const params = { path: { project_id: project.id, name: calculation.name }, header };
    return unwrap(
      turningOff
        ? await iki.POST("/api/v1/projects/{project_id}/calculations/{name}/disable", {
            params,
            body: { reason: reason.trim() },
          })
        : await iki.POST("/api/v1/projects/{project_id}/calculations/{name}/enable", {
            params,
          }),
    );
  });
  // The setting as it was read when the dialog opened: never changed, it's sent with
  // If-None-Match: *.
  const setting = calculation.revision === null ? null : { revision: calculation.revision };
  const rev = useRevisioned(setting, {
    open: asking,
    error: change.error,
    refresh: [...RUNS, "calculations", project.id],
  });
  const close = () => {
    setAsking(false);
    setReason("");
    change.reset();
  };
  const other = fromPlugin(calculation.name, "");
  const stale = isStaleProblem(change.error);
  return (
    <li className="row">
      <div className="row-main">
        <span className="row-title">{calculation.label}</span>
        <span className="row-meta">
          Works out each {type}’s {listed(calculation.writes.map((w) => w.replaceAll("_", " ")))}{" "}
          from {readsText(calculation)}
          {other}.
          {calculation.recheck
            ? " An edit of what it reads clears what it worked out as it’s saved, noting that it needs re-verification."
            : ""}
          {calculation.description ? ` ${calculation.description}` : ""}
        </span>
        <span className="row-meta">
          {calculation.enabled ? (
            calculation.changed_by && calculation.changed_at ? (
              <>
                On: {calculation.changed_by.name} turned it on again{" "}
                <RelativeTime value={calculation.changed_at} />
              </>
            ) : (
              <>On, as in every project</>
            )
          ) : (
            <>
              {calculation.changed_by?.name ?? "An Admin"} turned it off{" "}
              {calculation.changed_at ? <RelativeTime value={calculation.changed_at} /> : null}:{" "}
              {calculation.reason}
            </>
          )}
          {calculation.flagged
            ? ` · ${String(calculation.flagged)} ${calculation.flagged === 1 ? "record waits" : "records wait"} to be worked out again`
            : ""}
        </span>
      </div>
      <div className="row-tags">
        <span className={`badge ${calculation.enabled ? "badge-good" : "badge-muted"}`}>
          {calculation.enabled ? "On" : "Off"}
        </span>
        {calculation.can.disable || calculation.can.enable ? (
          <Button
            variant={calculation.enabled ? "quiet" : "primary"}
            onClick={() => {
              setAsking(true);
            }}
          >
            {calculation.enabled ? "Turn off" : "Turn on"}
          </Button>
        ) : null}
      </div>
      <ConfirmDialog
        isOpen={asking}
        title={`${turningOff ? "Turn off" : "Turn on"} “${calculation.label}” in ${project.name}?`}
        confirmLabel={turningOff ? "Turn off" : "Turn on"}
        confirmVariant={turningOff ? "danger" : "primary"}
        cancelLabel={turningOff ? "Keep it on" : "Cancel"}
        confirmDisabled={turningOff && !reason.trim()}
        busy={change.isPending || rev.rereading}
        problem={
          rev.changed
            ? changedProblem(
                "Someone changed this calculation’s setting meanwhile: here it is now.",
              )
            : change.error && !stale
              ? problemOf(change.error)
              : undefined
        }
        onCancel={close}
        onConfirm={() => {
          rev.submit((header) => {
            change.mutate(header, {
              onSuccess: () => {
                say(
                  turningOff
                    ? `“${calculation.label}” is off in ${project.name}.`
                    : `“${calculation.label}” is on in ${project.name}.`,
                );
                close();
              },
            });
          });
        }}
      >
        {turningOff ? (
          <>
            <p>
              From now on it doesn’t run by itself in {project.name}. Changes to what it reads still
              flag the records that need it worked out again, and anyone who may run it can.
              {calculation.recheck
                ? " An edit of what it reads still clears what it worked out."
                : ""}{" "}
              Runs it already started carry on.
            </p>
            <TextField
              label="Why turn it off here?"
              help="The audit trail keeps it, and the project sees it."
              value={reason}
              onChange={setReason}
              maxLength={2000}
            />
          </>
        ) : (
          <p>
            From now on it runs by itself in {project.name} again, as whoever changes what it reads.
            Records flagged while it was off stay flagged until someone runs it on them.
          </p>
        )}
      </ConfirmDialog>
    </li>
  );
}

function stateLine(trigger: ProjectTrigger) {
  if (trigger.enabled && trigger.enabled_by) {
    return (
      <>
        On since <RelativeTime value={trigger.enabled_at ?? ""} />, running as{" "}
        {trigger.run_as
          ? `${trigger.run_as.name} on ${trigger.enabled_by.name}’s authority`
          : trigger.enabled_by.name}
        {trigger.next_run_at ? (
          <>
            {" "}
            · next <RelativeTime value={trigger.next_run_at} />
          </>
        ) : null}
        {trigger.last_fired_at ? (
          <>
            {" "}
            · last fired <RelativeTime value={trigger.last_fired_at} />
          </>
        ) : null}
      </>
    );
  }
  if (trigger.disabled_at && trigger.disabled_reason) {
    return (
      <>
        {trigger.disabled_by?.name ?? "Iki"} turned it off{" "}
        <RelativeTime value={trigger.disabled_at} />: {trigger.disabled_reason}
      </>
    );
  }
  if (trigger.disabled_at && trigger.disabled_by) {
    return (
      <>
        Turned off by {trigger.disabled_by.name} <RelativeTime value={trigger.disabled_at} />
      </>
    );
  }
  return <>Never turned on here</>;
}

function TriggerRow({
  project,
  trigger,
  fires,
  credential,
  priced,
}: {
  project: Project;
  trigger: ProjectTrigger;
  fires: string;
  /** Its enablement, when the reader turned it on: its run budget is theirs to set. */
  credential: RunCredential | undefined;
  /** Its action calls priced outside APIs. */
  priced: boolean;
}) {
  const [asking, setAsking] = useState<"enable" | "disable" | null>(null);
  const scheduled = trigger.event.includes("schedule");
  // On a schedule or a request's arrival, nobody here made it happen: its runs are a
  // service account's, on the Admin's authority (ADR 0081, ADR 0232).
  const byAccount = trigger.runs_as_account;
  const [runAs, setRunAs] = useState(trigger.run_as?.id ?? trigger.run_as_choices[0]?.id ?? "");
  const { say } = useMessages();
  const change = useApiMutation(async (verb: "enable" | "disable") => {
    const params = { path: { project_id: project.id, name: trigger.name } };
    return unwrap(
      verb === "enable"
        ? await iki.POST("/api/v1/projects/{project_id}/triggers/{name}/enable", {
            params,
            body: byAccount ? { run_as: runAs } : {},
          })
        : await iki.POST("/api/v1/projects/{project_id}/triggers/{name}/disable", {
            params,
            body: { reason: "" },
          }),
    );
  });
  const close = () => {
    setAsking(null);
    change.reset();
  };
  const onAsSomeoneElse = trigger.enabled && trigger.can.enable;
  const account = trigger.run_as_choices.find((c) => c.id === runAs);
  const enableLabel = !onAsSomeoneElse ? "Turn on" : byAccount ? "Change" : "Run as me";
  // Another plugin's action (ADR 0298): “, from the iki/protein plugin”.
  const other = fromPlugin(trigger.action, trigger.plugin);
  const costly = costlyWords(trigger, priced);
  const budgeted = Boolean(credential?.preauthorisation);
  return (
    <li className="row">
      <div className="row-main">
        <span className="row-title">{trigger.label}</span>
        <span className="row-meta">
          {scheduled ? (
            <>
              On the schedule <code>{trigger.schedule}</code> ({trigger.timezone}), it starts a run
              of {trigger.action_label}
              {other} in {project.name}
            </>
          ) : (
            <>
              {fires} {trigger.event.includes("received") ? "to" : "in"} {project.name} starts a run
              of {trigger.action_label}
              {other}
            </>
          )}
          {costly ? `${costly}: each waits for approval unless a run budget covers it` : ""}.
          {trigger.description ? ` ${trigger.description}` : ""}
        </span>
        {relatedText(trigger) ? (
          <span className="row-meta">
            Each run is also given, from {project.name}: {relatedText(trigger)}. All of them, or the
            run doesn’t start.
          </span>
        ) : null}
        <span className="row-meta">{stateLine(trigger)}</span>
        {trigger.why_not_enable && !trigger.enabled ? (
          <span className="row-meta">You can’t turn it on: {trigger.why_not_enable}</span>
        ) : null}
        {trigger.enabled && credential && (costly || budgeted) ? (
          <RunBudgetSection
            credential={credential}
            what={`“${trigger.label}”`}
            kinds={budgetKinds(trigger)}
            where={project.name}
          />
        ) : null}
      </div>
      <div className="row-tags">
        <span className={`badge ${trigger.enabled ? "badge-good" : "badge-muted"}`}>
          {trigger.enabled ? "On" : "Off"}
        </span>
        {trigger.can.enable ? (
          <Button
            variant={trigger.enabled ? "quiet" : "primary"}
            onClick={() => {
              setAsking("enable");
            }}
          >
            {enableLabel}
          </Button>
        ) : null}
        {trigger.can.disable ? (
          <Button
            onClick={() => {
              setAsking("disable");
            }}
          >
            Turn off
          </Button>
        ) : null}
      </div>
      <ConfirmDialog
        isOpen={asking === "enable"}
        title={
          !onAsSomeoneElse
            ? `Turn on “${trigger.label}”?`
            : byAccount
              ? `Change who “${trigger.label}” runs as?`
              : `Run “${trigger.label}” as you?`
        }
        confirmLabel={enableLabel}
        confirmVariant="primary"
        busy={change.isPending}
        problem={change.error ? problemOf(change.error) : undefined}
        onCancel={close}
        onConfirm={() => {
          change.mutate("enable", {
            onSuccess: () => {
              close();
              say(
                byAccount
                  ? `“${trigger.label}” is on, and runs as ${account?.name ?? "the service account"}.`
                  : `“${trigger.label}” is on, and runs as you.`,
              );
            },
          });
        }}
      >
        {scheduled ? (
          <>
            <p>
              Each time <code>{trigger.schedule}</code> ({trigger.timezone}) comes round, a run of{" "}
              {trigger.action_label} starts in {project.name}, as the service account you choose, on
              your authority. One never starts while the last is still running, and each is told
              when the last that succeeded was for, to carry on from there.
            </p>
            <SelectField
              label="Runs as"
              value={runAs}
              options={trigger.run_as_choices.map((c) => ({ value: c.id, label: c.name }))}
              onChange={setRunAs}
            />
          </>
        ) : byAccount ? (
          <>
            <p>
              {fires} will start a run of {trigger.action_label} in {project.name}, as the service
              account you choose, on your authority, and recorded as started by this trigger.
              Another project sent the request, so the run isn’t anyone’s here.
              {relatedText(trigger)
                ? ` Each run is also given what you can read in ${project.name} of: ${relatedText(trigger)}.`
                : ""}
            </p>
            <SelectField
              label="Runs as"
              value={runAs}
              options={trigger.run_as_choices.map((c) => ({ value: c.id, label: c.name }))}
              onChange={setRunAs}
            />
          </>
        ) : (
          <p>
            {fires} in {project.name} will start a run of {trigger.action_label}, launched as you
            and recorded as started by this trigger.
            {onAsSomeoneElse && trigger.enabled_by
              ? ` It runs as ${trigger.enabled_by.name} now.`
              : ""}
            {relatedText(trigger)
              ? ` Each run is also given what you can read in ${project.name} of: ${relatedText(trigger)}. If there are more than its action takes, or they take too long to find, the run doesn’t start, and the firing says why.`
              : ""}
          </p>
        )}
        {other ? (
          <p>
            {trigger.action_label} is an action of the {pluginOf(trigger.action)} plugin. Its runs
            are that plugin’s, as it declares them: its environment, settings, secrets and what it
            may change. This trigger decides only when they start.
          </p>
        ) : null}
        {costly ? (
          <p>
            {waits(trigger)
              ? `Its runs are on the ${trigger.tier ?? ""} tier`
              : "Its runs call priced outside APIs"}
            , so each waits for your approval before it starts. Once it’s on, you can give it a
            monthly run budget: runs within it start without asking.
          </p>
        ) : (
          <p>
            Its runs are on the {trigger.tier} tier, and start without asking. The project’s budget
            still applies.
          </p>
        )}
        <p>
          If {byAccount ? "you or the service account lose" : "you lose"} the role to run it here,
          Iki turns it off and tells the project’s Admins.
        </p>
      </ConfirmDialog>
      <ConfirmDialog
        isOpen={asking === "disable"}
        title={`Turn off “${trigger.label}”?`}
        confirmLabel="Turn off"
        cancelLabel="Keep it on"
        busy={change.isPending}
        problem={change.error ? problemOf(change.error) : undefined}
        onCancel={close}
        onConfirm={() => {
          change.mutate("disable", {
            onSuccess: () => {
              close();
              say(`“${trigger.label}” is off.`);
            },
          });
        }}
      >
        <p>
          {`${
            scheduled
              ? "Its schedule stops"
              : byAccount
                ? "Requests sent from now on start nothing"
                : "Changes from now on start nothing"
          }. Runs it already started carry on, and an Admin can turn it on again.`}
          {budgeted ? " Its run budget ends with it. Turned on again, it needs a new one." : ""}
        </p>
      </ConfirmDialog>
    </li>
  );
}

/** Whose authority a firing launched its run on: the Admin who had turned its trigger on
 * then (ADR 0080), never whoever has it now. */
function authorityText(f: Firing): string {
  if (f.enabled_by) return ` · on ${f.enabled_by.name}’s authority`;
  return f.state === "launched" ? " · the Admin who authorised it isn’t recorded" : "";
}

function Firings({ project, triggers }: { project: Project; triggers: ProjectTrigger[] }) {
  const { trigger } = useSearch({ from: "/projects/$slug/automation/triggers" });
  const navigate = useNavigate();
  const firings = useInfiniteQuery({
    ...triggerFiringsQuery(project.id, trigger),
    refetchInterval: (query) =>
      query.state.data?.pages.some((p) => p.items.some((f) => f.state === "pending"))
        ? FIRINGS_REFRESH_MS
        : false,
  });
  const items = firings.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section aria-labelledby="firings-title">
      <h2 className="section-title" id="firings-title">
        What they fired
      </h2>
      <div className="toolbar toolbar-compact">
        <SelectField
          label="Trigger"
          compact
          value={trigger ?? ""}
          options={[
            { value: "", label: "Every trigger" },
            ...triggers.map((t) => ({ value: t.name, label: t.label })),
          ]}
          onChange={(value) => {
            void navigate({
              to: "/projects/$slug/automation/triggers/",
              params: { slug: project.slug },
              search: value ? { trigger: value } : {},
            });
          }}
        />
      </div>
      {firings.isPending ? <Loading label="Loading what triggers fired…" /> : null}
      {firings.error ? <ProblemAlert problem={problemOf(firings.error)} /> : null}
      {firings.isSuccess && items.length === 0 ? (
        <p className="muted empty">Nothing yet. Each change a trigger fires on is listed here.</p>
      ) : null}
      {items.length ? (
        <ul className="rows" aria-label="Firings">
          {items.map((f) => (
            <li className="row" key={f.id}>
              <div className="row-main">
                <span className="row-title">
                  {f.entity ? (
                    <>
                      <Link to="/entities/$ref/" params={{ ref: f.entity.hrid }}>
                        {f.entity.hrid}
                      </Link>{" "}
                      {f.by_reference ? (
                        // A change to a record it refers to fired it (ADR 0312).
                        f.source ? (
                          <>
                            refers to{" "}
                            <Link to="/entities/$ref/" params={{ ref: f.source.hrid }}>
                              {f.source.hrid}
                            </Link>
                            , which changed
                          </>
                        ) : (
                          "refers to a record you can’t read, which changed"
                        )
                      ) : (
                        EVENT_WORDS[f.event]
                      )}
                    </>
                  ) : f.file_id ? (
                    <Link to="/files/$id/" params={{ id: f.file_id }}>
                      File added
                    </Link>
                  ) : f.event === "file_added" ? (
                    "A file was added"
                  ) : f.event === "schedule" ? (
                    <>
                      Scheduled for <RelativeTime value={f.scheduled_for ?? f.created_at} />
                    </>
                  ) : (
                    "An entity you can’t read changed"
                  )}
                </span>
                <span className="row-meta">
                  {f.label}
                  {f.revision !== null ? ` · revision ${String(f.revision)}` : ""}
                  {f.event === "schedule" ? (
                    f.since ? (
                      <>
                        {" "}
                        · since the run for <RelativeTime value={f.since} />
                      </>
                    ) : (
                      " · its first"
                    )
                  ) : null}{" "}
                  · <RelativeTime value={f.created_at} />
                  {f.run ? (
                    <>
                      {" · "}
                      <Link to="/runs/$ref/" params={{ ref: f.run.hrid }}>
                        {f.run.hrid}
                      </Link>
                    </>
                  ) : null}
                  {f.related ? ` · given ${givenText(f.related)}` : ""}
                  {authorityText(f)}
                  {f.error ? ` · ${f.error.message}` : ""}
                </span>
              </div>
              <div className="row-tags">
                <span className={`badge badge-${firingTone(f.state)}`}>
                  {FIRING_STATE[f.state]}
                </span>
              </div>
            </li>
          ))}
        </ul>
      ) : null}
      {firings.hasNextPage ? (
        <div className="actions">
          <Button
            busy={firings.isFetchingNextPage}
            busyText="Loading…"
            onClick={() => void firings.fetchNextPage()}
          >
            Show older
          </Button>
        </div>
      ) : null}
    </section>
  );
}
