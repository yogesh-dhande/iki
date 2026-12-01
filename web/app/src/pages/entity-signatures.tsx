/**
 * A record's electronic signatures under 21 CFR Part 11 (ADR 0126): the states that need
 * them, each signature given or whether this person may give it, and every signature as
 * people read it (§11.50), checked again on request (§11.70).
 *
 * Signing sends the person to their identity provider to sign in again, both components
 * of their sign-in (§11.200); it answers to the server, which sends them back here with
 * `?signing=` and the attempt's ID, whose outcome this page then shows.
 */

import { unwrap, type Schemas, isStale } from "@ikisci/sdk";
import { keepPreviousData, queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useRouterState, useSearch } from "@tanstack/react-router";
import { useEffect, useId, useState } from "react";

import { fieldErrors, iki, meQuery, problemOf, useApiMutation } from "../api";
import { useLiveDraft } from "../notebook-live";
import { apiRef, ENTITIES, recordSearch, type Entity } from "../entities";
import { useRevisioned, type IfMatch } from "../revisioned";
import { authenticationSummary } from "../signature-authentication";
import {
  Badge,
  Button,
  CheckboxField,
  ConfirmDialog,
  ProblemAlert,
  TextField,
  useMessages,
} from "../ui";
import { refreshFor } from "../refreshed-when";
import { SIGNATURE_STATUS } from "../status-words";

type SignCan = Schemas["SignCan"];
type Slot = Schemas["SignatureCan"];
type Signature = Schemas["SignatureOut"];
type Signing = Schemas["SigningOut"];

export const SIGNATURES = [...ENTITIES, "signatures"] as const;

export function signaturesQuery(ref: string, verify: boolean) {
  return queryOptions({
    queryKey: [...SIGNATURES, ref.toUpperCase(), verify],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/signatures", {
          params: { path: { ref }, query: { verify } },
          signal,
        }),
      ),
    // Checking them again keeps showing them meanwhile.
    placeholderData: keepPreviousData,
  });
}

export const mySigningQuery = queryOptions({
  queryKey: ["me", "signing"],
  queryFn: async ({ signal }) => unwrap(await iki.GET("/api/v1/me/signing", { signal })),
});

function signingQuery(id: string) {
  return queryOptions({
    queryKey: ["signings", id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/signings/{signing_id}", {
          params: { path: { signing_id: id } },
          signal,
        }),
      ),
    staleTime: Infinity,
  });
}

/** Leaves the app for the identity provider. A function of its own, for tests to replace. */
export const leave = {
  to(url: string): void {
    window.location.assign(url);
  },
};

export function EntitySignatures({
  entity,
  signing,
  summary,
}: {
  entity: Entity;
  signing?: string;
  summary: Schemas["SignaturesOut"];
}) {
  const id = useId();
  const ref = apiRef(entity);
  const [verify, setVerify] = useState(false);
  const listed = useQuery({ ...signaturesQuery(ref, true), enabled: verify });
  const { signatures, missing } = (verify ? listed.data : undefined) ?? summary;
  const wanted = entity.can.sign;
  const [chosen, setChosen] = useState<{ field: string; to: string; index: number } | null>(null);
  const [withdrawing, setWithdrawing] = useState<Signature | null>(null);
  const chosenChange = chosen
    ? wanted.find((change) => change.field === chosen.field && change.to === chosen.to)
    : undefined;
  const chosenSlot = chosenChange?.signatures.find((slot) => slot.index === chosen?.index);
  if (chosen && (!chosenChange || !chosenSlot)) setChosen(null);
  if (!signing && !wanted.length && !signatures.length && !missing.length) return null;
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        Signatures
      </h2>
      {signing ? <SigningResult entity={entity} signing={signing} /> : null}
      {wanted.length ? <CheckpointFirst entity={entity} to={wanted[0]?.to ?? ""} /> : null}
      {wanted.map((change) => (
        <Wanted
          key={`${change.field}:${change.to}`}
          change={change}
          onSign={(slot) => {
            setChosen({ field: change.field, to: change.to, index: slot.index });
          }}
        />
      ))}
      {missing.length ? (
        <div className="alert alert-error" role="alert">
          <p>
            {missing.length === 1 ? "A signature" : `${String(missing.length)} signatures`} this
            record was signed with {missing.length === 1 ? "is" : "are"} gone from the database:
            something outside Iki deleted {missing.length === 1 ? "it" : "them"}. Tell your Org
            Admin.
          </p>
        </div>
      ) : null}
      {signatures.length ? (
        <>
          <h3 className="section-title">Given</h3>
          <ul className="rows" aria-label="Signatures given">
            {signatures.map((s) => (
              <Given
                key={s.id}
                entity={entity}
                signature={s}
                onWithdraw={() => {
                  setWithdrawing(s);
                }}
              />
            ))}
          </ul>
          <div className="actions">
            <Button
              busy={verify && listed.isFetching}
              busyText="Checking…"
              onClick={() => {
                if (verify) void listed.refetch();
                else setVerify(true);
              }}
            >
              Check signatures
            </Button>
          </div>
        </>
      ) : null}
      {chosen && chosenChange && chosenSlot ? (
        <SignDialog
          entity={entity}
          change={chosenChange}
          slot={chosenSlot}
          onClose={() => {
            setChosen(null);
          }}
        />
      ) : null}
      {withdrawing ? (
        <WithdrawDialog
          entity={entity}
          signature={withdrawing}
          onClose={() => {
            setWithdrawing(null);
          }}
        />
      ) : null}
    </section>
  );
}

