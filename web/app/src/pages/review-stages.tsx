/**
 * A type's review stages (ADR 0370): the flow new records of the type follow, in a project
 * or by the deployment's default, as steps after the state records start in. Each step is
 * one stage, or several signed in parallel by different people; each stage has a name, the
 * lab role whose holders sign it and what its signature means. A step also says whom its
 * signers must be someone other than, and whether they can return the record for
 * correction.
 *
 * A project's Admins edit its stages, an Org Admin the deployment's default; everyone who
 * can read them sees them and their versions. Steps move with buttons, not by dragging.
 * The server checks the draft as the Admin edits, the way it checks a plugin's procedure
 * file: each problem shows next to its step, and the flow diagram previews the draft as the
 * server would enforce it. Saving needs a reason and installs the next version, which
 * records made from then on follow. Records already made keep the version they started
 * with.
 */

import { isApiError } from "@ikisci/sdk";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";
import { useEffect, useId, useMemo, useState, type SubmitEvent } from "react";

import { labRolesQuery, problemOf, useApiMutation } from "../api";
import { typeFlowQuery } from "../flow";
import { FlowDiagram, useRoleLabels } from "../flow-diagram";
import { useForm } from "../forms";
import { usePageTitle } from "../layout";
import { useProject } from "../project";
import {
  addStep,
  compositionCheckQuery,
  compositionQuery,
  joinWithNext,
  MAX_STAGES,
  MAX_STEPS,
  MEANINGS,
  moveStep,
  problemsByPlace,
  regulatedWords,
  removeStep,
  saveComposition,
  splitStage,
  type Composition,
  type CompositionDraft,
  type CompositionProblem,
  type CompositionStep,
  type CompositionVersion,
} from "../review-compositions";
import {
  Badge,
  Button,
  CheckboxesField,
  CheckboxField,
  ConfirmDialog,
  Loading,
  PageHeader,
  ProblemAlert,
  RelativeTime,
  SelectField,
  TextField,
  useLeaveGuard,
  useMessages,
} from "../ui";

/** Project settings → Starters → a type's review stages. */
export function ProjectReviewStages() {
  const project = useProject();
  const { _splat: type = "" } = useParams({ strict: false });
  const composition = useQuery(compositionQuery(type, project.id));
  usePageTitle(`Review stages · ${composition.data?.type_label ?? type} · ${project.name}`);
  return (
    <div className="columns">
      <section className="card card-wide starter-intro">
        <h2 className="section-title">Review stages of {composition.data?.type_label ?? type}</h2>
        <p className="muted">
          The steps new {composition.data?.type_label ?? type} records in {project.name} go through
          to be released, and who signs each.
        </p>
        <p>
          <Link to="/projects/$slug/settings/starters/" params={{ slug: project.slug }}>
            Back to starters
          </Link>
        </p>
      </section>
      <Stages query={composition} type={type} project={project.id} where={project.name} />
    </div>
  );
}

/** Admin → Review procedures → a type's default review stages. */
export function DeploymentReviewStages() {
  const { _splat: type = "" } = useParams({ strict: false });
  const composition = useQuery(compositionQuery(type, undefined));
  const label = composition.data?.type_label ?? type;
  usePageTitle(`Default review stages · ${label}`);
  return (
    <>
      <PageHeader title={`Default review stages of ${label}`} />
      <section className="card card-wide">
        <p className="muted">
          Every project that hasn’t chosen its own review for {label} follows these steps.
        </p>
        <p>
          <Link to="/admin/review-procedures/">Back to review procedures</Link>
        </p>
      </section>
      <Stages query={composition} type={type} project={undefined} where="the deployment" />
    </>
  );
}

