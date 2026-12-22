/**
 * A record's hold (ADR 0321): for a type that can be held, such as a container, a lot or
 * an instrument, who held it, as which lab role, why and when, what it stops and who lifts
 * it. It's set and lifted with a reason, as a revision of its own, by those its type lets:
 * never by editing its values. A rule's holds (ADR 0127), which a review clears, are
 * `EntityHolds`'s, apart from this.
 */

import { isStale, unwrap, type Schemas } from "@ikisci/sdk";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useState } from "react";

import { fieldErrors, iki, problemOf, useApiMutation } from "../api";
import { ENTITIES, entityQuery, personName, type Entity } from "../entities";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import {
  Badge,
  Button,
  ConfirmDialog,
  RadioField,
  RelativeTime,
  TextField,
  useMessages,
} from "../ui";
import { VIA } from "./revision-text";

type OnHold = Schemas["OnHoldOut"];
type Block = OnHold["blocks"][number];

const BLOCKS: Record<Block, string> = {
  draw: "drawn from",
  transfer: "transferred",
  split: "split",
  book: "booked",
};

function either(words: string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} or ${words[words.length - 1] ?? ""}`;
}

/** What a hold stops, as a sentence: “It can’t be drawn from, transferred or split until
 * its hold is lifted.” */
export function stopsText(blocks: readonly Block[]): string {
  if (!blocks.length) return "";
  return `It can’t be ${either(blocks.map((b) => BLOCKS[b]))} until its hold is lifted.`;
}

/** The header's pill for a held record. */
export function HoldBadge({ entity }: { entity: Entity }) {
  return entity.hold ? <Badge>On hold</Badge> : null;
}

/** Who held it and how: “Dana Lee, as QA, in the web app”; a run's hold says it was a run. */
function heldBy(hold: OnHold) {
  const who = personName(hold.held_by);
  const as = hold.held_as_label ? `, as ${hold.held_as_label}` : "";
  const how = hold.via === "run" ? "by a run" : (VIA[hold.via] ?? hold.via);
  return (
    <>
      {who}
      {as}, {how}
      {hold.agent ? `, through ${hold.agent}` : ""}
    </>
  );
}

/** Why a derived hold is held: “Held because TUB-000123 is on hold (QA: its reason), put
 * on hold by Dana Lee.” The record it extends, the role that hold was set as, and why; and,
 * once that hold is lifted, that it was, when and by whom, as this one stays until it's
 * lifted too. */
function HeldBecause({ because }: { because: NonNullable<OnHold["because"]> }) {
  const lifted = because.lifted;
  return (
    <p>
      Held because{" "}
      <Link to="/entities/$ref/" params={{ ref: because.id }}>
        {because.hrid}
      </Link>{" "}
      {lifted ? "was" : "is"} on hold ({because.held_as_label ?? "no role"}: “{because.reason}”)
      {because.held_by ? `, put on hold by ${personName(because.held_by)}` : ""}.
      {lifted ? (
        <>
          {" "}
          That hold was lifted
          {lifted.lifted_by ? ` by ${personName(lifted.lifted_by)}` : ""},{" "}
          <RelativeTime value={lifted.lifted_at} /> (revision {lifted.revision}); this one stays
          until it’s lifted too.
        </>
      ) : null}
    </p>
  );
}

/** A held record's banner, with Lift for those who may lift its hold. */
export function EntityHold({ entity }: { entity: Entity }) {
  const [lifting, setLifting] = useState(false);
  const id = useId();
  const hold = entity.hold;
  if (!hold) return null;
  const lifters = hold.lifted_by.map((r) => r.label);
  return (
    <section className="alert alert-error" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        On hold
      </h2>
      {hold.because ? <HeldBecause because={hold.because} /> : <p>“{hold.reason}”</p>}
      <p>
        {hold.because ? "Extended to it by " : "Put on hold by "}
        {heldBy(hold)}, <RelativeTime value={hold.held_at} /> (revision {hold.revision}).{" "}
        {stopsText(hold.blocks)}
      </p>
      <p>{lifters.length ? `Lifted by ${either(lifters)}.` : "No role lifts it now."}</p>
      {!entity.can.hold?.lift && entity.can.hold?.lift_why_not ? (
        <p>You can’t lift it: {entity.can.hold.lift_why_not}</p>
      ) : null}
      {entity.can.hold?.lift ? (
        <div className="actions">
          <Button
            onClick={() => {
              setLifting(true);
            }}
          >
            Lift hold
          </Button>
        </div>
      ) : null}
      {lifting ? (
        <HoldDialog
          entity={entity}
          lift
          onClose={() => {
            setLifting(false);
          }}
        />
      ) : null}
    </section>
  );
}

/** Putting a record on hold, or lifting its hold, with a reason for its history. A person
 * who may hold it as several roles chooses one: it decides who lifts the hold. */
export function HoldDialog({
  entity,
  lift = false,
  onClose,
}: {
  entity: Entity;
  lift?: boolean;
  onClose: () => void;
}) {
  const roles = entity.can.hold?.set_as ?? [];
  const [reason, setReason] = useState("");
  // With one role, it's that one; with several, the person says which: never guessed.
  const [role, setRole] = useState(roles.length === 1 ? (roles[0]?.name ?? "") : "");
  const [missing, setMissing] = useState<{ reason?: boolean; role?: boolean }>({});
  const { say } = useMessages();
  const client = useQueryClient();
  const change = useApiMutation(async (header: IfMatch) =>
    lift
      ? unwrap(
          await iki.POST("/api/v1/entities/{ref}/hold/lift", {
            params: { path: { ref: entity.id }, header },
            body: { reason: reason.trim() },
          }),
        )
      : unwrap(
          await iki.POST("/api/v1/entities/{ref}/hold", {
            params: { path: { ref: entity.id }, header },
            body: { reason: reason.trim(), ...(roles.length > 1 ? { role } : {}) },
          }),
        ),
  );
  const rev = useRevisioned(entity, { error: change.error, refresh: ENTITIES });
  const problem = change.error && !isStale(change.error) ? problemOf(change.error) : undefined;
  const errors = fieldErrors(problem);
  const reasonError =
    errors["reason"] ??
    (missing.reason
      ? lift
        ? "Say why its hold is lifted."
        : "Say why it’s put on hold."
      : undefined);
  const roleError =
    errors["role"] ?? (missing.role ? "Choose the role you hold it as." : undefined);
  const hold = rev.read.hold;
  return (
    <ConfirmDialog
      isOpen
      title={lift ? `Lift the hold on ${entity.hrid}` : `Put ${entity.hrid} on hold`}
      confirmLabel={lift ? "Lift hold" : "Put on hold"}
      confirmVariant={lift ? "primary" : "danger"}
      busy={change.isPending || rev.rereading}
      problem={
        rev.changed
          ? changedProblem(
              "Someone changed it while this was open. The page now shows their change: check it, then try again.",
            )
          : problem && !errors["reason"] && !errors["role"]
            ? problem
            : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        const absent = {
          reason: !reason.trim(),
          role: !lift && roles.length > 1 && !role,
        };
        if (absent.reason || absent.role) {
          setMissing(absent);
          return;
        }
        rev.submit((header) => {
          change.mutate(header, {
            onSuccess: (saved) => {
              client.setQueryData(entityQuery(saved.hrid).queryKey, saved);
              onClose();
              say(lift ? `The hold on ${saved.hrid} is lifted.` : `${saved.hrid} is on hold now.`);
            },
          });
        });
      }}
    >
      {lift && hold ? (
        <p>
          Held by {heldBy(hold)}: “{hold.reason}”. Lifting it changes nothing else.
        </p>
      ) : !lift ? (
        <p>
          While it’s on hold, it stays as it is otherwise: its states and values don’t change.
          {roles.length === 1 && roles[0]
            ? ` You hold it as ${roles[0].label}, which decides who lifts the hold.`
            : ""}
        </p>
      ) : null}
      {!lift && roles.length > 1 ? (
        <RadioField
          label="Hold it as"
          value={role}
          onChange={(value) => {
            setRole(value);
            setMissing((was) => ({ ...was, role: false }));
          }}
          options={roles.map((r) => ({ value: r.name, label: r.label }))}
          help="You hold more than one role that puts it on hold. The one you choose decides who lifts it."
          error={roleError}
        />
      ) : null}
      <TextField
        label="Reason"
        value={reason}
        onChange={(value) => {
          setReason(value);
          setMissing((was) => ({ ...was, reason: false }));
        }}
        maxLength={2000}
        multiline
        error={reasonError}
        help={
          lift
            ? "Why, such as what the investigation found. It’s kept in its history."
            : "Why, such as a deviation or a result out of its specification. It’s kept in its history."
        }
      />
    </ConfirmDialog>
  );
}
