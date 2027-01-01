/**
 * Who reviews a record (ADR 0340): each signed stage of its pinned review procedure, whom
 * it's assigned to and when it's due, whom it can go to, and every change to that: who
 * named whom, when and why. Its author names each reviewer, here or as they submit it; a
 * project Admin can move one to someone else, with a reason. An assignee who can't review
 * it any more is flagged until someone else is named. Earlier decisions stay as they are.
 */

import { isStale } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useState } from "react";

import { fieldErrors, problemOf, useApiMutation } from "../api";
import { ENTITIES, formatDateTime, type Entity } from "../entities";
import type { Picked } from "../entity-values";
import { notSavedYet } from "../notebook";
import { useHeldBlocks } from "../notebook-live";
import {
  assignReviewer,
  dayOf,
  eligibleQuery,
  eventWords,
  isChange,
  nobodyEligible,
  planStage,
  reviewerPicked,
  stageSummary,
  startingDraft,
  whoCanReview,
  type AssignmentIn,
  type EligibleReviewer,
  type ReviewAssignments,
  type ReviewStage,
  type StageDraft,
  type StageErrors,
} from "../review-assignments";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import { SearchPicker, type Matches } from "../search-picker";
import {
  Badge,
  Button,
  buttonClass,
  ConfirmDialog,
  FieldError,
  TextField,
  useMessages,
  useNow,
} from "../ui";

export function EntityReviewers({
  entity,
  reviews,
}: {
  entity: Entity;
  reviews: ReviewAssignments;
}) {
  const id = useId();
  const [editing, setEditing] = useState<string | null>(null);
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const stage = reviews.stages.find((s) => s.id === editing);
  const flagged = reviews.stages.filter((s) => s.assignment?.status === "needs_reassignment");
  // A reviewer reads a revision, which has only what's saved: naming one waits on this page
  // while the entry's editor has a block it can't save yet.
  const held = useHeldBlocks(entity.id);
  return (
    <section className="card" id="reviewers" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        Reviewers
      </h2>
      {flagged.length ? (
        <div className="alert alert-warning" role="note">
          {flagged.map((s) => (
            <p key={s.id}>
              {s.label}: {stageSummary(s).flag}{" "}
              {s.can_assign
                ? "Name someone else below."
                : "Its author or a project Admin can name someone else."}
            </p>
          ))}
        </div>
      ) : null}
      {held.length ? (
        <div className="alert alert-warning" role="note" id={`${id}-held`}>
          <p>
            {notSavedYet(held)} Put {held.length === 1 ? "it" : "them"} right before you name a
            reviewer.
          </p>
        </div>
      ) : null}
      <ul className="rows" aria-label="Review stages">
        {reviews.stages.map((s) => {
          const summary = stageSummary(s);
          const meta = `${id}-${s.id}-meta`;
          const shown = open.has(s.id);
          const a = s.assignment;
          return (
            <li key={s.id} className="row">
              <div className="row-main">
                <span className="row-title">
                  {s.label}: {summary.who}
                  {summary.flag ? (
                    <>
                      {" "}
                      <Badge>Needs someone else</Badge>
                    </>
                  ) : null}
                  {summary.due?.overdue ? (
                    <>
                      {" "}
                      <Badge>Overdue</Badge>
                    </>
                  ) : null}
                </span>
                <span className="row-meta" id={meta}>
                  {summary.due ? `Due ${summary.due.text}. ` : ""}
                  {summary.where}
                  {a ? ` Named by ${a.assigned_by.name}.` : ""}
                </span>
                <span className="row-meta">{whoCanReview(s)}</span>
              </div>
              <div className="row-actions">
                {s.history.length ? (
                  <button
                    type="button"
                    className={buttonClass("quiet")}
                    aria-label={`History: ${s.label}`}
                    aria-expanded={shown}
                    aria-controls={`${id}-${s.id}-history`}
                    onClick={() => {
                      setOpen((was) => {
                        const now = new Set(was);
                        if (!now.delete(s.id)) now.add(s.id);
                        return now;
                      });
                    }}
                  >
                    History
                  </button>
                ) : null}
                {s.can_assign ? (
                  <Button
                    describedBy={held.length ? `${meta} ${id}-held` : meta}
                    disabled={held.length > 0}
                    label={`${actionLabel(s)}: ${s.label}`}
                    onClick={() => {
                      setEditing(s.id);
                    }}
                  >
                    {actionLabel(s)}
                  </Button>
                ) : null}
              </div>
              <div className="row-flow" id={`${id}-${s.id}-history`} hidden={!shown}>
                {shown ? <History stage={s} /> : null}
              </div>
            </li>
          );
        })}
      </ul>
      {stage ? (
        <ReviewerDialog
          entity={entity}
          reviews={reviews}
          stage={stage}
          onClose={() => {
            setEditing(null);
          }}
        />
      ) : null}
    </section>
  );
}

