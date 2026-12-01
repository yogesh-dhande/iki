/**
 * Correcting an entry whose lock was lifted (ADR 0120), as when review returns it: the
 * editor says so up front, with who returned it and why, and asks the author once for the
 * reason for this round of corrections. Their reason goes with every autosave and
 * checkpoint until the entry locks again, and is in its history with each.
 */

import { useQuery } from "@tanstack/react-query";
import { useId, useState, type SubmitEvent } from "react";

import { meQuery } from "../api";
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

export function CorrectionPanel({
  draft,
  controller,
}: {
  draft: DraftSnapshot;
  controller: DraftController;
}) {
  const id = useId();
  const me = useQuery(meQuery).data?.id;
  const [editing, setEditing] = useState(false);
  const [typed, setTyped] = useState(draft.reason);
  const [missing, setMissing] = useState(false);
  const correction = draft.correction;
  if (!correction) return null;
  const refused = draft.error?.kind === "reason" ? draft.error.message : undefined;
  const asking = !draft.reason || editing || refused !== undefined;
  const lifted = liftedText(correction.lifted, me);

  if (!asking) {
    return (
      <div className="nb-correction nb-correction-given" role="group" aria-label="Correction">
        <p>
          {lifted} Your changes are saved with your reason: “{draft.reason}”.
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
        {correction.lifted
          ? `Returned to ${correction.lifted.state_to.label}`
          : "Changes need a reason"}
      </h3>
      <div id={`${id}-why`}>
        <p>{lifted}</p>
        <p>
          It was locked before, so each change to it from now on is kept in its history with a
          reason. Say why you’re changing it once: your reason goes with every save until the entry
          is locked again.
        </p>
      </div>
      {waiting ? (
        <p>What you’ve written is kept in this browser, and saved once you give a reason.</p>
      ) : null}
      <form className="nb-correction-form" onSubmit={submit} noValidate>
        <TextField
          label="Your reason for these changes"
          value={typed}
          onChange={(value) => {
            setTyped(value);
            setMissing(false);
          }}
          error={missing ? "Give a reason for these changes." : refused}
          help="For example, what review asked you to correct."
          maxLength={2000}
          multiline
        />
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
