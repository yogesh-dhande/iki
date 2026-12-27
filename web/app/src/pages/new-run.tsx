/**
 * Starting a run: choose an action, fill in its inputs and params, and say
 * why. It opens from an entity's page (or a selection in the grid) with the
 * entities named in its address, `?entities=PRT-000001,PRT-000002`, and
 * offers only the actions that take them.
 *
 * Several entities for an input that takes one make one run for each, all
 * or none (the server checks every one before queuing any).
 */

import { unwrap } from "@ikisci/sdk";
import { useQuery, useQueryClient, useSuspenseQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useEffect, useId, useRef, useState, type RefObject, type SubmitEvent } from "react";

import { iki, problemOf, useApiMutation, type Project } from "../api";
import { inSentence, typeLabel, typesQuery, type Entity, type EntityType } from "../entities";
import { parseLabels } from "../compute";
import { money } from "../costs";
import { FieldInput } from "../entity-inputs";
import {
  blankMessage,
  encode,
  initialDraft,
  isBlank,
  itemField,
  pickedIn,
  type Draft,
  type Schemaed,
  NO_RULES,
} from "../entity-values";
import { reasonFlags, recordsNeeding, recordsReasonText, updatedRecords } from "../change-reasons";
import { fileQuery } from "../files";
import { useForm, useUploadWait } from "../forms";
import { usePageTitle } from "../layout";
import { consentFor, SendsOutside, useSending } from "../outside-apis";
import {
  actionsQuery,
  actionsTakingQuery,
  MAX_BATCH,
  runEntitiesQuery,
  type Action,
  CHECKS_PASS,
  inputField,
  launchCheckQuery,
  type ActionInput,
  type LaunchCheck,
} from "../runs";
import {
  Button,
  buttonClass,
  CheckboxField,
  ConfirmDialog,
  Loading,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { useProject } from "../project";
import { listed } from "../requests";
import { fromStep, StepNote, type FromStep } from "./step-note";
import { useSettled } from "../steady";
import { outputReviewQuery, type OutputReviewBlocker } from "../starters";

const AND = new Intl.ListFormat("en", { type: "conjunction" });

/** How long the form waits, once the person pauses, before it asks the launch checks. */
const CHECK_PAUSE_MS = 400;

/** No answer from the launch checks: for no launch, it says nothing. */
const NOT_CHECKED = { launch: "", errors: CHECKS_PASS, at: 0 };

type Input = ActionInput;

interface Launch {
  inputs: Record<string, string | string[]>;
  params: Record<string, unknown>;
  /** Link inputs from other projects into this one first (ADR 0066). */
  addToProject: boolean;
}

/** Whether entities of `type` can be given to an input taking `wanted`. */
function isA(types: EntityType[], type: string, wanted: string): boolean {
  if (wanted === type || wanted === "iki/core.Entity") return true;
  return types.find((t) => t.name === wanted)?.subtypes.includes(type) ?? false;
}

/** The first input that takes all of `kinds`, as the server picks it. */
function inputTaking(action: Action, kinds: string[], types: EntityType[]): Input | undefined {
  return action.inputs.find((i) => !i.from_project && kinds.every((k) => isA(types, k, i.type)));
}

const TIER: Record<Action["tier"], string> = {
  self_hosted: "on a machine its team registered with Iki",
  backend: "on one of Iki’s backend workers",
  container: "in a container on the deployment’s compute",
  vm: "on a virtual machine of its own",
};

function duration(seconds: number): string {
  if (seconds < 120) return `${String(seconds)} seconds`;
  if (seconds < 2 * 3600) return `${String(Math.round(seconds / 60))} minutes`;
  return `${String(Math.round(seconds / 3600))} hours`;
}

/** What a run may cost (ADR 0070): typically, from its recent runs, and at most, for its
 * timeout, on the machine it would run on. */
function Estimate({ estimate, runs }: { estimate: NonNullable<Action["estimate"]>; runs: number }) {
  const { currency } = estimate;
  const each = runs > 1 ? " each" : "";
  const most = `at most ${money(estimate.timeout_cost, currency)}${each} if it runs for its whole timeout`;
  if (estimate.typical === null) {
    return (
      <>
        Its machine costs {money(estimate.price_per_hour, currency)} an hour: {most}.
      </>
    );
  }
  return (
    <>
      A run typically costs about {money(estimate.typical, currency)}
      {runs > 1
        ? `, ${money(Number(estimate.typical) * runs, currency)} for all ${String(runs)}`
        : ""}{" "}
      <span className="muted">(the median of its last {estimate.runs_seen} that succeeded)</span>,
      and {most}.
    </>
  );
}

export function NewRun() {
  const project = useProject();
  const search = useSearch({ from: "/projects/$slug/runs/new" });
  const types = useSuspenseQuery(typesQuery).data;
  const hrids = search.entities ? [...new Set(search.entities.split(","))] : [];
  usePageTitle(`Run an action · ${project.name}`);

  if (project.can.run.length === 0) {
    return (
      <section className="card form-card" aria-labelledby="new-run-title">
        <h2 className="section-title" id="new-run-title">
          Run an action
        </h2>
        <p>
          {project.archived
            ? `${project.name} is archived, so nothing new can run in it.`
            : `You can’t run actions in ${project.name}. Its Editors run actions on backend workers and their own computers, and its Runners on containers and virtual machines too. A project Admin can change your role.`}
        </p>
      </section>
    );
  }
  if (hrids.length > MAX_BATCH) {
    return (
      <section className="card form-card" aria-labelledby="new-run-title">
        <h2 className="section-title" id="new-run-title">
          Run an action
        </h2>
        <p>
          That’s {hrids.length} entities: an action runs on at most {MAX_BATCH} at once. Choose
          fewer.
        </p>
      </section>
    );
  }
  return (
    <Chooser
      project={project}
      hrids={hrids}
      types={types}
      chosen={search.action}
      fileId={search.file}
      fileParam={search.fileParam}
      step={fromStep(search)}
    />
  );
}

function Chooser({
  project,
  hrids,
  types,
  chosen,
  fileId,
  fileParam,
  step,
}: {
  project: Project;
  fileId: string | undefined;
  fileParam: string | undefined;
  step: FromStep | undefined;
  hrids: string[];
  types: EntityType[];
  chosen: string | undefined;
}) {
  const navigate = useNavigate({ from: "/projects/$slug/runs/new" });
  const given = useQuery({ ...runEntitiesQuery(hrids, project.id), enabled: hrids.length > 0 });
  const entities = hrids.length ? given.data?.entities : [];
  const ambiguous = given.data?.ambiguous ?? [];
  const kinds = [...new Set((entities ?? []).map((e) => e.type))];
  const all = useQuery({ ...actionsQuery, enabled: hrids.length === 0 });
  const taking = useQuery({ ...actionsTakingQuery(kinds), enabled: kinds.length > 0 });
  const file = useQuery({ ...fileQuery(fileId ?? ""), enabled: Boolean(fileId && fileParam) });
  const actions = hrids.length ? taking.data : all.data;

  if (hrids.length && given.isPending) return <Loading label="Loading the entities…" />;
  const missing = hrids.filter(
    (h) => !ambiguous.includes(h) && !(entities ?? []).some((e) => e.hrid === h),
  );
  if (!entities || !actions) return <Loading label="Loading actions…" />;

  const runnable = actions.filter((a) => a.available && project.can.run.includes(a.tier));
  const notHere = actions.filter((a) => !a.available);
  const notYours = actions.filter((a) => a.available && !project.can.run.includes(a.tier));
  const action = runnable.find((a) => a.name === chosen);
  // Opened for one that can't run, from a link: why, before anything is filled in.
  const blocked = [...notHere, ...notYours].find((a) => a.name === chosen);
  const why = !blocked
    ? null
    : blocked.available
      ? `${blocked.label || blocked.name} needs the ${blocked.needs} role in ${project.name}.`
      : `${blocked.label || blocked.name} can’t run here. ${blocked.unavailable_reason ?? "It can’t run on this deployment."}`;
  const about =
    kinds.length === 1
      ? inSentence(
          entities.length === 1
            ? typeLabel(types, kinds[0] ?? "")
            : (types.find((t) => t.name === kinds[0])?.label_plural ?? kinds[0] ?? ""),
        )
      : "these entities";

  return (
    <section className="card form-card" aria-labelledby="new-run-title">
      <h2 className="section-title" id="new-run-title">
        Run an action
      </h2>
      <p>
        In {project.name}: entities it makes belong to {project.name}, and the run is recorded with
        who started it, and why.
      </p>
      {step ? (
        <StepNote step={step}>
          The run is recorded against that step once, even if you press Start again after a timeout.
          It runs in the entry’s project.
        </StepNote>
      ) : null}
      {missing.length ? (
        <div className="alert alert-warning" role="alert">
          <p>
            {missing.join(", ")} {missing.length === 1 ? "isn’t" : "aren’t"} an entity you can read,
            so {missing.length === 1 ? "it’s" : "they’re"} left out.
          </p>
        </div>
      ) : null}
      {ambiguous.length ? (
        <div className="alert alert-warning" role="alert">
          <p>
            {listed(ambiguous)} {ambiguous.length === 1 ? "is" : "are"} in more than one of your
            other projects, so {ambiguous.length === 1 ? "it’s" : "they’re"} left out: add the
            record you mean to {project.name}, then start the run here.
          </p>
        </div>
      ) : null}
      {why ? (
        <div className="alert alert-warning" role="alert">
          <p>{why}</p>
        </div>
      ) : null}
      {runnable.length === 0 ? (
        <p className="empty">
          {hrids.length
            ? `No action you can run here takes ${about}.`
            : "No action you can run here is installed."}
        </p>
      ) : (
        <SelectField
          label="Action"
          value={action?.name ?? ""}
          options={[
            { value: "", label: "Choose an action" },
            ...runnable.map((a) => ({ value: a.name, label: a.label || a.name })),
          ]}
          onChange={(value) => {
            void navigate({
              search: (prev) => ({
                ...prev,
                action: value || undefined,
                file: undefined,
                fileParam: undefined,
              }),
              replace: true,
            });
          }}
        />
      )}
      {notHere.length || notYours.length ? (
        <details className="disclosure">
          <summary>
            {notHere.length + notYours.length} more{" "}
            {notHere.length + notYours.length === 1 ? "action" : "actions"} you can’t run here
          </summary>
          <ul>
            {notYours.map((a) => (
              <li key={a.name}>
                {a.label || a.name}: needs the {a.needs} role in {project.name}.
              </li>
            ))}
            {notHere.map((a) => (
              <li key={a.name}>
                {a.label || a.name}: {a.unavailable_reason ?? "it can’t run on this deployment."}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {action && fileId && file.isPending ? (
        <Loading label="Loading the file…" />
      ) : action ? (
        <RunForm
          key={`${action.name}:${file.data?.id ?? ""}`}
          file={
            file.data && fileParam
              ? { id: file.data.id, name: file.data.name, size: file.data.size, param: fileParam }
              : undefined
          }
          project={project}
          action={action}
          entities={entities}
          each={entities.length ? inputTaking(action, kinds, types) : undefined}
          types={types}
          step={step}
        />
      ) : (
        <div className="actions">
          <Link
            to="/projects/$slug/runs/"
            params={{ slug: project.slug }}
            className={buttonClass("quiet")}
          >
            Cancel
          </Link>
        </div>
      )}
    </section>
  );
}

/** The records a run is opened for, each by its ID, with whose it is where it's another
 * project's record shared with this one. */
function Given({
  entities,
  error,
  project,
}: {
  entities: Entity[];
  error: string | undefined;
  project: Project;
}) {
  const shown = entities.slice(0, 8);
  return (
    <>
      {error ? <p className="field-error">{error}</p> : null}
      <ul className="value-list">
        {shown.map((e) => (
          <li key={e.id}>
            <Link to="/entities/$ref/" params={{ ref: e.hrid }}>
              {e.hrid}
            </Link>
            {e.title !== e.hrid ? <span className="muted"> {e.title}</span> : null}
            {e.owner_project && e.owner_project.id !== project.id ? (
              <span className="muted"> · {e.owner_project.name}</span>
            ) : null}
          </li>
        ))}
      </ul>
      {entities.length > shown.length ? (
        <p className="muted">and {entities.length - shown.length} more</p>
      ) : null}
    </>
  );
}

/**
 * The records a run would create that its project has no review procedure for yet (ADR 0042,
 * ADR 0302). Iki refuses such a run before any of it runs, so the form says so above Start,
 * with each output type's setup, and where an Admin chooses it.
 */
function ReviewUnready({
  id,
  blockers,
  project,
  batch,
  noticeRef,
}: {
  id: string;
  blockers: OutputReviewBlocker[];
  project: Project;
  batch: boolean;
  noticeRef: RefObject<HTMLElement | null>;
}) {
  return (
    <section
      className="alert alert-warning"
      aria-labelledby={`${id}-title`}
      tabIndex={-1}
      ref={noticeRef}
    >
      <h3 className="alert-title" id={`${id}-title`}>
        {batch
          ? "These runs can’t start until their results have a review procedure."
          : "This run can’t start until its results have a review procedure."}
      </h3>
      <div id={`${id}-details`}>
        {blockers.map((blocker) => (
          <p key={blocker.type}>{blocker.detail}</p>
        ))}
      </div>
      <p>
        {project.can.manage && !project.archived ? (
          <Link to="/projects/$slug/settings/starters/" params={{ slug: project.slug }}>
            Open Starters
          </Link>
        ) : (
          `Ask a project Admin to choose ${blockers.length === 1 ? "a review procedure" : "review procedures"}.`
        )}
      </p>
    </section>
  );
}

function RunForm({
  project,
  action,
  entities,
  each,
  types,
  file,
  step,
}: {
  project: Project;
  step?: FromStep | undefined;
  action: Action;
  file?: { id: string; name: string; size: number; param: string } | undefined;
  entities: Entity[];
  each: Input | undefined;
  types: EntityType[];
}) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const params: Schemaed = { values_schema: action.params_schema };
  // An input from the project (ADR 0232) isn't chosen: each run is given every record of
  // its type the project owns.
  const others = action.inputs.filter((i) => i.name !== each?.name && !i.from_project);
  const fromProject = action.inputs.filter((i) => i.from_project);
  const [drafts, setDrafts] = useState<Record<string, Draft>>(() => ({
    ...Object.fromEntries(
      others.map((i) => [`inputs/${i.name}`, i.cardinality === "many" ? [] : null]),
    ),
    ...Object.fromEntries(
      action.params.map((p) => {
        let value = initialDraft(p, params);
        if (file?.param === p.name) {
          const picked = { id: file.id, title: file.name, hrid: "", size: file.size };
          if (p.type === "file") value = picked;
          if (p.type === "list" && itemField(p).type === "file") value = [picked];
        }
        return [`params/${p.name}`, value];
      }),
    ),
  }));
  // The records the run changes whose changes need the operator's reason (ADR 0392), by
  // why: a pending signature lapses, a regulated record's saved value changes, or the
  // record was reopened after a lock. Only adding to a list changes no saved value.
  const needing = recordsNeeding(
    updatedRecords(action.updates, (input) =>
      input === each?.name
        ? entities.filter((e) => !e.locked).map((e) => ({ hrid: e.hrid, ...reasonFlags(e) }))
        : pickedIn([drafts[`inputs/${input}`] ?? null]),
    ),
  );
  const needsChangeReason = needing.size > 0;
  const [reason, setReason] = useState("");
  const [labels, setLabels] = useState("");
  const [agreed, setAgreed] = useState(false);
  // Whether to run even where an identical run succeeded (ADR 0057): by default its results
  // are reused, and nothing runs. Only a deterministic action's runs are ever reused.
  const [fresh, setFresh] = useState(false);
  const sending = useSending(project.id, action.apis);
  const selfHosted = action.tier === "self_hosted";
  const batch = each?.cardinality === "one" && entities.length > 1;
  const tooMany = each?.cardinality === "many" && each.max !== null && entities.length > each.max;
  // What the run creates that the project can't review yet, as Iki would refuse it: read
  // before Start, and as Start's refusal says if setup changed since.
  const client = useQueryClient();
  const review = outputReviewQuery(action.name, project.id);
  const unready = useQuery({ ...review, enabled: action.creates.length > 0 }).data ?? [];
  const reviewNoticeId = useId();
  const reviewNotice = useRef<HTMLElement>(null);
  const [refusedForReview, setRefusedForReview] = useState(0);
  useEffect(() => {
    if (refusedForReview) reviewNotice.current?.focus();
  }, [refusedForReview]);

  // Whether the person agreed to add inputs from other projects to this one: what Start then
  // sends, and what the launch checks read since.
  const [shared, setShared] = useState(false);

  /** The run's inputs, with the ones it's opened for, as one run is sent. */
  function oneRun(inputs: Launch["inputs"]): Launch["inputs"] {
    return each
      ? {
          ...inputs,
          [each.name]:
            each.cardinality === "many" ? entities.map((e) => e.id) : (entities[0]?.id ?? ""),
        }
      : inputs;
  }

  const launch = useApiMutation(async (body: Launch) => {
    const common = {
      project: project.id,
      params: body.params,
      reason: reason.trim(),
      reuse: !(action.deterministic && fresh),
      add_to_project: body.addToProject,
      labels: selfHosted ? parseLabels(labels) : [],
      consent: agreed ? consentFor(action.apis) : [],
      ...(step ? { step: { entry: step.entry, block_id: step.blockId } } : {}),
    };
    if (batch) {
      const made = unwrap(
        await iki.POST("/api/v1/actions/{name}/runs/batch", {
          ...(step ? { headers: { "Idempotency-Key": step.key } } : {}),
          params: { path: { name: action.name } },
          body: {
            ...common,
            each: each.name,
            entities: entities.map((e) => e.id),
            inputs: body.inputs,
          },
        }),
      );
      return { runs: made.runs, batch: made.batch };
    }
    const inputs = oneRun(body.inputs);
    return {
      runs: [
        unwrap(
          await iki.POST("/api/v1/actions/{name}/runs", {
            ...(step ? { headers: { "Idempotency-Key": step.key } } : {}),
            params: { path: { name: action.name } },
            body: { ...common, inputs },
          }),
        ),
      ],
      batch: undefined,
    };
  });
  // A refusal for review setup is said in its notice above Start, not in the form's alert.
  const launchProblem = launch.error ? problemOf(launch.error) : undefined;
  const form = useForm(
    launchProblem?.code === "output_review_unready" ? null : launch.error,
    launch.isPending,
  );
  const uploads = useUploadWait(
    Object.values(drafts),
    batch ? `start the ${String(entities.length)} runs` : "start the run",
  );
  // A launch refused for inputs from other projects, to send again adding them.
  const [outside, setOutside] = useState<{ body: Launch; records: string[] } | null>(null);

  /** What the form would send, and what it lacks first: worked out from what's filled in. */
  function filled() {
    const errors: Record<string, string> = {};
    const inputs: Record<string, string | string[]> = {};
    for (const input of others) {
      const key = `inputs/${input.name}`;
      const field = inputField(input);
      const draft = drafts[key] ?? null;
      if (isBlank(field, draft)) {
        if (!input.optional) errors[key] = `Choose ${inSentence(input.label)}.`;
        continue;
      }
      const encoded = encode(field, draft, NO_RULES);
      if (encoded.ok) inputs[input.name] = encoded.value as string | string[];
      else errors[key] = encoded.error;
    }
    const values: Record<string, unknown> = {};
    for (const param of action.params) {
      const key = `params/${param.name}`;
      const draft = drafts[key] ?? null;
      if (isBlank(param, draft)) {
        if (param.required && param.default === null) errors[key] = blankMessage(param);
        continue;
      }
      const encoded = encode(param, draft, params);
      if (encoded.ok) values[param.name] = encoded.value;
      else errors[key] = encoded.error;
    }
    if (needsChangeReason && !reason.trim()) {
      errors["reason"] = "Give a reason for this run’s changes.";
    }
    if (tooMany) errors[`inputs/${each.name}`] = `This input takes at most ${String(each.max)}.`;
    if (action.apis.length && !agreed) {
      errors["consent"] = "Agree to send this data, or don’t start the run.";
    }
    return { errors, inputs, params: values };
  }

  // The action's own launch checks (ADR 0042), read as the form is filled in, once the
  // person pauses: what Start would refuse, said on its fields before it's pressed. Only for
  // one run that Start could send. Start checks again, and is what refuses.
  const now = filled();
  const checkable =
    action.has_launch_checks &&
    !batch &&
    !uploads.waiting &&
    unready.length === 0 &&
    Object.keys(now.errors).length === 0;
  /** The launch the checks read: the run Start would send, as JSON; "" if it can't. */
  function toCheck(addToProject: boolean): string {
    if (!checkable) return "";
    const body: LaunchCheck = {
      project: project.id,
      inputs: oneRun(now.inputs),
      params: now.params,
      reason: reason.trim(),
      add_to_project: addToProject,
    };
    return JSON.stringify(body);
  }
  const checking = useSettled(toCheck(shared), CHECK_PAUSE_MS);
  const check = useQuery({
    ...launchCheckQuery(action.name, checking),
    enabled: checkable && checking !== "",
  });
  // The latest answer, and the launch it's for, held while the next is asked. A request
  // that failed says nothing, nor does a form that can't be checked.
  const [checked, setChecked] = useState(NOT_CHECKED);
  const latest =
    !checkable || check.isError
      ? NOT_CHECKED
      : check.isSuccess
        ? { launch: checking, errors: check.data, at: check.dataUpdatedAt }
        : checked;
  if (
    latest.launch !== checked.launch ||
    latest.errors !== checked.errors ||
    latest.at !== checked.at
  ) {
    setChecked(latest);
  }
  // What Start says, when pressed, is said as it always was, and stays until the checks
  // answer for a launch other than the one it sent: what's been changed since.
  const [pressed, setPressed] = useState({ launch: "", at: 0 });
  const superseded = checked.at > pressed.at && checked.launch !== pressed.launch;
  // Machine labels are Start's alone: the checks don't read them.
  const labelsError = form.errors["labels"];
  const messages: Record<string, string> = superseded
    ? { ...(labelsError ? { labels: labelsError } : {}), ...checked.errors }
    : form.errors;
  // Heard as they come, once: not what Start said already, which took focus.
  const heard = superseded
    ? Object.entries(checked.errors)
        .filter(([key, message]) => form.errors[key] !== message)
        .map(([, message]) => message)
    : [];

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (uploads.waiting || unready.length) return;
    setPressed({ launch: toCheck(false), at: Date.now() });
    const { errors, inputs, params: values } = filled();
    if (!form.validate(errors)) return;
    start({ inputs, params: values, addToProject: false });
  }

  function start(body: Launch) {
    launch.mutate(body, {
      onError: (error) => {
        const problem = problemOf(error);
        if (problem.code === "output_review_unready") {
          // Setup changed since the form read it: the notice says what Start now needs.
          client.setQueryData(review.queryKey, problem.output_review_blockers);
          setOutside(null);
          setRefusedForReview((n) => n + 1);
        }
        if (problem.code === "inputs_outside_project") {
          // Each by whose it is, where the form knows: one entry's records share its ID.
          const whose = new Map<string, string>();
          for (const e of entities) {
            if (e.owner_project && e.owner_project.id !== project.id) {
              whose.set(e.id, e.owner_project.name);
            }
          }
          for (const picked of pickedIn(Object.values(drafts))) {
            if (picked.project) whose.set(picked.id, picked.project);
          }
          setOutside({
            body,
            records: problem.entities.map((e) => {
              const from = whose.get(e.id);
              return from ? `${e.hrid} (${from})` : e.hrid;
            }),
          });
        }
      },
      onSuccess: ({ runs, batch: made }) => {
        setOutside(null);
        const first = runs[0];
        if (made) {
          const reused = runs.filter((r) => r.reused).length;
          void navigate({ to: "/batches/$ref/", params: { ref: made.hrid } }).then(() => {
            say(
              `Started ${String(runs.length)} runs of ${action.label || action.name}, as ${made.hrid}` +
                (reused
                  ? `. ${String(reused)} reused the results of identical runs, so ran nothing.`
                  : "."),
            );
          });
        } else if (first) {
          void navigate({ to: "/runs/$ref/", params: { ref: first.hrid } }).then(() => {
            say(
              first.reused
                ? `${first.hrid} reused the results of ${first.reused_from?.hrid ?? "an identical run"}.`
                : `Started ${first.hrid}.`,
            );
          });
        }
      },
    });
  }

  const updated = (kind: "fields" | "appends") =>
    action.updates.flatMap((u) => {
      if (!u[kind].length) return [];
      const input = action.inputs.find((i) => i.name === u.input);
      const fields = types.find((t) => t.name === input?.type)?.fields ?? [];
      const labels = u[kind].map((f) => inSentence(fields.find((x) => x.name === f)?.label ?? f));
      return `its ${labels.join(", ")} on the ${inSentence(input?.label ?? u.input)}`;
    });
  const changes = updated("fields");
  const adds = updated("appends");
  const makes = action.creates.map((c) =>
    c.cardinality === "many"
      ? inSentence(types.find((t) => t.name === c.type)?.label_plural ?? c.type)
      : `one ${inSentence(typeLabel(types, c.type))}`,
  );

  return (
    <form {...form.props} onSubmit={submit}>
      {/* Start's "Check the highlighted fields" goes with the fields it meant. */}
      {superseded && !labelsError && Object.keys(form.errors).length ? null : form.alert}
      {action.description ? <p>{action.description}</p> : null}
      <ul className="run-facts">
        <li>
          It runs {TIER[action.tier]}
          {action.labels.length ? (
            <>
              {" "}
              labelled{" "}
              {action.labels.map((label, index) => (
                <span key={label}>
                  {index ? ", " : null}
                  <code>{label}</code>
                </span>
              ))}
            </>
          ) : null}
          {action.environment ? (
            <>
              , in the <code>{action.environment}</code> environment
            </>
          ) : null}
          , for up to {duration(action.timeout)} each time.
        </li>
        {action.estimate ? (
          <li>
            <Estimate estimate={action.estimate} runs={batch ? entities.length : 1} />
          </li>
        ) : null}
        {changes.length ? <li>It changes {changes.join("; ")}.</li> : null}
        {adds.length ? <li>It adds to {adds.join("; ")}, keeping what’s there.</li> : null}
        {makes.length ? <li>It creates {AND.format(makes)}.</li> : null}
        {action.network.length ? (
          <li>It can reach {action.network.join(", ")} on the internet.</li>
        ) : action.apis.length ? null : (
          <li>It can’t reach the internet.</li>
        )}
        {action.apis.some((a) => a.priced) ? (
          <li>Its calls to outside APIs cost money, counted with the run’s cost.</li>
        ) : null}
        {action.apis.some((a) => a.parks) ? (
          <li>While an outside API works on it, it waits without holding a machine.</li>
        ) : null}
        {action.secrets.some((secret) => secret.set) ? (
          <li>
            It gets{" "}
            {action.secrets
              .filter((secret) => secret.set)
              .map((secret) => secret.name)
              .join(", ")}{" "}
            from this deployment’s secrets, which its log never shows.
          </li>
        ) : null}
      </ul>
      {each ? (
        <fieldset className="field">
          <legend>{each.label}</legend>
          {batch ? (
            <p className="field-help">
              One run for each of these {entities.length}: if any can’t run, none is started.
            </p>
          ) : null}
          <Given
            entities={entities}
            project={project}
            error={messages[`inputs/${each.name}`] ?? messages["entities"]}
          />
        </fieldset>
      ) : null}
      {fromProject.map((input) => (
        <div
          className="field"
          key={input.name}
          role="group"
          aria-labelledby={`from-project-${input.name}`}
        >
          <span className="field-label" id={`from-project-${input.name}`}>
            {input.label}
          </span>
          <p className="field-help">
            Every {inSentence(typeLabel(types, input.type))} {project.name} keeps, as each is now.
            {input.description ? ` ${input.description}` : ""}
          </p>
          {messages[`inputs/${input.name}`] ? (
            <p className="field-error" role={superseded ? undefined : "alert"}>
              {messages[`inputs/${input.name}`]}
            </p>
          ) : null}
        </div>
      ))}
      {others.map((input) => (
        <FieldInput
          key={input.name}
          field={inputField(input)}
          type={NO_RULES}
          types={types}
          draft={drafts[`inputs/${input.name}`] ?? null}
          onChange={(draft) => {
            setDrafts((d) => ({ ...d, [`inputs/${input.name}`]: draft }));
          }}
          error={messages[`inputs/${input.name}`]}
          projectId={project.id}
        />
      ))}
      {action.params.map((param) => (
        <FieldInput
          key={param.name}
          field={param}
          type={params}
          types={types}
          draft={drafts[`params/${param.name}`] ?? null}
          onChange={(draft) => {
            setDrafts((d) => ({ ...d, [`params/${param.name}`]: draft }));
          }}
          error={messages[`params/${param.name}`]}
          projectId={project.id}
        />
      ))}
      {selfHosted ? (
        <TextField
          label="Machine labels"
          value={labels}
          onChange={setLabels}
          error={messages["labels"]}
          optional
          help="Only a machine with all of these takes it, such as lab-3 for one lab’s instrument, separated by commas."
        />
      ) : null}
      <TextField
        label="Reason"
        value={reason}
        onChange={setReason}
        error={messages["reason"]}
        maxLength={2000}
        optional={!needsChangeReason}
        multiline
        help={
          needsChangeReason
            ? `${recordsReasonText(needing, "This run")} Your reason is kept on each revision the run makes.`
            : "Why, for the record. It’s kept with the run, and with what it changes."
        }
      />
      {action.deterministic ? (
        <CheckboxField
          label={
            batch
              ? "Run each even if an identical run succeeded"
              : "Run even if an identical run succeeded"
          }
          checked={fresh}
          onChange={setFresh}
          help={
            batch
              ? "Otherwise a run with an identical one reuses its results, and runs nothing."
              : "Otherwise Iki reuses that run’s results, and runs nothing."
          }
        />
      ) : null}
      <SendsOutside
        projectName={project.name}
        statements={action.apis}
        missing={sending.unapproved}
        agreed={agreed}
        onAgree={setAgreed}
        error={messages["consent"]}
      />
      {unready.length ? (
        <ReviewUnready
          id={reviewNoticeId}
          blockers={unready}
          project={project}
          batch={batch}
          noticeRef={reviewNotice}
        />
      ) : null}
      <div className="actions">
        <Button
          type="submit"
          variant="primary"
          busy={launch.isPending}
          busyText="Starting…"
          disabled={sending.blocked || uploads.waiting || unready.length > 0}
          describedBy={
            [
              unready.length ? `${reviewNoticeId}-title ${reviewNoticeId}-details` : undefined,
              uploads.describedBy,
            ]
              .filter(Boolean)
              .join(" ") || undefined
          }
        >
          {batch ? `Start ${String(entities.length)} runs` : "Start run"}
        </Button>
        <Link
          to="/projects/$slug/runs/"
          params={{ slug: project.slug }}
          className={buttonClass("quiet")}
        >
          Cancel
        </Link>
      </div>
      {uploads.note}
      {/* Polite, and there from the start: a field's launch-check message is heard as it
          comes, once, though focus stays where the person is typing. */}
      <p className="visually-hidden" role="status">
        {heard.join(" ")}
      </p>
      <ConfirmDialog
        isOpen={outside !== null}
        title={`Add to ${project.name}?`}
        confirmLabel={batch ? `Add and start ${String(entities.length)} runs` : "Add and start run"}
        confirmVariant="primary"
        busy={launch.isPending}
        problem={
          launchProblem &&
          launchProblem.code !== "inputs_outside_project" &&
          launchProblem.code !== "output_review_unready"
            ? launchProblem
            : undefined
        }
        onCancel={() => {
          setOutside(null);
        }}
        onConfirm={() => {
          if (!outside) return;
          setShared(true);
          setPressed({ launch: toCheck(true), at: Date.now() });
          start({ ...outside.body, addToProject: true });
        }}
      >
        <p>
          {listed(outside?.records ?? [])}{" "}
          {(outside?.records.length ?? 0) > 1 ? "are in other projects" : "is in another project"}.
          A run reads only what’s in its project, so{" "}
          {(outside?.records.length ?? 0) > 1 ? "they’ll" : "it’ll"} be added to {project.name}{" "}
          first, and its members will be able to read{" "}
          {(outside?.records.length ?? 0) > 1 ? "them" : "it"}.
        </p>
        <p>Adding is recorded in each project’s audit log.</p>
      </ConfirmDialog>
    </form>
  );
}