function actionLabel(stage: ReviewStage): string {
  const a = stage.assignment;
  if (!a) return "Name reviewer";
  return a.status === "needs_reassignment" ? "Name someone else" : "Change";
}

/** Every change to who reviews a stage, oldest first: who, when and why. */
function History({ stage }: { stage: ReviewStage }) {
  return (
    <ol className="review-history" aria-label={`History of ${stage.label}`}>
      {stage.history.map((event) => (
        <li key={event.id}>
          <span>{eventWords(event, stage.label)}</span>{" "}
          <span className="row-meta">
            <time dateTime={event.at}>{formatDateTime(event.at)}</time>
            {event.agent ? ` · through ${event.agent.name}` : ""}
          </span>
        </li>
      ))}
    </ol>
  );
}

/** Names someone for a stage, or someone else, or another due date, with a reason. */
function ReviewerDialog({
  entity,
  reviews,
  stage,
  onClose,
}: {
  entity: Entity;
  reviews: ReviewAssignments;
  stage: ReviewStage;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState<StageDraft>(() => startingDraft(stage));
  const [errors, setErrors] = useState<StageErrors>({});
  const { say } = useMessages();
  const client = useQueryClient();
  const save = useApiMutation((send: { header: IfMatch; body: AssignmentIn }) =>
    assignReviewer(entity.id, stage.id, send.header, send.body),
  );
  // From the record's revision and the assignment's version as it opened: a change to
  // either meanwhile is shown before anything is saved.
  const rev = useRevisioned(reviews, {
    error: save.error,
    refresh: ENTITIES,
    version: (r) =>
      `${String(r.revision)}:${String(r.stages.find((s) => s.id === stage.id)?.assignment?.version ?? 0)}`,
  });
  const read = rev.read.stages.find((s) => s.id === stage.id) ?? stage;
  const problem = save.error && !isStale(save.error) ? problemOf(save.error) : undefined;
  const server = fieldErrors(problem);
  const ineligible = problem?.code === "reviewer_ineligible" ? problem.detail : undefined;
  const shown: StageErrors = {
    ...errors,
    ...(ineligible ? { assignee: ineligible } : {}),
    ...(server["reason"] ? { reason: server["reason"] } : {}),
  };
  const changing = Boolean(read.assignment);
  return (
    <ConfirmDialog
      isOpen
      title={`${actionLabel(read)}: ${read.label} of ${entity.hrid}`}
      confirmLabel={changing ? "Save" : "Name reviewer"}
      confirmVariant="primary"
      busy={save.isPending || rev.rereading}
      problem={
        rev.changed
          ? changedProblem(
              "Someone changed who reviews it while this was open. Check it, then try again.",
            )
          : problem && !ineligible && !server["reason"]
            ? problem
            : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        const plan = planStage(read, draft);
        setErrors(plan.errors);
        if (!plan.send) {
          if (!Object.keys(plan.errors).length) onClose();
          return;
        }
        const body = plan.send;
        rev.submit((header) => {
          save.mutate(
            { header, body },
            {
              onSuccess: (saved) => {
                onClose();
                say(`${saved.assignee.name} reviews ${read.label} of ${entity.hrid}.`);
              },
              onError: (error) => {
                if (problemOf(error).code === "reviewer_ineligible") {
                  void client.invalidateQueries({
                    queryKey: ["review-assignments", entity.id, stage.id],
                  });
                }
                if (problemOf(error).code === "review_assignment_changed") {
                  void client.invalidateQueries({ queryKey: ENTITIES });
                }
              },
            },
          );
        });
      }}
    >
      {stageSummary(read).flag ? <p role="alert">{stageSummary(read).flag}</p> : null}
      <StageEditor
        entity={entity}
        stage={read}
        draft={draft}
        errors={shown}
        onChange={(next) => {
          setDraft(next);
          setErrors({});
          save.reset();
        }}
      />
      {changing ? (
        <p className="muted">
          Earlier decisions and signatures stay as they are. The change, with your name and reason,
          is kept in its history.
        </p>
      ) : null}
    </ConfirmDialog>
  );
}