/**
 * A notebook entry being written on this page, with writing not in a revision yet (ADR
 * 0335): a signature is on a revision, so it waits for a checkpoint. This says so, and
 * takes the checkpoint here, rather than leaving the reason on each Sign button.
 */
function CheckpointFirst({ entity, to }: { entity: Entity; to: string }) {
  const { draft, state } = useLiveDraft(entity.id);
  const { say } = useMessages();
  if (!draft || (!state.pending && !state.dirty)) return null;
  return (
    <div className="alert alert-info nb-sign-first" role="note">
      <p>
        {state.dirty
          ? "Your latest typing isn’t saved yet."
          : "Your latest writing is autosaved but isn’t in a revision yet."}{" "}
        A signature is given on a revision, so checkpoint it first, then read the revision you sign.
      </p>
      <Button
        busy={state.checkpointing}
        busyText="Checkpointing…"
        onClick={() => {
          void draft.checkpoint(to === "submitted" ? "submit" : "sign").then((made) => {
            if (made) say(`Checkpointed ${entity.hrid}. Read the new revision, then sign.`);
          });
        }}
      >
        Checkpoint now
      </Button>
    </div>
  );
}

/** How many records, in projects whoever reads it can't open, beside those it names. */
export function unseenText(count: number): string {
  return count === 1
    ? "Iki also found 1 record in a project you can’t open."
    : `Iki also found ${String(count)} records in projects you can’t open.`;
}

/**
 * The records a state is set on (ADR 0333), such as the certificate of analysis a lot is
 * released on: each signature names each, at its revision. Each opens in a new tab, so
 * whoever signs can read it and come back to sign.
 */
