/**
 * What a record's plugins' rules say of it (ADR 0127): the rule reviews a save opened, kept
 * with a reason until someone with a lab role reviews them, and the rules a deploy found it
 * breaks. A reviewer says why it may stand, and that closes the review; a breach clears at
 * the next save that keeps the rule. And the states it's in whose standing guards are no
 * longer met (ADR 0320), since a record referring to it changed: they clear once the guard
 * is met again, or it leaves the state.
 *
 * A rule review isn't a hold (ADR 0321, ADR 0389): a record on hold can't be used, and its
 * hold is lifted; a record that needs review can't be locked, and its review is recorded.
 * The words people read keep the two apart.
 */

import { unwrap, type Schemas, isStale } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useState } from "react";

import { fieldErrors, iki, labRolesQuery, problemOf, useApiMutation, type LabRole } from "../api";
import { DateUsed } from "../calendar";
import { ENTITIES, entityQuery, personName, type Entity } from "../entities";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import { Button, ConfirmDialog, RelativeTime, TextField, useMessages } from "../ui";

type Hold = Schemas["HoldOut"];
type Lapse = Schemas["LapseOut"];

/** The lab roles (ADR 0116) that review a record for a rule, as their plugins label them: “QA”, not
 * `iki/lab_roles.qa`. A role no plugin declares now is named by its own short name. */
function roles(names: string[], declared: readonly LabRole[]): string {
  const labels = names.map(
    (n) => declared.find((r) => r.name === n)?.label ?? n.split(/[.:]/).pop() ?? n,
  );
  if (labels.length <= 1) return labels.join("");
  return `${labels.slice(0, -1).join(", ")} or ${labels[labels.length - 1] ?? ""}`;
}

/** Which records' changes found a lapse: “since QOI-000012 was created”. */
function Since({ lapse }: { lapse: Lapse }) {
  const shown = lapse.since;
  if (!shown.length && !lapse.unseen) return null;
  return (
    <span className="row-meta">
      Since{" "}
      {shown.map((s, i) => (
        <span key={s.id}>
          {i ? (i === shown.length - 1 && !lapse.unseen ? " and " : ", ") : null}
          <Link to="/entities/$ref/" params={{ ref: s.hrid }}>
            {s.hrid}
          </Link>{" "}
          was {s.change}
        </span>
      ))}
      {lapse.unseen
        ? `${shown.length ? " and " : ""}${lapse.unseen.toLocaleString()} ${
            lapse.unseen === 1 ? "record" : "records"
          } you can’t open changed`
        : null}
      . Found <RelativeTime value={lapse.found_at} />.
    </span>
  );
}

