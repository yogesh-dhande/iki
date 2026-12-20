/**
 * Why changes to an entry need a reason (ADR 0120, 0392), said up front in its editor, and
 * the person's reason, asked for once. An entry whose lock was lifted, as when review
 * returns it, says who returned it and why. Under a regulated flow, changing its saved
 * writing needs one; a first fill of an empty entry doesn't. In any flow, a change that
 * lapses a signature given on its revision says whose. The reason goes with every autosave,
 * checkpoint and step outcome while the entry needs one, and is in its history with each.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type RefObject, type SubmitEvent } from "react";

import { meQuery } from "../api";
import { ENTRY_MISSING_REASON, lapseText, type Pending } from "../change-reasons";
import { personName } from "../entities";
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

/** What the panel says of why changes need a reason: its title, and what it explains. */
function why(
  draft: DraftSnapshot,
  pending: readonly Pending[],
  me: string | undefined,
): { title: string; text: string[]; given: string } {
  const correction = draft.correction;
  if (correction) {
    const lifted = liftedText(correction.lifted, me);
    return {
      title: correction.lifted
        ? `Returned to ${correction.lifted.state_to.label}`
        : "Changes need a reason",
      text: [
        lifted,
        "It was locked before, so each change to it from now on is kept in its history with a reason. Say why you’re changing it once: your reason goes with every save until the entry is locked again.",
      ],
      given: lifted,
    };
  }
  if (draft.reasonNeeded === "lapse") {
    const lapse = lapseText(pending, "Changing this entry");
    return {
      title: "Changes lapse a pending signature",
      text: [lapse, "Your reason goes with every save you make here."],
      given: "Changing this entry lapses a pending signature.",
    };
  }
  if (draft.reasonNeeded === "correction") {
    return {
      title: "Changes need a reason",
      text: [
        "This entry is reviewed under a regulated flow, so changing what’s saved in it needs a reason. Say why you’re changing it once: your reason goes with every save you make here, and is kept in its history.",
      ],
      given: "This entry is reviewed under a regulated flow.",
    };
  }
  return {
    title: "Changes need a reason",
    text: [
      "Iki needs a reason for changes to this entry now. Say why you’re changing it once: your reason goes with every save you make here.",
    ],
    given: "",
  };
}

export function CorrectionPanel({
  draft,
  controller,
  pending = [],
}: {
  draft: DraftSnapshot;
  controller: DraftController;
  /** The signatures given on the entry's revision, which a change lapses. */
  pending?: readonly Pending[];
}) {
  const id = useId();
  const me = useQuery(meQuery).data?.id;
  const [editing, setEditing] = useState(false);
  const [typed, setTyped] = useState(draft.reason);
  const [missing, setMissing] = useState(false);
  const refused = draft.error?.kind === "reason" ? draft.error.message : undefined;
  // Focus moves to the reason when the person asks to save without one. A refusal comes
  // from an autosave while they write, so it's said here without taking their cursor.
  const field = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(field, undefined);
  const needed = draft.correction ? "reopened" : draft.reasonNeeded;
  if (!needed) return null;
  const asking = !draft.reason || editing || refused !== undefined;
  const said = why(draft, pending, me);

  if (!asking) {
    return (
      <div className="nb-correction nb-correction-given" role="group" aria-label="Correction">
        <p>
          {said.given ? `${said.given} ` : ""}Your changes are saved with your reason: “
          {draft.reason}”.
        </p>
        <Button
          variant="quiet"
          label="Change reason for these changes"
          onClick={() => {
            setTyped(draft.reason);
            setMissing(false);
            setEditing(true);
          }}
        >
          Change reason
        </Button>
      </div>
    );
  }

  const submit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!typed.trim()) {
      setMissing(true);
      ask();
      return;
    }
    controller.giveReason(typed);
    setEditing(false);
  };
  const waiting = draft.awaitingReason || (draft.dirty && refused !== undefined);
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
      </div>
      {waiting ? (
        <p>What you’ve written is kept in this browser, and saved once you give a reason.</p>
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
            error={missing ? ENTRY_MISSING_REASON[needed] : refused}
            help={
              draft.correction
                ? "For example, what review asked you to correct."
                : "For example, what was recorded wrongly, or what you added."
            }
            maxLength={2000}
            multiline
          />
        </div>
        <div className="actions">
          <Button type="submit" variant="primary">
            {waiting ? "Save with this reason" : "Use this reason"}
          </Button>
          {editing && draft.reason && refused === undefined ? (
            <Button
              variant="quiet"
              onClick={() => {
                setEditing(false);
              }}
            >
              Cancel
            </Button>
          ) : null}
        </div>
      </form>
    </section>
  );
}
