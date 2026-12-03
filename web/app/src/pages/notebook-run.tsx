/**
 * An entry run from a protocol (ADR 0335, 62u): the published steps, copied into it as they
 * were approved, each required one's outcome recorded with who and when. Done is one press;
 * done with a deviation says what was done instead and why; skipped says why. A recorded
 * outcome can be changed, and the entry's history keeps the one it replaced. "Mark the rest
 * done" records every required step left, under one name, in one revision.
 *
 * A reviewer reads what differs from the protocol in one place: the deviations, the skips,
 * and what was written between the published steps.
 *
 * An entry not run from the library says what method it followed instead: an outside
 * controlled protocol, by its ID and revision, or why there's no established method yet,
 * whose method is then the one written in the entry.
 */

import { ifMatch, isStale, unwrap } from "@ikisci/sdk";
import { useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { Button as AriaButton, Menu, MenuItem, MenuTrigger, Popover } from "react-aria-components";

import { fieldErrors, iki, problemOf, useApiMutation } from "../api";
import { formatDate, type Entity } from "../entities";
import { blockLabel, protocolRunQuery, type ProtocolRun, type StepOutcome } from "../notebook";
import type { DraftController, DraftSnapshot } from "../notebook-draft";
import { PROTOCOL_STEP_STATUS } from "../status-words";
import { Button, ConfirmDialog, RadioField, TextField, useMessages } from "../ui";
import type { Outcome } from "./notebook-document";

type Status = "done" | "done_with_deviation" | "skipped";

/** Who wrote what, by their ID: "you" for the reader. */
export type Names = ReadonlyMap<string, string>;

function when(value: string | null): string {
  return value
    ? new Date(value).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })
    : "";
}

/** The steps of the pinned method, by their published IDs: their instructions. */
function instructions(run: ProtocolRun): Map<string, string> {
  return new Map(
    (run.protocol?.body ?? []).flatMap((b) =>
      b.kind === "step" && b.block_id ? [[b.block_id, b.instruction] as const] : [],
    ),
  );
}

/** The outcomes as the document shows them, by the step's block ID in the entry. */
export function outcomesOf(run: ProtocolRun, names: Names): Map<string, Outcome> {
  const shown = new Map<string, Outcome>();
  for (const row of run.steps) {
    if (!row.entry_block_id) continue;
    shown.set(row.entry_block_id, {
      status: row.status,
      who: row.by ? (names.get(row.by) ?? null) : null,
      at: row.at,
      reason: row.reason,
      performed: row.performed ?? null,
    });
  }
  return shown;
}

/** Records outcomes on the entry the person is writing: over its draft's revision, then
 * reading the draft again, as each outcome makes a revision of the entry. */
function useRecord(entryId: string, draft: DraftSnapshot, controller: DraftController) {
  const client = useQueryClient();
  // A step shows its outcome as soon as Iki answers, while the entry is still read again:
  // the next outcome, from any step, waits its turn for that.
  const send = (make: (revision: number) => Promise<ProtocolRun>) =>
    controller.inTurn(() => attempt(make));
  const attempt = async (make: (revision: number) => Promise<ProtocolRun>) => {
    for (let tries = 0; ; tries++) {
      try {
        const run = await make(controller.getSnapshot().revision);
        client.setQueryData(protocolRunQuery(entryId).queryKey, run);
        await controller.refresh();
        return run;
      } catch (error) {
        // Someone saved or recorded meanwhile: once more, over what they made.
        if (!isStale(error) || tries >= 1) throw error;
        await controller.refresh();
      }
    }
  };
  return {
    /** The reason this round of corrections needs, if the entry's lock was lifted. */
    reason: draft.correction ? draft.reason : "",
    needsReason: draft.correction !== null && !draft.reason.trim(),
    step: (step: StepOutcome, status: Status, reason: string, performed: string) =>
      send(async (revision) =>
        unwrap(
          await iki.PUT("/api/v1/notebook-entries/{ref}/protocol-run/steps/{block_id}", {
            params: {
              path: { ref: entryId, block_id: step.block_id },
              header: ifMatch(revision),
            },
            body: { status, reason, performed },
          }),
        ),
      ),
    finish: (reason: string) =>
      send(async (revision) =>
        unwrap(
          await iki.POST("/api/v1/notebook-entries/{ref}/protocol-run/finish-steps", {
            params: { path: { ref: entryId }, header: ifMatch(revision) },
            body: { reason },
          }),
        ),
      ),
  };
}