function Observations({ hold }: { hold: Hold }) {
  const evidence = hold.occurrences;
  return (
    <ul className="row-holds" aria-label="Failing observations">
      {evidence.map((o) => (
        <li key={o.id}>
          <span>{o.message}</span>{" "}
          {o.held_by ? personName(o.held_by) : "Iki’s check of its plugins’ rules"}
          {o.agent ? `, through ${o.agent}` : ""}, <RelativeTime value={o.held_at} /> (revision{" "}
          {o.revision}
          {o.entry_revision == null ? "" : `, registry entry revision ${String(o.entry_revision)}`}
          ): “{o.reason}”
          {o.date_rule ? (
            <>
              {" "}
              <DateUsed rules={[o.date_rule]} />.
            </>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

export function EntityHolds({ entity }: { entity: Entity }) {
  const [reviewing, setReviewing] = useState<Hold | null>(null);
  const id = useId();
  const holds = entity.holds ?? [];
  const breaches = entity.breaches ?? [];
  const lapses = entity.lapses ?? [];
  // Who reviews a hold, by their roles' labels: asked for with the holds, not the dialog.
  const declared = useQuery({ ...labRolesQuery, enabled: holds.length > 0 }).data ?? [];
  if (!holds.length && !breaches.length && !lapses.length) return null;
  return (
    <>
      {lapses.length ? (
        <section className="alert alert-warning" aria-labelledby={`${id}-lapses`}>
          <h2 className="section-title" id={`${id}-lapses`}>
            No longer met since it was set
          </h2>
          <p>
            Records referring to it changed since it was set to{" "}
            {lapses.length === 1 ? "its state" : "its states"}, so{" "}
            {lapses.length === 1
              ? "a condition on it is no longer met"
              : "conditions on them are no longer met"}
            . {lapses.length === 1 ? "This clears" : "These clear"} once{" "}
            {lapses.length === 1 ? "it’s" : "they’re"} met again, or it leaves the state.
          </p>
          <ul className="rows" aria-label="Conditions no longer met">
            {lapses.map((l) => (
              <li key={`${l.field}:${l.guard}`} className="row">
                <div className="row-main">
                  <span className="row-title">
                    {l.state_label}: {l.label}
                  </span>
                  <span className="row-meta">{l.message}</span>
                  <Since lapse={l} />
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {holds.length ? (
        <section className="alert alert-warning" aria-labelledby={`${id}-holds`}>
          <h2 className="section-title" id={`${id}-holds`}>
            Needs review
          </h2>
          <p>
            Saved though it breaks {holds.length === 1 ? "a rule" : "rules"} that{" "}
            {holds.length === 1 ? "asks" : "ask"} for review. Until it’s reviewed for{" "}
            {holds.length === 1 ? "this rule" : "each one"}, it can’t be set to a state that locks
            it.
          </p>
          <ul className="rows" aria-label="Rules to review">
            {holds.map((h) => (
              <li key={h.id} className="row">
                <div className="row-main">
                  <span className="row-title">{h.label}</span>
                  <Observations hold={h} />
                  {!h.can_review && h.why_not ? (
                    <span className="row-meta" id={`${id}-${h.id}-why`}>
                      {h.why_not}
                    </span>
                  ) : null}
                </div>
                <div className="row-actions">
                  <Button
                    disabled={!h.can_review}
                    label={`Review ${h.label}`}
                    describedBy={h.can_review ? undefined : `${id}-${h.id}-why`}
                    onClick={() => {
                      setReviewing(h);
                    }}
                  >
                    Review
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {breaches.length ? (
        <section className="alert alert-warning" aria-labelledby={`${id}-breaches`}>
          <h2 className="section-title" id={`${id}-breaches`}>
            Breaks its plugins’ rules
          </h2>
          <p>
            Its plugins’ rules changed after it was saved, or it was brought from elsewhere as it
            was. Its next save is checked against{" "}
            {breaches.length === 1 ? "this rule" : "these rules"}.
          </p>
          <ul className="rows" aria-label="Rules it breaks">
            {breaches.map((b) => (
              <li key={b.rule} className="row">
                <div className="row-main">
                  <span className="row-title">{b.label}</span>
                  <span className="row-meta">
                    {b.message} Found <RelativeTime value={b.found_at} />.
                  </span>
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {reviewing ? (
        <ReviewDialog
          entity={entity}
          hold={reviewing}
          declared={declared}
          onClose={() => {
            setReviewing(null);
          }}
        />
      ) : null}
    </>
  );
}

/** A record's rule review, by its ID, as the record was read. */
function holdIn(entity: Entity, id: string): Hold | undefined {
  return entity.holds?.find((h) => h.id === id);
}

function ReviewDialog({
  entity,
  hold: opened,
  declared,
  onClose,
}: {
  entity: Entity;
  hold: Hold;
  declared: readonly LabRole[];
  onClose: () => void;
}) {
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const { say } = useMessages();
  const client = useQueryClient();
  const review = useApiMutation(async ({ header, version }: { header: IfMatch; version: string }) =>
    unwrap(
      await iki.POST("/api/v1/entities/{ref}/holds/{hold_id}/review", {
        params: { path: { ref: entity.id, hold_id: opened.id }, header },
        body: { reason: reason.trim(), review_version: version },
      }),
    ),
  );
  // The record and the review as they were read, which the reviewer reviews: if either
  // changes, the reason they gave is for what they saw, so they give it again.
  const rev = useRevisioned(entity, {
    error: review.error,
    refresh: ENTITIES,
    version: (e) => `${String(e.revision)}:${holdIn(e, opened.id)?.review_version ?? ""}`,
    onCatchUp: () => {
      setReason("");
    },
  });
  const hold = holdIn(rev.read, opened.id);
  const problem = review.error && !isStale(review.error) ? problemOf(review.error) : undefined;
  const errors = fieldErrors(problem);
  const reasonError = errors["reason"] ?? (missing ? "Say why it may stand as it is." : undefined);
  return (
    <ConfirmDialog
      isOpen
      title={`Review ${entity.hrid} for “${opened.label}”`}
      confirmLabel="Record review"
      confirmVariant="primary"
      confirmDisabled={!hold}
      busy={review.isPending || rev.rereading}
      problem={
        rev.changed
          ? changedProblem(
              hold
                ? "Someone changed the record or this review while this was open. Check what it says now, then give your reason again."
                : "Someone changed the record while this was open, and it no longer needs review for this rule.",
            )
          : problem && !errors["reason"]
            ? problem
            : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        if (!hold) return;
        if (!reason.trim()) {
          setMissing(true);
          return;
        }
        rev.submit((header) => {
          review.mutate(
            { header, version: hold.review_version },
            {
              onSuccess: (saved) => {
                client.setQueryData(entityQuery(saved.hrid).queryKey, saved);
                onClose();
                say(`${saved.hrid} is reviewed for “${hold.label}”.`);
              },
            },
          );
        });
      }}
    >
      <p>You’re reviewing record revision {rev.read.revision}.</p>
      {hold ? (
        <>
          <Observations hold={hold} />
          <p>
            As one of its {roles(hold.reviewed_by, declared)} reviewers, you say why it may stand as
            it is. Your name and reason are kept in its history, and it no longer needs review for
            this rule.
          </p>
        </>
      ) : null}
      <TextField
        label="Why it may stand"
        value={reason}
        onChange={(value) => {
          setReason(value);
          setMissing(false);
        }}
        maxLength={2000}
        multiline
        error={reasonError}
      />
    </ConfirmDialog>
  );
}
