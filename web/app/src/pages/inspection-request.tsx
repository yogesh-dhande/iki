/**
 * Asking for an inspection export of a record (ADR 0343), from its ⋯ menu or one of its
 * revisions: a readable copy of one revision, as a PDF, or, for the project's Admins, an
 * inspection pack of it and everything linked to it. Iki freezes the revisions when it's
 * asked and writes it in the background; the person goes to its page to watch it.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useState, type SubmitEvent } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";

import { iki, problemOf, projectQuery, useApiMutation } from "../api";
import type { Entity } from "../entities";
import { required, useForm } from "../forms";
import { INSPECTIONS } from "../inspection";
import { Button, Loading, ProblemAlert, RadioField, SelectField, TextField } from "../ui";

type Signature = Schemas["SignatureOut"];
type Kind = "copy" | "pack";

/** The revisions it's sensible to pick: the current one, any being looked at, and each
 * one a signature signed, newest first, saying who signed it and what for. */
export function revisionChoices(
  current: number,
  signatures: readonly Signature[],
  shown?: number,
): { value: string; label: string }[] {
  const signed = new Map<number, string[]>();
  for (const s of signatures) {
    signed.set(s.revision, [...(signed.get(s.revision) ?? []), `${s.label} by ${s.signer_name}`]);
  }
  const numbers = [...new Set([current, ...(shown ? [shown] : []), ...signed.keys()])];
  return numbers
    .sort((a, b) => b - a)
    .map((n) => {
      const parts = [`Revision ${String(n)}`];
      if (n === current) parts.push("current");
      const by = signed.get(n);
      if (by) parts.push(`signed: ${by.join("; ")}`);
      return { value: String(n), label: parts.join(" · ") };
    });
}

export function InspectionDialog({
  entity,
  project: slug,
  signatures,
  revision,
  isOpen,
  onClose,
}: {
  entity: Entity;
  /** The slug of the project it's exported from: the one it's being read in. */
  project: string;
  signatures: readonly Signature[];
  /** A revision being looked at: chosen to start with. */
  revision?: number;
  isOpen: boolean;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const found = useQuery({ ...projectQuery(slug), enabled: isOpen });
  const project = found.data;
  const [kind, setKind] = useState<Kind>("copy");
  const [chosen, setChosen] = useState(String(revision ?? entity.revision));
  const [reason, setReason] = useState("");
  const start = useApiMutation(async (body: Schemas["InspectionIn"]) =>
    unwrap(
      await iki.POST("/api/v1/projects/{project_id}/inspection-exports", {
        params: { path: { project_id: project?.id ?? "" } },
        body,
      }),
    ),
  );
  const form = useForm(start.error, start.isPending);
  const close = () => {
    onClose();
    start.reset();
  };
  const packs = project?.can.export === true;

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!project || !form.validate({ reason: required(reason, "Say why it’s needed.") })) return;
    start.mutate(
      {
        kind,
        linked: kind === "pack",
        records: [{ record: entity.id, revision: Number(chosen) }],
        reason: reason.trim(),
      },
      {
        onSuccess: (made) => {
          void client.invalidateQueries({ queryKey: INSPECTIONS });
          client.setQueryData([...INSPECTIONS, made.id], made);
          void navigate({
            to: "/projects/$slug/inspection/$exportId/",
            params: { slug: project.slug, exportId: made.id },
          });
        },
      },
    );
  }

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen={isOpen}
      isDismissable={!start.isPending}
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            Export {entity.hrid} for inspection
          </Heading>
          {found.isError ? <ProblemAlert problem={problemOf(found.error)} /> : null}
          {found.isPending ? <Loading label="Checking what you can export…" /> : null}
          {project ? (
            <form {...form.props} onSubmit={submit}>
              {form.alert}
              <p>
                Iki freezes the revisions now, as they are, and writes the export in the background.
                Later changes stay out of it.
              </p>
              <RadioField<Kind>
                label="Export"
                value={kind}
                onChange={setKind}
                options={[
                  {
                    value: "copy",
                    label: "Readable copy",
                    description:
                      "a PDF of one revision, with its signatures, revision history, audit trail and comments",
                  },
                  {
                    value: "pack",
                    label: "Inspection pack",
                    description:
                      "this record and everything linked to it, such as the entries that mention or used it and the revisions they pinned: a readable copy of each, with the original files, in a signed bundle anyone can verify",
                    disabled: !packs,
                  },
                ]}
                {...(packs
                  ? {}
                  : { help: "Only the project’s Admins can export inspection packs." })}
              />
              <SelectField
                label="Revision"
                value={chosen}
                onChange={setChosen}
                options={revisionChoices(entity.revision, signatures, revision)}
                help={
                  kind === "pack"
                    ? "Linked records are taken as they are now, and at each revision a signature or checkpoint pinned."
                    : "The PDF shows this revision and every signature up to it."
                }
              />
              <TextField
                label="Why"
                value={reason}
                onChange={setReason}
                error={form.errors["reason"]}
                maxLength={2000}
                help="Such as “FDA inspection, request 4”. The export and the audit log keep it."
              />
              <div className="actions">
                <Button type="submit" variant="primary" busy={start.isPending} busyText="Freezing…">
                  Export
                </Button>
                <Button variant="quiet" onClick={close} disabled={start.isPending}>
                  Cancel
                </Button>
              </div>
            </form>
          ) : null}
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