function SignedOn({ change }: { change: SignCan }) {
  if (!change.evidence.length) return null;
  return (
    <dl className="signed-on">
      {change.evidence.map((each) => (
        <div key={each.name}>
          <dt>{each.label}</dt>
          <dd>
            {each.records.length ? (
              <ul>
                {each.records.map((r) => (
                  <li key={r.id}>
                    <Link to="/entities/$ref/" params={{ ref: r.hrid }} target="_blank">
                      {r.title.includes(r.hrid) ? r.title : `${r.hrid} · ${r.title}`}{" "}
                      <span className="visually-hidden">(opens in a new tab)</span>
                    </Link>{" "}
                    <span className="muted">
                      {r.type_label}, revision {r.revision}
                      {r.final === null ? "" : r.final ? ", final" : ", not final"}
                    </span>
                  </li>
                ))}
              </ul>
            ) : each.unseen ? null : (
              <span className="muted">None</span>
            )}
            {each.unseen ? <span className="muted">{unseenText(each.unseen)}</span> : null}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Wanted({ change, onSign }: { change: SignCan; onSign: (slot: Slot) => void }) {
  const id = useId();
  const count = change.signatures.length;
  return (
    <>
      <h3 className="section-title">
        {change.field_label}: {change.to_label}
      </h3>
      <p className="muted">
        It’s set to {change.to_label} once{" "}
        {count === 1 ? "this signature is" : `these ${String(count)} signatures are`} given, each by
        someone who signs in again, on this revision
        {change.evidence.length ? " and on the records below, as they are now" : ""}. A change to
        the record before then sets them aside.
      </p>
      <SignedOn change={change} />
      <ul className="rows" aria-label={`Signatures for ${change.to_label}`}>
        {change.signatures.map((slot) => {
          const why = `${id}-${String(slot.index)}-why`;
          return (
            <li key={slot.index} className="row">
              <div className="row-main">
                <span className="row-title">
                  {slot.label} <Badge muted>{slot.meaning_label}</Badge>
                </span>
                <span className="row-meta">
                  “{slot.statement}” · {slot.role_labels.join(" or ")}
                </span>
                {slot.given ? (
                  <span className="row-meta">{slot.given.manifestation}</span>
                ) : (
                  <span className="row-meta" id={why}>
                    {slot.lapsed ? `${slot.lapsed} ` : ""}
                    {slot.why_not ?? "Not given yet."}
                  </span>
                )}
              </div>
              {slot.given ? null : (
                <div className="row-actions">
                  <Button
                    variant="primary"
                    disabled={!slot.allowed}
                    describedBy={why}
                    label={`Sign: ${slot.label}`}
                    onClick={() => {
                      onSign(slot);
                    }}
                  >
                    Sign
                  </Button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </>
  );
}

function Given({
  entity,
  signature,
  onWithdraw,
}: {
  entity: Entity;
  signature: Signature;
  onWithdraw: () => void;
}) {
  const me = useQuery(meQuery).data;
  const checked = signature.verification;
  const mine = me?.id === signature.signer.id;
  return (
    <li className="row">
      <div className="row-main">
        <span className="row-title">
          {/* Its own page: how it was authenticated, in full, and its check. */}
          <Link
            to="/entities/$ref/signatures/$signatureId/"
            params={{ ref: entity.hrid, signatureId: signature.id }}
            search={recordSearch(entity)}
          >
            {signature.manifestation}
          </Link>
        </span>
        <span className="row-meta">
          {signature.label}: “{signature.statement}” · revision {signature.revision} ·{" "}
          {signature.change.field_label} {signature.change.from_label} to{" "}
          {signature.change.to_label}
          {signature.reason ? ` · Reason: ${signature.reason}` : ""}
        </span>
        <span className="row-meta">{authenticationSummary(signature.authentication)}.</span>
        {signature.evidence.map((each) => (
          <span key={each.name} className="row-meta">
            On its {each.label.toLowerCase()}:{" "}
            {each.records.length
              ? each.records.map((r, i) => (
                  <span key={r.hrid}>
                    {i ? ", " : ""}
                    {/* The revision it was signed on, as it was then (ADR 0189). */}
                    <Link
                      to="/entities/$ref/revisions/$number/"
                      params={{ ref: r.hrid, number: String(r.revision) }}
                    >
                      {r.hrid} revision {r.revision}
                    </Link>
                  </span>
                ))
              : each.unseen
                ? null
                : "none"}
            {each.unseen ? ` ${unseenText(each.unseen)}` : ""}
          </span>
        ))}
        <span className="row-meta">
          <Badge muted={signature.status !== "carried"}>{SIGNATURE_STATUS[signature.status]}</Badge>{" "}
          {signature.status_detail}
        </span>
        {checked ? (
          checked.valid ? (
            <span className="row-meta">
              <Badge>Verified</Badge> Its key, what it signed and the record’s history all check
              out.
            </span>
          ) : (
            <div className="alert alert-error" role="alert">
              <p>This signature doesn’t verify:</p>
              <ul>
                {checked.checks
                  .filter((c) => !c.ok)
                  .map((c) => (
                    <li key={c.name}>{c.detail}</li>
                  ))}
              </ul>
            </div>
          )
        ) : null}
      </div>
      {mine && signature.status === "pending" ? (
        <div className="row-actions">
          <Button
            variant="quiet"
            label={`Withdraw your signature: ${signature.label}`}
            onClick={onWithdraw}
          >
            Withdraw
          </Button>
        </div>
      ) : null}
    </li>
  );
}

function SignDialog({
  entity,
  change,
  slot,
  onClose,
}: {
  entity: Entity;
  change: SignCan;
  slot: Slot;
  onClose: () => void;
}) {
  // Whether it's their first signature, and so needs their agreement, comes after the
  // dialog opens: it can't be signed until it's known, so the agreement is shown first.
  const signing = useQuery(mySigningQuery);
  const mine = signing.data;
  // Back to this page: the server adds `?signing=` and the attempt's ID.
  const path = useRouterState({ select: (s) => s.location.pathname });
  const { project } = useSearch({ from: "/entities/$ref" });
  const here = project ? `${path}?project=${encodeURIComponent(project)}` : path;
  const [reason, setReason] = useState("");
  const [agreed, setAgreed] = useState(false);
  const [missing, setMissing] = useState<"" | "reason" | "agreement">("");
  const begin = useApiMutation(
    async ({ header, entry }: { header: IfMatch; entry: number | undefined }) =>
      unwrap(
        await iki.POST("/api/v1/entities/{ref}/signatures", {
          params: { path: { ref: entity.id }, header },
          body: {
            field: change.field,
            state: change.to,
            index: slot.index,
            reason: reason.trim(),
            acknowledge: agreed,
            return_to: here,
            ...(entry !== undefined ? { entry_revision: entry } : {}),
          },
        }),
      ),
  );
  // It signs the revision it was opened at, and its registry entry's: what the person
  // read. If either moves on, it says so and they review and sign again.
  const rev = useRevisioned(entity, {
    error: begin.error,
    refresh: ENTITIES,
    version: (e) => `${String(e.revision)}:${String(e.entry?.revision ?? "")}`,
    onCatchUp: () => {
      setReason("");
      setAgreed(false);
      setMissing("");
    },
  });
  const read = rev.read;
  const changed = rev.changed;
  const problem = begin.error && !isStale(begin.error) ? problemOf(begin.error) : undefined;
  const errors = fieldErrors(problem);
  const acknowledging = mine ? !mine.acknowledged : false;
  const reasonRequired = change.reason === "required" || (changed && change.reason === "optional");
  const reasonError =
    errors["reason"] ??
    (missing === "reason" ? "Say why: it’s signed with your signature." : undefined);
  return (
    <ConfirmDialog
      isOpen
      title={`Sign ${entity.hrid}: ${slot.label}`}
      confirmLabel="Sign in again to sign"
      confirmVariant="primary"
      confirmDisabled={mine === undefined || !slot.allowed}
      busy={begin.isPending || begin.isSuccess || rev.rereading}
      problem={
        problem && !errors["reason"]
          ? problem
          : signing.error
            ? problemOf(signing.error)
            : mine && !mine.can_sign && mine.why_not
              ? {
                  type: "about:blank",
                  title: "Can’t sign",
                  status: 403,
                  code: "cannot_sign",
                  detail: mine.why_not,
                }
              : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        if (reasonRequired && !reason.trim()) {
          setMissing("reason");
          return;
        }
        if (acknowledging && !agreed) {
          setMissing("agreement");
          return;
        }
        rev.submit((header) => {
          begin.mutate(
            { header, entry: read.entry?.revision },
            {
              onSuccess: (started) => {
                leave.to(started.sign_in_url);
              },
            },
          );
        });
      }}
    >
      {changed ? (
        <p role="status">
          {reasonRequired
            ? "The record changed. Review the current revision and enter your reason again."
            : "The record changed. Review the current revision before signing."}
        </p>
      ) : null}
      {!slot.allowed && slot.why_not ? <p role="alert">{slot.why_not}</p> : null}
      <p>
        You sign revision {read.revision} of {entity.hrid} as it is now, for setting its{" "}
        {change.field_label.toLowerCase()} to {change.to_label}
        {change.evidence.length ? ", on these records as they are now:" : "."}
      </p>
      <SignedOn change={change} />
      {read.entry ? <p>Shared registry facts at revision {read.entry.revision}.</p> : null}
      <blockquote className="statement">
        <p>
          <strong>{slot.meaning_label}.</strong> {slot.statement}
        </p>
      </blockquote>
      {change.reason ? (
        <TextField
          label="Reason"
          value={reason}
          onChange={(value) => {
            setReason(value);
            setMissing("");
          }}
          maxLength={2000}
          optional={!reasonRequired}
          multiline
          error={reasonError}
          help="Why you sign. It’s part of what you sign, and shown with it."
        />
      ) : null}
      {acknowledging && mine ? (
        <CheckboxField
          label="I agree"
          checked={agreed}
          onChange={(value) => {
            setAgreed(value);
            setMissing("");
          }}
          error={missing === "agreement" ? "Agree to this before your first signature." : undefined}
          announce
          help={mine.acknowledgment}
        />
      ) : null}
      <p className="muted">
        Next, {mine?.provider ?? "your identity provider"} asks you to sign in again.
        {mine?.requires_second_factor
          ? " Iki requires a second factor for this signature."
          : ""}{" "}
        That sign-in is your signature. It’s kept with your name, the date and time, what it means
        and how you signed in, and can’t be changed or taken off the record.
      </p>
    </ConfirmDialog>
  );
}

function WithdrawDialog({
  entity,
  signature,
  onClose,
}: {
  entity: Entity;
  signature: Signature;
  onClose: () => void;
}) {
  const [reason, setReason] = useState("");
  const { say } = useMessages();
  const withdraw = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/signatures/{signature_id}/withdrawal", {
        params: { path: { signature_id: signature.id } },
        body: { reason: reason.trim() },
      }),
    ),
  );
  return (
    <ConfirmDialog
      isOpen
      title={`Withdraw your signature on ${entity.hrid}?`}
      confirmLabel="Withdraw"
      confirmDisabled={!reason.trim()}
      busy={withdraw.isPending}
      problem={withdraw.error ? problemOf(withdraw.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        withdraw.mutate(undefined, {
          onSuccess: () => {
            onClose();
            say(`You withdrew your signature on ${entity.hrid}.`);
          },
        });
      }}
    >
      <p>
        It no longer counts toward setting it to {signature.change.to_label}. The signature stays on
        the record, marked withdrawn, with your reason.
      </p>
      <TextField
        label="Reason"
        value={reason}
        onChange={setReason}
        maxLength={2000}
        multiline
        help="Why, for the record."
      />
    </ConfirmDialog>
  );
}

/** What came of signing, once the identity provider sent the person back. */
function SigningResult({ entity, signing }: { entity: Entity; signing: string }) {
  const found = useQuery(signingQuery(signing));
  const navigate = useNavigate();
  const { project } = useSearch({ from: "/entities/$ref" });
  const client = useQueryClient();
  const done: Signing | undefined = found.data;
  // Signed, however soon the page saw it: the identity provider sent the person back to a
  // page that may have read the record before the signature was given.
  useEffect(() => {
    if (done?.status === "signed") refreshFor(client, "signing signed");
  }, [done?.status, client]);
  if (found.error) return <ProblemAlert problem={problemOf(found.error)} />;
  if (done?.record !== entity.id) return null;
  const dismiss = (
    <Button
      variant="quiet"
      onClick={() => {
        void navigate({
          to: "/entities/$ref/",
          params: { ref: entity.hrid },
          search: project ? { project } : {},
          replace: true,
        });
      }}
    >
      Dismiss
    </Button>
  );
  if (done.status === "signed") {
    return (
      <div className="alert alert-success" role="status">
        <p>
          You signed {done.hrid}.{" "}
          {done.set
            ? `Its ${done.field_label} is ${done.to_label} now.`
            : "Setting it waits for the other signatures."}
        </p>
        {dismiss}
      </div>
    );
  }
  return (
    <div className="alert alert-error" role="alert">
      <p>
        {done.status === "started"
          ? "Your signature wasn’t given: signing in again wasn’t finished."
          : `Your signature wasn’t given. ${done.message}`}
      </p>
      {dismiss}
    </div>
  );
}
