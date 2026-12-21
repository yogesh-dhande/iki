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
 *
 * Each of these changes asks for the person's reason when the entry needs one (ADR 0120,
 * 0392): after its lock was lifted, or when it lapses a pending signature. The reason given
 * once then goes with the entry's other changes on its page. Under a regulated flow a first
 * outcome or method needs none, and changing one that's recorded does: that reason is the
 * change's own, as it makes a revision at once.
 */

import { ifMatch, isStale, unwrap } from "@ikisci/sdk";
import { useQueryClient } from "@tanstack/react-query";
import { useId, useRef, useState } from "react";
import { Button as AriaButton, Menu, MenuItem, MenuTrigger, Popover } from "react-aria-components";

import { fieldErrors, iki, problemOf, useApiMutation } from "../api";
import {
  ENTRY_MISSING_REASON,
  ENTRY_REASON_HELP,
  entryFlags,
  lapseText,
  reasonFlags,
  reasonFor,
  refusedReason,
  type ChangeReason,
  type Pending,
} from "../change-reasons";
import { formatDate, type Entity } from "../entities";
import { blockLabel, protocolRunQuery, type ProtocolRun, type StepOutcome } from "../notebook";
import type { DraftController, DraftSnapshot } from "../notebook-draft";
import { PROTOCOL_STEP_STATUS } from "../status-words";
import { Button, ConfirmDialog, RadioField, TextField, useMessages } from "../ui";
import { useReasonFocus } from "./notebook-correction";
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

interface Refusal {
  message: string;
  why: ChangeReason;
}

/** What the Reason field says when Iki refused a change for want of one, or undefined: the
 * page's own words for the cause, or Iki's when it gave none. */
