/**
 * Why changes to an entry need a reason (ADR 0120, 0392), and the person's reason, asked for
 * once. Said up front for an entry whose lock was lifted, as when review returns it: who
 * returned it and why; and for one whose change lapses a signature given on its revision:
 * whose. Under a regulated flow it's asked only when Iki refuses a save or a checkpoint for
 * want of one: which changes need it, with the way to each block. The reason goes with every
 * autosave and step outcome up to the next checkpoint, and is in its history with each.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type RefObject, type SubmitEvent } from "react";

import { meQuery } from "../api";
import {
  CAUSE_TEXT,
  ENTRY_MISSING_REASON,
  lapseText,
  unknownReason,
  type Pending,
  type ReasonCause,
} from "../change-reasons";
import { personName } from "../entities";
import { blockLabel, serialize } from "../notebook";
import type { DraftController, DraftSnapshot } from "../notebook-draft";
import { Button, TextField } from "../ui";

function when(value: string): string {
  return new Date(value).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

/** "Dana Okafor returned it from Submitted to Draft on 1 Dec 2026, 14:05: “Missing control”." */
function liftedText(
  lifted: NonNullable<DraftSnapshot["correction"]>["lifted"],
  me: string | undefined,
): string {
  if (!lifted) return "Its lock was lifted.";
  const from = lifted.state_from ? ` from ${lifted.state_from.label}` : "";
  const at = lifted.at ? ` on ${when(lifted.at)}` : "";
  const why = lifted.reason ? `: “${lifted.reason}”.` : ".";
  // No one, for a plugin's update that moved it out of a state it removed.
  const returned = lifted.user
    ? `${lifted.user.id === me ? "You" : personName(lifted.user)} returned it`
    : "It was returned";
  return `${returned}${from} to ${lifted.state_to.label}${at}${why}`;
}

/**
 * Focus for a Reason field, as a form's first problem takes it: `ref` is on what holds the
 * field. The function it gives moves focus there, as does each refusal Iki gives for it.
 */
export function useReasonFocus(ref: RefObject<HTMLElement | null>, refused: unknown): () => void {
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    if (asked) ref.current?.querySelector<HTMLElement>("textarea, input")?.focus();
  }, [asked, ref]);
  useEffect(() => {
    if (refused) ref.current?.querySelector<HTMLElement>("textarea, input")?.focus();
  }, [refused, ref]);
  return () => {
    setAsked((n) => n + 1);
  };
}

/** Under the field while something typed waits for the reason. */
const UNSAVED = "Your recent changes aren’t saved until you give a reason.";

/** What the panel says of why changes need a reason: its title, what it explains, each cause
 * once, and what it says once a reason is given. */
function why(
  draft: DraftSnapshot,
  pending: readonly Pending[],
  me: string | undefined,
): { title: string; text: string[]; changed: string[]; given: string } {
  const causes = draft.error?.kind === "reason" ? draft.error.causes : [];
  const has = (cause: ReasonCause["cause"]) => causes.some((each) => each.cause === cause);
  const changed = (["recorded_content", "other_author", "draft_age"] as const)
    .filter(has)
    .map((cause) => CAUSE_TEXT[cause]);
  const { correction } = draft;
  if (correction !== null || has("reopened")) {
    const lifted = liftedText(correction?.lifted ?? null, me);
    return {
      title: correction?.lifted
        ? `Returned to ${correction.lifted.state_to.label}`
        : "Changes need a reason",
      text: [
        lifted,
        "It was locked before, so each change to it from now on is kept in its history with a reason. Say why you’re changing it once: your reason goes with every save until the entry is locked again.",
        ...(has("pending_signature") ? [lapseText(pending, "Changing this entry")] : []),
      ],
      changed,
      given: `${lifted} Your changes are saved with your reason`,
    };
  }
  if (draft.reasonNeeded === "lapse" || has("pending_signature")) {
    return {
      title: "Changes lapse a pending signature",
      text: [
        lapseText(pending, "Changing this entry"),
        "Your reason goes with every save you make here.",
      ],
      changed,
      given:
        "Changing this entry lapses a pending signature. Your changes are saved with your reason",
    };
  }
  return {
    title: "Changes need a reason",
    text:
      draft.error?.kind === "reason" && !changed.length
        ? [
            `${unknownReason("entry")} Say why you’re changing it once: your reason goes with every save until the next checkpoint.`,
          ]
        : [],
    changed,
    given: "Your changes are saved with your reason until the next checkpoint",
  };
}

/** Whether the panel asks for a reason, or says the one given: nothing, for an entry whose
 * changes need none that Iki has said. */