type Recorder = ReturnType<typeof useRecord>;

/** Saying how a step went, other than done as written: what was done instead and why, or
 * why it was skipped. In a round of corrections, done as written asks for the round's
 * reason, if none is given yet. */
function OutcomeDialog({
  status,
  instruction,
  step,
  recorder,
  controller,
  onClose,
}: {
  status: Status;
  instruction: string;
  step: StepOutcome;
  recorder: Recorder;
  controller: DraftController;
  onClose: () => void;
}) {
  const { say } = useMessages();
  const [performed, setPerformed] = useState(status === step.status ? (step.performed ?? "") : "");
  const [reason, setReason] = useState(
    status === step.status ? (step.reason ?? "") : status === "done" ? recorder.reason : "",
  );
  const record = useApiMutation(async () => {
    if (status === "done" && recorder.needsReason) controller.giveReason(reason);
    return recorder.step(
      step,
      status,
      reason.trim(),
      status === "done_with_deviation" ? performed.trim() : "",
    );
  });
  const problem = record.error ? problemOf(record.error) : undefined;
  const errors = fieldErrors(problem);
  const title =
    status === "skipped"
      ? "Skip this step"
      : status === "done_with_deviation"
        ? "Done with a deviation"
        : "Mark this step done";
  const ready =
    (status !== "done_with_deviation" || performed.trim()) &&
    (status === "done" ? reason.trim() || !recorder.needsReason : reason.trim());
  return (
    <ConfirmDialog
      isOpen
      title={title}
      confirmLabel={status === "skipped" ? "Skip step" : "Record outcome"}
      confirmVariant="primary"
      confirmDisabled={!ready}
      busy={record.isPending}
      problem={problem && !Object.keys(errors).length ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        record.mutate(undefined, {
          onSuccess: () => {
            onClose();
            say(`Recorded: ${PROTOCOL_STEP_STATUS[status].toLowerCase()}.`);
          },
        });
      }}
    >
      <blockquote className="nb-step-quote">{instruction}</blockquote>
      {status === "done_with_deviation" ? (
        <TextField
          label="What you did instead"
          value={performed}
          onChange={setPerformed}
          maxLength={2000}
          multiline
          error={errors["performed"]}
          help="Such as “Counted with the hemocytometer”."
        />
      ) : null}
      {status === "done" ? (
        <TextField
          label="Your reason for these changes"
          value={reason}
          onChange={setReason}
          maxLength={2000}
          multiline
          error={errors["reason"]}
          help="The entry was returned for correction, so each change needs a reason. It goes with your other changes in this round."
        />
      ) : (
        <TextField
          label={status === "skipped" ? "Why you skipped it" : "Why you deviated"}
          value={reason}
          onChange={setReason}
          maxLength={2000}
          multiline
          error={errors["reason"]}
        />
      )}
    </ConfirmDialog>
  );
}

/** A required step's controls in an entry being written: its outcome, or a change to it. */
export function StepActions({
  entryId,
  step,
  instruction,
  draft,
  controller,
}: {
  entryId: string;
  step: StepOutcome;
  instruction: string;
  draft: DraftSnapshot;
  controller: DraftController;
}) {
  const { say } = useMessages();
  const recorder = useRecord(entryId, draft, controller);
  const [asking, setAsking] = useState<Status | null>(null);
  const done = useApiMutation(() => recorder.step(step, "done", recorder.reason, ""));
  const pressDone = () => {
    if (recorder.needsReason) {
      setAsking("done");
      return;
    }
    done.mutate(undefined, {
      onSuccess: () => {
        say("Recorded: done.");
      },
    });
  };
  const short = instruction.length > 60 ? `${instruction.slice(0, 59)}…` : instruction;
  return (
    <div className="nb-step-actions">
      {step.status === "pending" ? (
        <>
          <Button
            variant="primary"
            label={`Done: ${short}`}
            busy={done.isPending}
            busyText="Recording…"
            onClick={pressDone}
          >
            Done
          </Button>
          <Button
            label={`Done with a deviation: ${short}`}
            onClick={() => {
              setAsking("done_with_deviation");
            }}
          >
            Done with a deviation…
          </Button>
          <Button
            variant="quiet"
            label={`Skip: ${short}`}
            onClick={() => {
              setAsking("skipped");
            }}
          >
            Skip…
          </Button>
        </>
      ) : (
        <MenuTrigger>
          <AriaButton className="button button-quiet" aria-label={`Change the outcome: ${short}`}>
            Change the outcome
            <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
              <path d="m6 9 6 6 6-6" />
            </svg>
          </AriaButton>
          <Popover className="menu-popover" placement="bottom start">
            <Menu
              className="menu"
              aria-label={`Change the outcome: ${short}`}
              disabledKeys={step.status === "done" ? ["done"] : []}
              onAction={(key) => {
                if (key === "done") pressDone();
                else setAsking(key as Status);
              }}
            >
              <MenuItem id="done" className="menu-item">
                Done as written
              </MenuItem>
              <MenuItem id="done_with_deviation" className="menu-item">
                Done with a deviation…
              </MenuItem>
              <MenuItem id="skipped" className="menu-item">
                Skipped…
              </MenuItem>
            </Menu>
          </Popover>
        </MenuTrigger>
      )}
      {done.error ? (
        <p className="nb-block-note" role="alert">
          {problemOf(done.error).detail}
        </p>
      ) : null}
      {asking ? (
        <OutcomeDialog
          status={asking}
          instruction={instruction}
          step={step}
          recorder={recorder}
          controller={controller}
          onClose={() => {
            setAsking(null);
          }}
        />
      ) : null}
    </div>
  );
}