function Stages({
  query,
  type,
  project,
  where,
}: {
  query: ReturnType<typeof useQuery<Composition>>;
  type: string;
  project: string | undefined;
  where: string;
}) {
  if (query.isPending) return <Loading label="Loading its review stages" />;
  if (query.error) return <ProblemAlert problem={problemOf(query.error)} />;
  const composition = query.data;
  if (!composition.current || !composition.draft) {
    return (
      <section className="card card-wide">
        <p className="empty">
          No review is chosen for {composition.type_label} here yet. Apply a starter first; its
          stages can then be changed here.
        </p>
      </section>
    );
  }
  return (
    <>
      <Current composition={composition} where={where} />
      {composition.can_edit ? (
        <Editor
          // A new version read starts the draft again from it.
          key={composition.current.procedure}
          composition={composition}
          draft={composition.draft}
          type={type}
          project={project}
          where={where}
        />
      ) : (
        <ReadOnly composition={composition} type={type} project={project} />
      )}
      <Versions composition={composition} />
    </>
  );
}

/** What new records follow now, and where it came from. */
function Current({ composition, where }: { composition: Composition; where: string }) {
  const current = composition.current;
  if (!current) return null;
  return (
    <section className="card card-wide" aria-labelledby="stages-current">
      <div className="section-header">
        <h2 className="section-title" id="stages-current">
          What new records follow
        </h2>
        <span className="tags">
          <Badge muted>Version {current.version}</Badge>
          {composition.regulated ? <Badge>Regulated</Badge> : null}
        </span>
      </div>
      <p>
        New {composition.type_label} records in {where} follow {current.procedure_label},{" "}
        {current.flow_label}, version {current.version}
        {current.owner === "app" && current.composed
          ? `, saved by ${current.composed.composed_by.name}`
          : current.plugin
            ? ` from the ${current.plugin} plugin`
            : ""}
        {current.inherited ? ", the deployment’s default" : ""}.
      </p>
      {current.owner === "plugin" && composition.can_edit ? (
        <p className="muted">
          Saving makes a copy owned by {where}. The plugin’s procedure stays as it is.
        </p>
      ) : null}
      {composition.regulated ? <p className="muted">{regulatedWords(composition)}</p> : null}
      <p className="muted">
        Records already made keep the version they started with, and their signatures.
      </p>
    </section>
  );
}

/** The current steps as a reader sees them, and the flow drawn. */
function ReadOnly({
  composition,
  type,
  project,
}: {
  composition: Composition;
  type: string;
  project: string | undefined;
}) {
  const roles = useRoleLabels();
  const drawn = useQuery(typeFlowQuery(type, { project }));
  const current = composition.current;
  const found = drawn.data?.review?.flows.find(
    (f) => f.procedure === current?.procedure && f.flow === current.flow,
  );
  const draft = composition.draft;
  if (!draft) return null;
  return (
    <section className="card card-wide starter" aria-labelledby="stages-steps">
      <h2 className="section-title" id="stages-steps">
        Steps
      </h2>
      {composition.why_not ? <p className="muted">{composition.why_not}</p> : null}
      <ol className="stages-read">
        <li>{composition.open_label ?? "Recorded"}: where every record starts.</li>
        {draft.steps.map((step) => (
          <li key={step.key}>
            <strong>{step.label}</strong>
            {step.stages.length > 1 ? " (in parallel)" : ""}:{" "}
            {step.stages
              .map((s) => [s.label, roles[s.role] ?? s.role].filter(Boolean).join(" by "))
              .join("; ")}
            .
          </li>
        ))}
      </ol>
      {found?.field ? (
        <div className="starter-flow">
          <FlowDiagram flow={found.field} roles={roles} words="hidden" />
        </div>
      ) : null}
    </section>
  );
}

/** A draft debounced: the server is asked once the Admin pauses. */
function useSettled<T>(value: T, ms = 350): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => {
      setSettled(value);
    }, ms);
    return () => {
      clearTimeout(timer);
    };
  }, [value, ms]);
  return settled;
}