function reasonRefused(error: unknown): Refusal | undefined {
  if (!error) return undefined;
  const problem = problemOf(error);
  const message = fieldErrors(problem)["reason"];
  if (!message) return undefined;
  const why = refusedReason(problem);
  return { message: why === "unknown" ? message : ENTRY_MISSING_REASON[why], why };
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
        // Refused for its reason, as when someone signed meanwhile: what the entry needs
        // now is read again, for the person to say why.
        if (reasonRefused(error)) await controller.refresh();
        // Someone saved or recorded meanwhile: once more, over what they made.
        if (!isStale(error) || tries >= 1) throw error;
        await controller.refresh();
      }
    }
  };
  const why = draft.reasonNeeded;
  return {
    /** Why every outcome needs a reason, or null: changing a recorded one can need one too,
     * which Iki says when it refuses it. */
    why,
    /** The reason the person gave for their changes, sent with an outcome that needs one, or
     * that replaces one recorded. A first outcome otherwise has nothing to explain. */
    reasonFor: (status: StepOutcome["status"]) => (why || status !== "pending" ? draft.reason : ""),
    needsReason: why !== null && !draft.reason.trim(),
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
 * why it was skipped. Done as written asks for the reason the entry's changes need, if none
 * is given yet, or when Iki refused one (`refused`). */
function OutcomeDialog({
  status,
  instruction,
  step,
  recorder,
  controller,
  pending,
  refused: refusedBefore,
  onClose,
}: {
  status: Status;
  instruction: string;
  step: StepOutcome;
  recorder: Recorder;
  controller: DraftController;
  pending: readonly Pending[];
  refused?: Refusal | undefined;
  onClose: () => void;
}) {
  const { say } = useMessages();
  const [performed, setPerformed] = useState(status === step.status ? (step.performed ?? "") : "");
  const [reason, setReason] = useState(
    status === step.status
      ? (step.reason ?? "")
      : status === "done"
        ? recorder.reasonFor(step.status)
        : "",
  );
  const [missing, setMissing] = useState(false);
  const record = useApiMutation(async () => {
    if (status === "done" && recorder.why) controller.giveReason(reason);
    return recorder.step(
      step,
      status,
      reason.trim(),
      status === "done_with_deviation" ? performed.trim() : "",
    );
  });
  const problem = record.error ? problemOf(record.error) : undefined;
  const errors = fieldErrors(problem);
  const refused = record.error ? reasonRefused(record.error) : refusedBefore;
  const field = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(field, refused?.message);
  // Still needed once Iki has said so, while the person's next try is on its way.
  const why = recorder.why ?? refused?.why ?? refusedBefore?.why ?? null;
  const title =
    status === "skipped"
      ? "Skip this step"
      : status === "done_with_deviation"
        ? "Done with a deviation"
        : "Mark this step done";
  // A deviation or a skip says why, and that reason goes with it.
  const ready =
    (status !== "done_with_deviation" || performed.trim()) && (status === "done" || reason.trim());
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
        if (status === "done" && why && !reason.trim()) {
          setMissing(true);
          ask();
          return;
        }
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
      {why === "lapse" ? <p>{lapseText(pending, "Recording this outcome")}</p> : null}
      {status === "done" ? (
        <div ref={field}>
          <TextField
            label="Your reason for these changes"
            value={reason}
            onChange={(value) => {
              setReason(value);
              setMissing(false);
            }}
            maxLength={2000}
            multiline
            optional={!why}
            error={missing && why ? ENTRY_MISSING_REASON[why] : refused?.message}
            help={why ? ENTRY_REASON_HELP[why] : "Why, for the record. It’s kept in its history."}
          />
        </div>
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
  pending = [],
}: {
  entryId: string;
  step: StepOutcome;
  instruction: string;
  draft: DraftSnapshot;
  controller: DraftController;
  /** The signatures given on the entry's revision, which an outcome lapses. */
  pending?: readonly Pending[];
}) {
  const { say } = useMessages();
  const recorder = useRecord(entryId, draft, controller);
  const [asking, setAsking] = useState<Status | null>(null);
  // Iki refused a press of Done for want of a reason: the dialog asks for one, saying why.
  const [refused, setRefused] = useState<Refusal>();
  const done = useApiMutation(() =>
    recorder.step(step, "done", recorder.reasonFor(step.status), ""),
  );
  const pressDone = () => {
    setRefused(undefined);
    if (recorder.needsReason) {
      setAsking("done");
      return;
    }
    done.mutate(undefined, {
      onSuccess: () => {
        say("Recorded: done.");
      },
      onError: (error) => {
        const why = reasonRefused(error);
        if (why) {
          setRefused(why);
          setAsking("done");
        }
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
      {done.error && !reasonRefused(done.error) ? (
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
          pending={pending}
          refused={asking === "done" ? refused : undefined}
          onClose={() => {
            setAsking(null);
            setRefused(undefined);
            done.reset();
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
  pending = [],
}: {
  entity: Entity;
  run: ProtocolRun;
  names: Names;
  /** While the person writes the entry: its draft, to record over. */
  writing?: { draft: DraftSnapshot; controller: DraftController } | undefined;
  /** The signatures given on the entry's revision, which recording outcomes lapses. */
  pending?: readonly Pending[];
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
          pending={pending}
          onClose={() => {
            setFinishing(false);
          }}
        />
      ) : null}
    </section>
  );
}

/** Marking every required step left done as written, under one name, with the reason the
 * entry's changes need, if they need one. */
function FinishDialog({
  entity,
  count,
  writing,
  pending,
  onClose,
}: {
  entity: Entity;
  count: number;
  writing: { draft: DraftSnapshot; controller: DraftController };
  pending: readonly Pending[];
  onClose: () => void;
}) {
  const { say } = useMessages();
  const recorder = useRecord(entity.id, writing.draft, writing.controller);
  const [reason, setReason] = useState(recorder.reasonFor("pending"));
  const [missing, setMissing] = useState(false);
  const finish = useApiMutation(async (asks: boolean) => {
    if (recorder.why) writing.controller.giveReason(reason);
    return recorder.finish(asks ? reason.trim() : "");
  });
  const refused = reasonRefused(finish.error);
  const field = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(field, refused?.message);
  const why = recorder.why ?? refused?.why ?? null;
  const steps = count === 1 ? "step" : `${String(count)} steps`;
  return (
    <ConfirmDialog
      isOpen
      title={`Mark the remaining ${steps} done?`}
      confirmLabel="Mark done"
      confirmVariant="primary"
      busy={finish.isPending}
      problem={finish.error && !refused ? problemOf(finish.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        if (why && !reason.trim()) {
          setMissing(true);
          ask();
          return;
        }
        finish.mutate(why !== null, {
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
      {why === "lapse" ? <p>{lapseText(pending, "Marking them done")}</p> : null}
      {why ? (
        <div ref={field}>
          <TextField
            label="Your reason for these changes"
            value={reason}
            onChange={(value) => {
              setReason(value);
              setMissing(false);
            }}
            maxLength={2000}
            multiline
            error={missing ? ENTRY_MISSING_REASON[why] : refused?.message}
            help={ENTRY_REASON_HELP[why]}
          />
        </div>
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
  pending = [],
}: {
  entity: Entity;
  writing?: { draft: DraftSnapshot; controller: DraftController } | undefined;
  /** The signatures given on the entry's revision, which changing its method lapses. */
  pending?: readonly Pending[];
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
          pending={pending}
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

/** What the method's fields would hold, as the dialog saves them. */
function methodValues(
  choice: MethodChoice,
  outsideId: string,
  outsideRevision: string,
  noMethod: string,
): Record<string, string | null> {
  return choice === "none"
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
}

function MethodDialog({
  entity,
  writing,
  pending,
  initial,
  onClose,
}: {
  entity: Entity;
  writing: { draft: DraftSnapshot; controller: DraftController };
  pending: readonly Pending[];
  initial: { choice: MethodChoice; outsideId: string; outsideRevision: string; noMethod: string };
  onClose: () => void;
}) {
  const { say } = useMessages();
  const [choice, setChoice] = useState<MethodChoice>(initial.choice);
  const [outsideId, setOutsideId] = useState(initial.outsideId);
  const [outsideRevision, setOutsideRevision] = useState(initial.outsideRevision);
  const [noMethod, setNoMethod] = useState(initial.noMethod);
  const [reason, setReason] = useState(writing.draft.reason);
  const [missing, setMissing] = useState(false);
  const values = methodValues(choice, outsideId, outsideRevision, noMethod);
  // Filling in a method not recorded yet needs no reason under a regulated flow; changing
  // or clearing one that is does (ADR 0392).
  const saved = entity.values as Record<string, unknown>;
  const changed = Object.keys(values).filter((name) => {
    const was = saved[name];
    return (values[name] ?? null) !== (typeof was === "string" && was ? was : null);
  });
  const asked = reasonFor(
    {
      ...entryFlags(writing.draft.can, writing.draft.correction !== null),
      savedFields: reasonFlags(entity).savedFields ?? [],
    },
    changed,
  );
  const save = useApiMutation(async (asks: boolean) => {
    if (asks && writing.draft.reasonNeeded) writing.controller.giveReason(reason);
    for (let tries = 0; ; tries++) {
      try {
        const saved = unwrap(
          await iki.PATCH("/api/v1/entities/{ref}", {
            params: {
              path: { ref: entity.id },
              header: ifMatch(writing.controller.getSnapshot().revision),
            },
            body: { values, reason: asks ? reason.trim() : "" },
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
  const refused = errors["reason"];
  const field = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(field, refused);
  const why = asked ?? (refused ? "unknown" : null);
  const ready = choice === "none" ? noMethod.trim() : outsideId.trim();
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
        if (why && !reason.trim()) {
          setMissing(true);
          ask();
          return;
        }
        save.mutate(why !== null, {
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
      {why === "lapse" ? <p>{lapseText(pending, "Saving the method")}</p> : null}
      {why ? (
        <div ref={field}>
          <TextField
            label="Your reason for these changes"
            value={reason}
            onChange={(value) => {
              setReason(value);
              setMissing(false);
            }}
            maxLength={2000}
            multiline
            error={missing ? ENTRY_MISSING_REASON[why] : refused}
            help={ENTRY_REASON_HELP[why]}
          />
        </div>
      ) : null}
    </ConfirmDialog>
  );
}