// --- The run as a whole ------------------------------------------------------------------------

function Who({ step, names }: { step: StepOutcome; names: Names }) {
  const who = step.by ? (names.get(step.by) ?? "someone") : "someone";
  return (
    <span className="muted">
      {" "}
      {who === "you" ? "You" : who}
      {step.at ? `, ${when(step.at)}` : ""}
    </span>
  );
}

/** Where a block written between the published steps is, in words. */
function placeText(
  addition: ProtocolRun["differences"]["additions"][number],
  steps: ReadonlyMap<string, string>,
): string {
  const after = addition.after_step ? steps.get(addition.after_step) : undefined;
  const before = addition.before_step ? steps.get(addition.before_step) : undefined;
  const clip = (text: string) => (text.length > 48 ? `${text.slice(0, 47)}…` : text);
  if (after && before) return `between “${clip(after)}” and “${clip(before)}”`;
  if (after) return `after “${clip(after)}”`;
  if (before) return `before “${clip(before)}”`;
  return "in the entry";
}

/** What differs from the published protocol, in one place. */
function Differences({ run, names }: { run: ProtocolRun; names: Names }) {
  const id = useId();
  const steps = instructions(run);
  const { deviations, skipped, additions } = run.differences;
  // Only what was written in, not the sections and blank text the method's layout makes.
  const added = additions.filter((a) => !(a.block.kind === "prose" && !a.block.prose.length));
  const none = !deviations.length && !skipped.length && !added.length;
  return (
    <section className="nb-differences" aria-labelledby={`${id}-title`}>
      <h3 className="section-title" id={`${id}-title`}>
        Differences from the protocol
      </h3>
      {none ? (
        <p className="muted">
          None. Every step recorded was done as written, and nothing was added between its steps.
        </p>
      ) : (
        <ul className="nb-difference-list">
          {deviations.map((step) => (
            <li key={`dev-${step.block_id}`} className="nb-difference nb-difference-deviation">
              <span className="nb-difference-kind">Deviation</span>
              <span>
                <strong>{steps.get(step.block_id) ?? "A step"}</strong>
                <Who step={step} names={names} />
                <span className="nb-difference-text">Instead: {step.performed}</span>
                <span className="nb-difference-text">Why: {step.reason}</span>
              </span>
            </li>
          ))}
          {skipped.map((step) => (
            <li key={`skip-${step.block_id}`} className="nb-difference nb-difference-skipped">
              <span className="nb-difference-kind">Skipped</span>
              <span>
                <strong>{steps.get(step.block_id) ?? "A step"}</strong>
                <Who step={step} names={names} />
                <span className="nb-difference-text">Why: {step.reason}</span>
              </span>
            </li>
          ))}
          {added.map((addition, i) => (
            <li
              key={`add-${addition.block.block_id ?? String(i)}`}
              className="nb-difference nb-difference-added"
            >
              <span className="nb-difference-kind">Added</span>
              <span>
                <strong>{blockLabel(addition.block)}</strong>
                <span className="nb-difference-text">Written {placeText(addition, steps)}.</span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * The protocol an entry runs: which version, how many of its required steps have an
 * outcome, marking the rest done, and what differs from it.
 */
export function ProtocolRunPanel({
  entity,
  run,
  names,
  writing,
}: {
  entity: Entity;
  run: ProtocolRun;
  names: Names;
  /** While the person writes the entry: its draft, to record over. */
  writing?: { draft: DraftSnapshot; controller: DraftController } | undefined;
}) {
  const id = useId();
  const protocol = run.protocol;
  const required = run.steps.filter((s) => s.required);
  const left = required.filter((s) => s.status === "pending");
  const [finishing, setFinishing] = useState(false);
  if (!protocol) return null;
  return (
    <section className="card nb-run" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <h2 className="section-title" id={`${id}-title`}>
          Protocol run
        </h2>
        <p className="muted">
          Version {protocol.version} (<code className="id-chip">{protocol.hrid}</code>), in effect
          from {formatDate(protocol.effective_from)}. Its steps are in the entry as they were
          approved.
        </p>
      </div>
      {protocol.newer_version_note ? (
        <p className="alert alert-info" role="note">
          {protocol.newer_version_note} This entry keeps the version it started from.
        </p>
      ) : null}
      <div className="nb-run-progress">
        <p>
          <strong>
            {required.length - left.length} of {required.length}
          </strong>{" "}
          required {required.length === 1 ? "step has" : "steps have"} an outcome.
          {left.length ? " Each needs one before the entry can be signed." : ""}
        </p>
        {writing && left.length ? (
          <Button
            onClick={() => {
              setFinishing(true);
            }}
          >
            Mark the rest done
          </Button>
        ) : null}
      </div>
      <Differences run={run} names={names} />
      {finishing && writing ? (
        <FinishDialog
          entity={entity}
          count={left.length}
          writing={writing}
          onClose={() => {
            setFinishing(false);
          }}
        />
      ) : null}
    </section>
  );
}

function FinishDialog({
  entity,
  count,
  writing,
  onClose,
}: {
  entity: Entity;
  count: number;
  writing: { draft: DraftSnapshot; controller: DraftController };
  onClose: () => void;
}) {
  const { say } = useMessages();
  const recorder = useRecord(entity.id, writing.draft, writing.controller);
  const [reason, setReason] = useState(recorder.reason);
  const finish = useApiMutation(async () => {
    if (writing.draft.correction) writing.controller.giveReason(reason);
    return recorder.finish(writing.draft.correction ? reason.trim() : "");
  });
  const steps = count === 1 ? "step" : `${String(count)} steps`;
  return (
    <ConfirmDialog
      isOpen
      title={`Mark the remaining ${steps} done?`}
      confirmLabel="Mark done"
      confirmVariant="primary"
      confirmDisabled={Boolean(writing.draft.correction) && !reason.trim()}
      busy={finish.isPending}
      problem={finish.error ? problemOf(finish.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        finish.mutate(undefined, {
          onSuccess: () => {
            onClose();
            say(`Marked the remaining ${steps} done.`);
          },
        });
      }}
    >
      <p>
        Each is recorded as done as written, by you, now. Record a deviation or a skip on its step
        instead.
      </p>
      {writing.draft.correction ? (
        <TextField
          label="Your reason for these changes"
          value={reason}
          onChange={setReason}
          maxLength={2000}
          multiline
          help="The entry was returned for correction, so each change needs a reason."
        />
      ) : null}
    </ConfirmDialog>
  );
}

// --- Its method, when it isn't run from the library ----------------------------------------------

type MethodChoice = "outside" | "none";

/**
 * Which method an entry followed when it wasn't started from a protocol in the library: an
 * outside controlled protocol, by its ID and revision, or none established yet, with why;
 * then the method is the one written in the entry, and its signers sign that reason.
 */
export function MethodCard({
  entity,
  writing,
}: {
  entity: Entity;
  writing?: { draft: DraftSnapshot; controller: DraftController } | undefined;
}) {
  const id = useId();
  const values = entity.values as Record<string, unknown>;
  const outsideId = typeof values["protocol_id"] === "string" ? values["protocol_id"] : "";
  const outsideRevision =
    typeof values["protocol_revision"] === "string" ? values["protocol_revision"] : "";
  const noMethod =
    typeof values["no_established_method_reason"] === "string"
      ? values["no_established_method_reason"]
      : "";
  const [editing, setEditing] = useState(false);
  return (
    <section className="card nb-method" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <h2 className="section-title" id={`${id}-title`}>
          Method
        </h2>
        {writing ? (
          <Button
            variant="quiet"
            label="Change the method"
            onClick={() => {
              setEditing(true);
            }}
          >
            Change
          </Button>
        ) : null}
      </div>
      {noMethod ? (
        <p>
          <strong>No established method.</strong> The method is the one written in this entry. Why:{" "}
          {noMethod}
        </p>
      ) : outsideId ? (
        <p>
          Followed <strong>{outsideId}</strong>
          {outsideRevision ? `, revision ${outsideRevision}` : ""}: a controlled protocol kept
          outside Iki.
        </p>
      ) : (
        <p className="muted">
          Not recorded. Start an entry from a protocol in the library, cite the outside protocol you
          followed, or say why there’s no established method.
        </p>
      )}
      {editing && writing ? (
        <MethodDialog
          entity={entity}
          writing={writing}
          initial={{
            choice: noMethod ? "none" : "outside",
            outsideId,
            outsideRevision,
            noMethod,
          }}
          onClose={() => {
            setEditing(false);
          }}
        />
      ) : null}
    </section>
  );
}

function MethodDialog({
  entity,
  writing,
  initial,
  onClose,
}: {
  entity: Entity;
  writing: { draft: DraftSnapshot; controller: DraftController };
  initial: { choice: MethodChoice; outsideId: string; outsideRevision: string; noMethod: string };
  onClose: () => void;
}) {
  const { say } = useMessages();
  const [choice, setChoice] = useState<MethodChoice>(initial.choice);
  const [outsideId, setOutsideId] = useState(initial.outsideId);
  const [outsideRevision, setOutsideRevision] = useState(initial.outsideRevision);
  const [noMethod, setNoMethod] = useState(initial.noMethod);
  const correcting = writing.draft.correction !== null;
  const [reason, setReason] = useState(writing.draft.reason);
  const save = useApiMutation(async () => {
    if (correcting) writing.controller.giveReason(reason);
    const values =
      choice === "none"
        ? {
            no_established_method_reason: noMethod.trim(),
            protocol_id: null,
            protocol_revision: null,
          }
        : {
            protocol_id: outsideId.trim(),
            protocol_revision: outsideRevision.trim() || null,
            no_established_method_reason: null,
          };
    for (let tries = 0; ; tries++) {
      try {
        const saved = unwrap(
          await iki.PATCH("/api/v1/entities/{ref}", {
            params: {
              path: { ref: entity.id },
              header: ifMatch(writing.controller.getSnapshot().revision),
            },
            body: { values, reason: correcting ? reason.trim() : "" },
          }),
        );
        await writing.controller.refresh();
        return saved;
      } catch (error) {
        if (!isStale(error) || tries >= 1) throw error;
        await writing.controller.refresh();
      }
    }
  });
  const problem = save.error ? problemOf(save.error) : undefined;
  const errors = fieldErrors(problem);
  const ready =
    (choice === "none" ? noMethod.trim() : outsideId.trim()) && (!correcting || reason.trim());
  return (
    <ConfirmDialog
      isOpen
      title="The method this entry followed"
      confirmLabel="Save method"
      confirmVariant="primary"
      confirmDisabled={!ready}
      busy={save.isPending}
      problem={problem && !Object.keys(errors).length ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        save.mutate(undefined, {
          onSuccess: () => {
            onClose();
            say("Saved the method.");
          },
        });
      }}
    >
      <RadioField
        label="Method"
        value={choice}
        onChange={setChoice}
        options={[
          { value: "outside", label: "An outside controlled protocol" },
          {
            value: "none",
            label: "No established method",
            description: "the method is written in this entry, and its signers sign why",
          },
        ]}
      />
      {choice === "outside" ? (
        <>
          <TextField
            label="Protocol ID or link"
            value={outsideId}
            onChange={setOutsideId}
            maxLength={2048}
            error={errors["values/protocol_id"]}
            help="Such as SOP-0042, or its address in your document system."
          />
          <TextField
            label="Revision"
            value={outsideRevision}
            onChange={setOutsideRevision}
            maxLength={256}
            optional
            error={errors["values/protocol_revision"]}
          />
        </>
      ) : (
        <TextField
          label="Why there’s no established method"
          value={noMethod}
          onChange={setNoMethod}
          maxLength={2000}
          multiline
          error={errors["values/no_established_method_reason"]}
          help="Such as “First run of a new assay; the SOP is being written from this work”."
        />
      )}
      {correcting ? (
        <TextField
          label="Your reason for these changes"
          value={reason}
          onChange={setReason}
          maxLength={2000}
          multiline
          error={errors["reason"]}
        />
      ) : null}
    </ConfirmDialog>
  );
}