/**
 * Who reviews one stage and when it's due: a picker of those its rules allow, a day, and a
 * reason once it changes who or when. Where nobody can review it, it says why and who can
 * put that right.
 */
export function StageEditor({
  entity,
  stage,
  draft,
  errors,
  onChange,
  legend,
}: {
  entity: Entity;
  stage: ReviewStage;
  draft: StageDraft;
  errors: StageErrors;
  onChange: (draft: StageDraft) => void;
  /** In a list of stages: each one's name, over its fields. */
  legend?: string;
}) {
  const id = useId();
  const now = useNow();
  const anyone = useQuery(eligibleQuery(entity.id, stage.id, ""));
  const flag = stageSummary(stage).flag;
  const nobody = anyone.data?.items.length === 0 && !draft.assignee;
  const changed = isChange(stage, draft);
  const fields = (
    <>
      {nobody ? (
        <div className="alert alert-info" role="note">
          <p>
            {nobodyEligible(stage)}{" "}
            {entity.owner_project ? (
              <Link to="/projects/$slug/members/" params={{ slug: entity.owner_project.slug }}>
                Open Members
              </Link>
            ) : null}
          </p>
        </div>
      ) : (
        <SearchPicker
          label={legend ? `Reviewer for ${legend}` : "Reviewer"}
          help={`Type a name or email address. ${whoCanReview(stage)}`}
          error={errors.assignee}
          value={draft.assignee}
          onChange={(assignee) => {
            onChange({ ...draft, assignee });
          }}
          find={{
            query: (typed) => ({
              ...eligibleQuery(entity.id, stage.id, typed),
              select: eligiblePicked,
            }),
          }}
          textOf={personText}
          render={personOption}
          emptyText={(typed) =>
            typed ? `Nobody who can review it matches “${typed}”.` : "Nobody can review it yet."
          }
        />
      )}
      <div className={errors.due ? "field field-invalid" : "field"}>
        <label htmlFor={`${id}-due`}>{legend ? `Due date for ${legend}` : "Due date"}</label>
        <FieldError id={`${id}-due-error`} error={errors.due} />
        <input
          type="date"
          id={`${id}-due`}
          value={draft.due}
          min={dayOf(now)}
          aria-invalid={errors.due ? "true" : undefined}
          aria-describedby={[errors.due ? `${id}-due-error` : "", `${id}-due-help`]
            .filter(Boolean)
            .join(" ")}
          onChange={(event) => {
            onChange({ ...draft, due: event.target.value });
          }}
        />
        <p className="field-help" id={`${id}-due-help`}>
          {draft.assignee
            ? "Needed for the reviewer. Due by the end of that day, your time."
            : "Set with a reviewer. Due by the end of that day, your time."}
        </p>
      </div>
      {changed ? (
        <TextField
          label={legend ? `Reason for changing ${legend}` : "Reason"}
          value={draft.reason}
          onChange={(reason) => {
            onChange({ ...draft, reason });
          }}
          maxLength={2000}
          multiline
          error={errors.reason}
          help="Why it’s changing. It’s kept in its history, with your name."
        />
      ) : null}
    </>
  );
  if (!legend) return fields;
  return (
    <fieldset className="review-stage">
      <legend>{legend}</legend>
      {flag ? <p className="muted">{flag}</p> : null}
      {fields}
    </fieldset>
  );
}

/** Those who can review it, as the picker offers them: the first matches, and whether
 * there are more to narrow. */
function eligiblePicked(found: {
  items: readonly EligibleReviewer[];
  next_cursor: string | null;
}): Matches<Picked> {
  return { items: found.items.map(reviewerPicked), more: Boolean(found.next_cursor) };
}

function personText(picked: Picked): string {
  return picked.title;
}

function personOption(item: Picked) {
  return (
    <>
      <span>{item.title}</span>
      {item.hrid !== item.title ? <span className="muted"> {item.hrid}</span> : null}
    </>
  );
}