function Editor({
  composition,
  draft: start,
  type,
  project,
  where,
}: {
  composition: Composition;
  draft: CompositionDraft;
  type: string;
  project: string | undefined;
  where: string;
}) {
  const { say } = useMessages();
  const client = useQueryClient();
  const labRoles = useQuery(labRolesQuery);
  const roles = useRoleLabels();
  const [draft, setDraft] = useState<CompositionDraft>(start);
  const [reason, setReason] = useState("");
  const [moved, setMoved] = useState("");
  const settled = useSettled(draft);
  const checked = useQuery({
    ...compositionCheckQuery(type, project, settled),
    placeholderData: keepPreviousData,
  });
  const basedOn = composition.current?.procedure ?? "";
  const save = useApiMutation(() => saveComposition(type, project, draft, reason.trim(), basedOn));
  const form = useForm(save.error, save.isPending);
  const unsaved = JSON.stringify(draft) !== JSON.stringify(start) && !save.isSuccess;
  const leave = useLeaveGuard(unsaved || reason.trim() !== "");

  // The problems saving found, else those the last check found, each next to its step.
  const refused = isApiError(save.error, "review_composition_invalid")
    ? save.error.problem.problems
    : undefined;
  const fresh = checked.data && !checked.isPlaceholderData && settled === draft;
  const problems: readonly CompositionProblem[] = refused ?? checked.data?.problems ?? [];
  const placed = problemsByPlace(problems);
  const roleOptions = useMemo(
    () =>
      (labRoles.data ?? [])
        .map((r) => ({ value: r.name, label: r.label }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    [labRoles.data],
  );
  // The last flow without problems stays drawn while a draft has some.
  const [shown, setShown] = useState(checked.data?.field ?? null);
  const field = checked.data?.field ?? null;
  if (field && field !== shown) setShown(field);

  function steps(next: CompositionStep[]) {
    save.reset();
    setDraft({ ...draft, steps: next });
  }
  function step(index: number, change: Partial<CompositionStep>) {
    steps(draft.steps.map((s, i) => (i === index ? { ...s, ...change } : s)));
  }
  function move(index: number, by: -1 | 1) {
    const label = (draft.steps[index]?.label ?? "") || `Step ${String(index + 2)}`;
    steps(moveStep(draft.steps, index, by));
    setMoved(
      `Moved ${label} to step ${String(index + by + 2)} of ${String(draft.steps.length + 1)}.`,
    );
    // Focus stays on the button pressed, which moved with its step.
    const key = draft.steps[index]?.key ?? "";
    requestAnimationFrame(() => {
      document
        .querySelector<HTMLButtonElement>(
          `[data-moves="${CSS.escape(key)}"] button:nth-of-type(${by === -1 ? "1" : "2"})`,
        )
        ?.focus();
    });
  }

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (
      !form.validate({
        reason:
          !reason.trim() &&
          "Say why: a review procedure is a controlled document, and each version keeps its reason.",
      })
    )
      return;
    save.mutate(undefined, {
      onSuccess: (saved) => {
        client.setQueryData(compositionQuery(type, project).queryKey, saved);
        setReason("");
        say(
          `Saved version ${String(saved.current?.version ?? "")}. New ${composition.type_label} records in ${where} follow it.`,
        );
      },
      onError: () => {
        // Each problem is next to its step; the first one's control takes focus.
        requestAnimationFrame(() => {
          document.querySelector<HTMLElement>('[data-stages] [aria-invalid="true"]')?.focus();
        });
      },
    });
  }

  const changed = isApiError(save.error, "review_composition_changed") ? save.error : null;
  const total = draft.steps.length + 1;
  return (
    <section className="card card-wide starter" aria-labelledby="stages-edit">
      <h2 className="section-title" id="stages-edit">
        Change the steps
      </h2>
      <p className="muted">
        Each step is signed before the next. Several stages in one step are signed in parallel, each
        by a different person, and all of them must sign.
      </p>
      <form {...form.props} onSubmit={submit} data-stages>
        {changed ? (
          <div className="alert alert-error" role="alert">
            <p>{changed.problem.detail}</p>
            <Button
              onClick={() => {
                void client.invalidateQueries({
                  queryKey: compositionQuery(type, project).queryKey,
                });
              }}
            >
              Load the current version
            </Button>
          </div>
        ) : refused || placed.flow.length ? null : (
          form.alert
        )}
        {placed.flow.length ? (
          <div className="alert alert-error" role={refused ? "alert" : undefined}>
            <ul>
              {placed.flow.map((p) => (
                <li key={p.code + p.message}>{p.message}</li>
              ))}
            </ul>
          </div>
        ) : null}
        <TextField
          label="Flow name"
          value={draft.label}
          onChange={(label) => {
            save.reset();
            setDraft({ ...draft, label });
          }}
          maxLength={200}
        />
        <ol className="stages-steps">
          <li className="stages-step stages-step-first">
            <p className="stages-step-title">
              Step 1 of {total}: {composition.open_label ?? "Recorded"}
            </p>
            <p className="muted">Where every record starts, when its author creates it.</p>
          </li>
          {draft.steps.map((s, i) => (
            <StepCard
              key={s.key}
              steps={draft.steps}
              index={i}
              total={total}
              problems={placed.step.get(i) ?? []}
              stageProblems={placed.stage}
              roleOptions={roleOptions}
              roles={roles}
              onChange={(change) => {
                step(i, change);
              }}
              onSteps={steps}
              onMove={(by) => {
                move(i, by);
              }}
            />
          ))}
        </ol>
        <p className="visually-hidden" role="status">
          {moved}
        </p>
        {draft.steps.length < MAX_STEPS ? (
          <div className="actions">
            <Button
              onClick={() => {
                steps(addStep(draft.steps, roleOptions[0]?.value ?? ""));
                requestAnimationFrame(() => {
                  document
                    .querySelector<HTMLInputElement>(
                      `[data-step-name="${String(draft.steps.length)}"]`,
                    )
                    ?.focus();
                });
              }}
            >
              Add a step
            </Button>
          </div>
        ) : null}

        <section className="stages-preview" aria-labelledby="stages-preview">
          <h3 className="starter-step" id="stages-preview">
            Preview
          </h3>
          <p className="muted" aria-live="polite">
            {checked.isPending
              ? "Checking the steps…"
              : problems.length
                ? `${String(problems.length)} ${problems.length === 1 ? "problem" : "problems"} to fix before saving. The diagram shows the last steps without problems.`
                : fresh
                  ? "As Iki will enforce it."
                  : "Checking the steps…"}
          </p>
          {shown ? (
            <div className="starter-flow">
              <FlowDiagram flow={shown} roles={roles} words="hidden" />
            </div>
          ) : null}
          {checked.data?.changes.length ? (
            <>
              <h4 className="stages-changes-title">What saving changes</h4>
              <ul className="stages-changes">
                {checked.data.changes.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            </>
          ) : null}
        </section>

        <TextField
          label="Reason"
          value={reason}
          onChange={setReason}
          maxLength={2000}
          multiline
          error={form.errors["reason"]}
          help="Such as the SOP and revision that changes this review."
        />
        <div className="actions">
          <Button type="submit" variant="primary" busy={save.isPending} busyText="Saving…">
            Save version {String(composition.next_version)}
          </Button>
          {unsaved ? (
            <Button
              variant="quiet"
              onClick={() => {
                save.reset();
                setDraft(start);
              }}
            >
              Discard changes
            </Button>
          ) : null}
        </div>
      </form>
      <ConfirmDialog
        isOpen={leave.asking}
        title="Discard your changes?"
        confirmLabel="Discard changes"
        cancelLabel="Keep editing"
        busy={false}
        onCancel={leave.stay}
        onConfirm={leave.leave}
      >
        <p>
          Your changes to the review stages aren’t saved. Discarding them keeps the current version.
        </p>
      </ConfirmDialog>
    </section>
  );
}

function StepCard({
  steps,
  index,
  total,
  problems,
  stageProblems,
  roleOptions,
  roles,
  onChange,
  onSteps,
  onMove,
}: {
  steps: readonly CompositionStep[];
  index: number;
  total: number;
  problems: readonly CompositionProblem[];
  stageProblems: Map<string, CompositionProblem[]>;
  roleOptions: { value: string; label: string }[];
  roles: Record<string, string>;
  onChange: (change: Partial<CompositionStep>) => void;
  onSteps: (steps: CompositionStep[]) => void;
  onMove: (by: -1 | 1) => void;
}) {
  const id = useId();
  const step = steps[index];
  if (!step) return null;
  const name = step.label || `Step ${String(index + 2)}`;
  const parallel = step.stages.length > 1;
  const errorId = `${id}-problems`;
  const earlier = steps.slice(0, index);
  const apart = [
    ...(step.creator ? ["creator"] : []),
    ...(step.editors ? ["editors"] : []),
    ...(step.apart_from ?? []).map((k) => `step:${k}`),
  ];
  return (
    <li
      className={problems.length ? "stages-step stages-step-invalid" : "stages-step"}
      aria-labelledby={`${id}-title`}
    >
      <div className="stages-step-head">
        <p className="stages-step-title" id={`${id}-title`}>
          Step {index + 2} of {total}
          {parallel ? `: ${String(step.stages.length)} stages in parallel` : ""}
        </p>
        <div className="stages-step-moves" data-moves={step.key}>
          <Button
            variant="quiet"
            disabled={index === 0}
            label={`Move up: ${name}`}
            onClick={() => {
              onMove(-1);
            }}
          >
            Move up
          </Button>
          <Button
            variant="quiet"
            disabled={index === steps.length - 1}
            label={`Move down: ${name}`}
            onClick={() => {
              onMove(1);
            }}
          >
            Move down
          </Button>
        </div>
      </div>
      {problems.length ? (
        <ul className="field-error stages-problems" id={errorId}>
          {problems.map((p) => (
            <li key={p.code + p.message}>{p.message}</li>
          ))}
        </ul>
      ) : null}
      <StepName
        index={index}
        value={step.label}
        invalid={problems.length > 0}
        describedBy={problems.length ? errorId : undefined}
        onChange={(label) => {
          onChange({ label });
        }}
      />
      {step.stages.map((stage, j) => {
        const own = stageProblems.get(`${String(index)}.${String(j)}`) ?? [];
        const stageName = stage.label || `stage ${String(j + 1)}`;
        return (
          <fieldset className="stages-stage" key={j}>
            <legend>
              {parallel
                ? `Stage ${String(j + 1)} of ${String(step.stages.length)}`
                : "Who signs it"}
            </legend>
            {own.length ? (
              <ul className="field-error stages-problems">
                {own.map((p) => (
                  <li key={p.code + p.message}>{p.message}</li>
                ))}
              </ul>
            ) : null}
            <TextField
              label="Stage name"
              value={stage.label}
              optional
              {...(j === 0 && !parallel
                ? { help: "Such as “QA approval”. The step’s name is used if empty." }
                : {})}
              onChange={(label) => {
                onChange({
                  stages: step.stages.map((s, k) => (k === j ? { ...s, label } : s)),
                });
              }}
              maxLength={200}
            />
            <SelectField
              label="Lab role that signs it"
              value={stage.role}
              options={
                roleOptions.some((o) => o.value === stage.role)
                  ? roleOptions
                  : [{ value: stage.role, label: roles[stage.role] ?? stage.role }, ...roleOptions]
              }
              error={own.find((p) => p.code === "no-holders")?.message}
              onChange={(role) => {
                onChange({ stages: step.stages.map((s, k) => (k === j ? { ...s, role } : s)) });
              }}
            />
            <SelectField
              label="Its signature means"
              value={stage.meaning}
              options={parallel ? MEANINGS.filter((m) => m.value) : MEANINGS}
              onChange={(meaning) => {
                onChange({
                  stages: step.stages.map((s, k) => (k === j ? { ...s, meaning } : s)),
                });
              }}
            />
            {parallel ? (
              <div className="actions">
                <Button
                  variant="quiet"
                  label={`Make it a step of its own: ${stageName}`}
                  onClick={() => {
                    onSteps(splitStage(steps, index, j));
                  }}
                >
                  Make it a step of its own
                </Button>
                <Button
                  variant="quiet"
                  label={`Remove stage: ${stageName}`}
                  onClick={() => {
                    onChange({ stages: step.stages.filter((_, k) => k !== j) });
                  }}
                >
                  Remove stage
                </Button>
              </div>
            ) : null}
          </fieldset>
        );
      })}
      <CheckboxesField
        label="Its signers must be someone other than"
        literal={false}
        value={apart}
        options={[
          { value: "creator", label: "Whoever created the record" },
          { value: "editors", label: "Whoever edited it" },
          ...earlier.map((e, k) => ({
            value: `step:${e.key}`,
            label: `Whoever signed ${e.label || `step ${String(k + 2)}`}`,
          })),
        ]}
        onChange={(value) => {
          onChange({
            creator: value.includes("creator"),
            editors: value.includes("editors"),
            apart_from: value.filter((v) => v.startsWith("step:")).map((v) => v.slice(5)),
          });
        }}
      />
      <CheckboxField
        label="Its signers can return the record for correction"
        checked={step.can_return}
        onChange={(can_return) => {
          onChange({ can_return });
        }}
      />
      <div className="actions">
        {step.stages.length < MAX_STAGES ? (
          <Button
            variant="quiet"
            label={`Add a parallel stage to ${name}`}
            onClick={() => {
              const first = step.stages[0];
              onChange({
                stages: [
                  ...step.stages.map((s) => (s.meaning ? s : { ...s, meaning: "review" as const })),
                  {
                    label: "",
                    role: first?.role ?? roleOptions[0]?.value ?? "",
                    meaning: (first?.meaning ?? "") || "review",
                  },
                ],
              });
            }}
          >
            Add a parallel stage
          </Button>
        ) : null}
        {index < steps.length - 1 &&
        step.stages.length + (steps[index + 1]?.stages.length ?? 0) <= MAX_STAGES ? (
          <Button
            variant="quiet"
            label={`Sign in parallel with the next step: ${name}`}
            onClick={() => {
              onSteps(joinWithNext(steps, index));
            }}
          >
            Sign in parallel with the next step
          </Button>
        ) : null}
        {steps.length > 1 ? (
          <Button
            variant="quiet"
            label={`Remove step: ${name}`}
            onClick={() => {
              onSteps(removeStep(steps, index));
            }}
          >
            Remove step
          </Button>
        ) : null}
      </div>
    </li>
  );
}

/** A step's name: its own input, so a step just added can take focus. */
function StepName({
  index,
  value,
  invalid,
  describedBy,
  onChange,
}: {
  index: number;
  value: string;
  invalid: boolean;
  describedBy: string | undefined;
  onChange: (value: string) => void;
}) {
  const id = useId();
  return (
    <div className={invalid ? "field field-invalid" : "field"}>
      <label htmlFor={id}>Step name</label>
      <input
        id={id}
        type="text"
        autoComplete="off"
        required
        maxLength={200}
        value={value}
        data-step-name={String(index)}
        aria-invalid={invalid ? "true" : undefined}
        aria-describedby={describedBy}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
      <p className="field-help">Such as “Independently reviewed”: the state it sets.</p>
    </div>
  );
}

/** Every version saved here, newest first: who, when, why and what changed. */
function Versions({ composition }: { composition: Composition }) {
  if (!composition.versions.length) return null;
  return (
    <section className="card card-wide" aria-labelledby="stages-versions">
      <h2 className="section-title" id="stages-versions">
        Versions
      </h2>
      <ol className="stages-versions" reversed>
        {composition.versions.map((v) => (
          <li key={v.version}>
            <p>
              <strong>Version {v.version}</strong>, saved by {v.composed_by.name}{" "}
              <RelativeTime value={v.composed_at} />, from {v.based_on_label} version{" "}
              {v.based_on.split("@").pop()}: “{v.reason}”
            </p>
            {/* Composed at the deployment a bundle import brought it from (ADR 0378): who and
                when are as it was saved there. */}
            {v.imported_from ? <ImportedFrom from={v.imported_from} /> : null}
            <ul className="stages-changes">
              {v.changes.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** Where an imported version was composed, and the import that brought it, for someone
 * who may open it. */
function ImportedFrom({ from }: { from: NonNullable<CompositionVersion["imported_from"]> }) {
  const source = from.deployment || "another deployment";
  return (
    <p className="muted">
      Imported from {source}
      {from.bundle_import && from.project_slug ? (
        <>
          {" "}
          (
          <Link
            to="/projects/$slug/imports/$importId/"
            params={{ slug: from.project_slug, importId: from.bundle_import }}
          >
            the import
          </Link>
          )
        </>
      ) : null}
      . Who saved it and when are as recorded there.
    </p>
  );
}