export function CorrectionPanel({
  draft,
  controller,
  pending = [],
  asked,
  onJump,
  onDone,
}: {
  draft: DraftSnapshot;
  controller: DraftController;
  /** The signatures given on the entry's revision, which a change lapses. */
  pending?: readonly Pending[];
  /** Goes up each time the person asks for the Reason field, from a block that needs one. */
  asked: number;
  /** Goes to a block, by its editor key. */
  onJump: (key: string) => void;
  /** The person has answered: back to their writing. */
  onDone: () => void;
}) {
  const me = useQuery(meQuery).data?.id;
  const [editing, setEditing] = useState(false);
  const refused = draft.error?.kind === "reason";
  const needed = draft.reasonNeeded !== null || refused;
  const asking = refused || editing || (needed && !draft.reason);
  const said = why(draft, pending, me);
  return (
    <>
      {/* There from the start, so a refusal that comes while someone writes is read out
          without moving them. */}
      <p className="visually-hidden" aria-live="polite">
        {refused && said.changed.length
          ? `${said.changed.join(" ")} Say why. ${waitText(draft)}`
          : ""}
      </p>
      {asking ? (
        <ReasonForm
          draft={draft}
          said={said}
          controller={controller}
          asked={asked}
          onJump={onJump}
          onDone={() => {
            setEditing(false);
            onDone();
          }}
          {...(editing && draft.reason && !refused
            ? {
                onCancel: () => {
                  setEditing(false);
                },
              }
            : {})}
        />
      ) : draft.reason ? (
        <div className="nb-correction nb-correction-given" role="group" aria-label="Correction">
          <p>
            {said.given}: “{draft.reason}”.
          </p>
          <Button
            variant="quiet"
            label="Change reason for these changes"
            onClick={() => {
              setEditing(true);
            }}
          >
            Change reason
          </Button>
        </div>
      ) : null}
    </>
  );
}

/** What waits for the reason: what was typed, or the checkpoint of what's saved. */
function waitText(draft: DraftSnapshot): string {
  return draft.dirty
    ? UNSAVED
    : "Your changes are autosaved, but not in a checkpoint until you give a reason.";
}

/** Asking for the reason: kept while it's asked for, so it begins afresh the next time. */
function ReasonForm({
  draft,
  said,
  controller,
  asked,
  onJump,
  onDone,
  onCancel,
}: {
  draft: DraftSnapshot;
  said: ReturnType<typeof why>;
  controller: DraftController;
  asked: number;
  onJump: (key: string) => void;
  onDone: () => void;
  onCancel?: () => void;
}) {
  const id = useId();
  const [typed, setTyped] = useState(draft.reason);
  const [missing, setMissing] = useState(false);
  const error = draft.error?.kind === "reason" ? draft.error : null;
  // Focus moves to the reason when the person asks for it, or asks to save without one. A
  // refusal comes from an autosave while they write, so it's said without taking their cursor.
  const field = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(field, undefined);
  const wanted = useRef(asked);
  useEffect(() => {
    if (wanted.current === asked) return;
    wanted.current = asked;
    field.current?.querySelector<HTMLElement>("textarea")?.focus();
  }, [asked]);

  const ids = new Set(error?.causes.flatMap((cause) => cause.block_ids));
  const blocks = draft.blocks.filter((block) => block.block_id && ids.has(block.block_id));
  const removed = ids.size - blocks.length;
  const waiting = draft.awaitingReason || (draft.dirty && error !== null);
  const missingText =
    ENTRY_MISSING_REASON[
      draft.correction ? "reopened" : draft.reasonNeeded === "lapse" ? "lapse" : "unknown"
    ];
  const submit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!typed.trim()) {
      setMissing(true);
      ask();
      return;
    }
    controller.giveReason(typed);
    onDone();
  };
  return (
    <section
      className="alert alert-warning nb-correction"
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-why`}
    >
      <h3 className="alert-title" id={`${id}-title`}>
        {said.title}
      </h3>
      <div id={`${id}-why`}>
        {said.text.map((text) => (
          <p key={text}>{text}</p>
        ))}
        {said.changed.length > 1 ? (
          <>
            <ul>
              {said.changed.map((text) => (
                <li key={text}>{text}</li>
              ))}
            </ul>
            <p>Say why.</p>
          </>
        ) : said.changed.length ? (
          <p>{said.changed[0]} Say why.</p>
        ) : null}
      </div>
      {blocks.length || removed ? (
        <div className="nb-correction-blocks">
          {blocks.length ? (
            <ul aria-label="Blocks that need a reason">
              {blocks.map((block) => (
                <li key={block.key}>
                  <Button
                    variant="quiet"
                    label={`Go to ${blockLabel(serialize(block))}`}
                    onClick={() => {
                      onJump(block.key);
                    }}
                  >
                    {blockLabel(serialize(block))}
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}
          {removed ? (
            <p>
              {removed === 1 ? "One block" : `${String(removed)} blocks`} you removed{" "}
              {removed === 1 ? "needs" : "need"} a reason too.
            </p>
          ) : null}
        </div>
      ) : null}
      <form className="nb-correction-form" onSubmit={submit} noValidate>
        <div ref={field}>
          <TextField
            label="Your reason for these changes"
            value={typed}
            onChange={(value) => {
              setTyped(value);
              setMissing(false);
            }}
            error={
              missing ? missingText : error && !error.causes.length ? error.message : undefined
            }
            help={
              waiting || error
                ? waitText({ ...draft, dirty: waiting })
                : draft.correction
                  ? "For example, what review asked you to correct."
                  : "For example, what was recorded wrongly, or what you added."
            }
            maxLength={2000}
            multiline
          />
        </div>
        <div className="actions">
          <Button type="submit" variant="primary">
            {waiting
              ? "Save with this reason"
              : error?.checkpoint === "idle" || error?.checkpoint === "checkpoint"
                ? "Checkpoint with this reason"
                : "Use this reason"}
          </Button>
          {waiting && said.changed.length ? (
            <Button
              variant="quiet"
              onClick={() => {
                controller.putBack();
                onDone();
              }}
            >
              I’ve undone that change
            </Button>
          ) : null}
          {onCancel ? (
            <Button variant="quiet" onClick={onCancel}>
              Cancel
            </Button>
          ) : null}
        </div>
      </form>
    </section>
  );
}
