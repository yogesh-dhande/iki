/**
 * Starting an addendum to a signed, released notebook entry (ADR 0361), with the reason for
 * it. Loaded when someone starts one.
 */

import { isStale, unwrap } from "@ikisci/sdk";
import { useRouter } from "@tanstack/react-router";
import { useState } from "react";

import { iki, problemOf, useApiMutation } from "../api";
import { ENTITIES, type Entity } from "../entities";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import { ConfirmDialog, TextField, useMessages } from "../ui";

/** The most a title can be. */
const TITLE_MAX = 200;
/** Starts an addendum to the released entry the person read: a new entry, amending that
 * exact revision, with the reason for it, reviewed and signed under the entry's procedure. */
export function StartAddendumDialog({ entity, onClose }: { entity: Entity; onClose: () => void }) {
  const [title, setTitle] = useState(() =>
    `Addendum to ${entity.hrid}: ${entity.title}`.slice(0, TITLE_MAX),
  );
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState<{ title?: boolean; reason?: boolean }>({});
  const router = useRouter();
  const { say } = useMessages();
  const start = useApiMutation(
    async ({ header, title, reason }: { header: IfMatch; title: string; reason: string }) =>
      unwrap(
        await iki.POST("/api/v1/notebook-entries/{ref}/amendments", {
          params: { path: { ref: entity.id }, header },
          body: { title, reason },
        }),
      ),
  );
  // From the revision they read: one signed or amended meanwhile is refused (ADR 0300).
  const rev = useRevisioned(entity, { error: start.error, refresh: ENTITIES });
  const project = entity.owner_project?.name ?? "its project";
  const problem = rev.changed
    ? changedProblem(
        `${entity.hrid} changed while this was open. The page now shows it as it is: check it, then start the addendum again.`,
      )
    : start.error && !isStale(start.error)
      ? problemOf(start.error)
      : undefined;
  return (
    <ConfirmDialog
      isOpen
      title={`Amend ${entity.hrid} with a signed addendum`}
      confirmLabel="Start the addendum"
      confirmVariant="primary"
      busy={start.isPending || rev.rereading}
      problem={problem}
      onCancel={onClose}
      onConfirm={() => {
        const shown = { title: title.trim(), reason: reason.trim() };
        if (!shown.title || !shown.reason) {
          setMissing({ title: !shown.title, reason: !shown.reason });
          return;
        }
        rev.submit((header, read) => {
          start.mutate(
            { header, ...shown },
            {
              onSuccess: (made) => {
                onClose();
                // Said on the addendum's page, where it's written and signed.
                void router
                  .navigate({ to: "/entities/$ref/", params: { ref: made.hrid } })
                  .then(() => {
                    say(
                      `Started ${made.hrid}, an addendum to ${read.hrid}, revision ${String(read.revision)}.`,
                    );
                  });
              },
            },
          );
        });
      }}
    >
      <p>
        {entity.hrid}, revision {rev.read.revision}, stays exactly as it was signed, with its
        signatures. The addendum is a new entry in {project}: in it you write what changed and the
        corrected conclusion. It’s reviewed and signed under the same procedure as {entity.hrid},
        with fresh signatures.
      </p>
      <p>
        Once the addendum is signed and released, it’s the current conclusion, and {entity.hrid} is
        shown as superseded by it. Until then, {entity.hrid} stays the current conclusion.
      </p>
      <TextField
        label="Addendum title"
        value={title}
        onChange={(value) => {
          setTitle(value);
          setMissing((m) => ({ ...m, title: false }));
        }}
        error={missing.title ? "Give the addendum a title." : undefined}
        maxLength={TITLE_MAX}
      />
      <TextField
        label="Reason for the amendment"
        value={reason}
        onChange={(value) => {
          setReason(value);
          setMissing((m) => ({ ...m, reason: false }));
        }}
        error={missing.reason ? "Say why the signed conclusion needs amending." : undefined}
        maxLength={2000}
        multiline
        help="What was wrong in the signed version. It’s part of what the addendum’s signers sign, and it can’t be changed."
      />
    </ConfirmDialog>
  );
}

export default StartAddendumDialog;
