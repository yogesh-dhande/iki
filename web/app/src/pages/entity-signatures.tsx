/**
 * A record's electronic signatures under 21 CFR Part 11 (ADR 0126): the states that need
 * them, each signature given or whether this person may give it, and every signature as
 * people read it (§11.50), checked again on request (§11.70). The same check says whether the
 * record's current values match its latest revision (ADR 0025), signed or not.
 *
 * Signing sends the person to their identity provider to sign in again, both components
 * of their sign-in (§11.200); it answers to the server, which sends them back here with
 * `?signing=` and the attempt's ID, whose outcome this page then shows.
 */

import { unwrap, type Schemas, isStale } from "@ikisci/sdk";
import { keepPreviousData, queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useRouterState, useSearch } from "@tanstack/react-router";
import { useEffect, useId, useRef, useState } from "react";

import { fieldErrors, iki, meQuery, problemOf, useApiMutation } from "../api";
import { notSavedYet } from "../notebook";
import { useHeldBlocks, useLiveDraft } from "../notebook-live";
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
import { useSteady } from "../steady";
import {
  assignReviewer,
  planStage,
  stageSummary,
  startingDraft,
  type AssignmentIn,
  type ReviewAssignments,
  type ReviewStage,
  type StageDraft,
  type StageErrors,
} from "../review-assignments";
import { SIGNATURE_STATUS } from "../status-words";
import { StageEditor } from "./entity-reviewers";

type CurrentCheckOut = Schemas["CurrentCheckOut"];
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
  reviews = null,
}: {
  entity: Entity;
  signing?: string;
  summary: Schemas["SignaturesOut"];
  /** Who reviews each stage of its pinned review procedure, if it has one. */
  reviews?: ReviewAssignments | null;
}) {
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const hash = useRouterState({ select: (s) => s.location.hash });
  // Opened from a reviewer's inbox (#signatures): straight to the review, once the page
  // has put focus on its title.
  useEffect(() => {
    if (hash !== "signatures") return;
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        heading.current?.focus();
        heading.current?.scrollIntoView({ block: "start" });
      });
    });
    return () => {
      cancelAnimationFrame(frame);
    };
  }, [hash]);
  const ref = apiRef(entity);
  const [verify, setVerify] = useState(false);
  const listed = useQuery({ ...signaturesQuery(ref, true), enabled: verify });
  // A check that failed shows no earlier result, for the record or any signature.
  const checked = verify && !listed.isError ? listed.data : undefined;
  const { signatures, missing } = checked ?? summary;
  const current = checked?.current;
  // Read again as the record changes (a result table's records submitted, say), above the
  // entry's document: as it was while a press is on (steady.ts).
  const wanted = shownChanges(useSteady(entity.can.sign));
  const [chosen, setChosen] = useState<{ field: string; to: string; index: number } | null>(null);
  const [withdrawing, setWithdrawing] = useState<Signature | null>(null);
  const chosenChange = chosen
    ? wanted.find((change) => change.field === chosen.field && change.to === chosen.to)
    : undefined;
  const chosenSlot = chosenChange?.signatures.find((slot) => slot.index === chosen?.index);
  if (chosen && (!chosenChange || !chosenSlot)) setChosen(null);
  const unsigned = !wanted.length && !signatures.length && !missing.length;
  // Blocks the entry's editor on this page can't save yet: no revision has them.
  const held = useHeldBlocks(entity.id);
  return (
    <section className="card" id="signatures" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`} ref={heading} tabIndex={-1}>
        Signatures
      </h2>
      {signing ? <SigningResult entity={entity} signing={signing} /> : null}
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
      {verify && listed.error ? <ProblemAlert problem={problemOf(listed.error)} /> : null}
      {current ? <CurrentCheck current={current} /> : null}
      {/* The decisions made so far, then what's to sign next. */}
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
        </>
      ) : null}
      {wanted.length ? (
        <CheckpointFirst entity={entity} to={wanted[0]?.to ?? ""} held={held} />
      ) : null}
      {wanted.map((change) => (
        <Wanted
          key={`${change.field}:${change.to}`}
          change={change}
          held={held}
          stage={
            reviews?.field === change.field
              ? reviews.stages.find((s) => s.id === change.to)
              : undefined
          }
          onSign={(slot) => {
            setChosen({ field: change.field, to: change.to, index: slot.index });
          }}
        />
      ))}
      {unsigned ? <p className="muted">No signatures on this record.</p> : null}
      <div className="actions">
        <Button
          busy={verify && listed.isFetching}
          busyText="Checking…"
          onClick={() => {
            if (verify) void listed.refetch();
            else setVerify(true);
          }}
        >
          {signatures.length ? "Check record and signatures" : "Check record"}
        </Button>
      </div>
      {chosen && chosenChange && chosenSlot ? (
        <SignDialog
          entity={entity}
          change={chosenChange}
          slot={chosenSlot}
          reviews={
            chosenSlot.meaning === "authorship" && reviews?.field === chosenChange.field
              ? reviews
              : null
          }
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
 * The signed changes this person is shown: a reversal of a signed decision only where they
 * may give one of its signatures, or one is given. Whoever can't reverse it has nothing to
 * do there, and a reversal no one can make (back to a first state nothing returns to) isn't
 * offered as if it were a step.
 */
export function shownChanges(changes: readonly SignCan[]): SignCan[] {
  return changes.filter(
    (change) => !change.reversal || change.signatures.some((slot) => slot.allowed || slot.given),
  );
}

/** The revisions a check of current values compared them with: the record's, and its
 * registry entry's when it has one. */
function checkedRevisions(current: CurrentCheckOut): string {
  const record = `revision ${String(current.revision)}`;
  return current.entry_revision === null
    ? record
    : `${record} and registry entry revision ${String(current.entry_revision)}`;
}

/**
 * Whether the record's current values match its latest revision (ADR 0025): a result of its
 * own, said once, apart from whether each signature still holds the revision it signed. A
 * record whose type isn't installed can't be checked: that's said as it is, neither a match
 * nor a mismatch.
 */
export function CurrentCheck({ current }: { current: CurrentCheckOut }) {
  if (current.ok === null) {
    return (
      <div className="alert alert-warning" role="status">
        <p>{current.detail ?? "Iki can’t check this record’s current values."}</p>
      </div>
    );
  }
  const revisions = checkedRevisions(current);
  return current.ok ? (
    <p role="status">
      <Badge>Verified</Badge> This record’s current values match {revisions}.
    </p>
  ) : (
    <div className="alert alert-error" role="alert">
      <p>This record’s current values don’t match {revisions}. Ask an Auditor to review it.</p>
    </div>
  );
}

/**
 * A notebook entry being written on this page (ADR 0335): a signature is on a revision that
 * pins the records, tables and files it shows, so writing not in a revision yet, or records
 * not pinned yet, wait for a signing checkpoint. This says which, and takes the checkpoint
 * here, rather than leaving the reason on each Sign button. Iki says when one is needed with
 * nothing new written, as after the editor's own checkpoint, which doesn't pin.
 *
 * It's shown for as long as the entry's editor is on the page, saying which revision is
 * signed when nothing waits, and keeps room for each thing it says: so typing, a save
 * answering or a checkpoint never moves the Sign buttons and the document below it. While a
 * block can't be saved yet it names it, and waits till it's put right: a revision has only
 * what's saved.
 */
function CheckpointFirst({
  entity,
  to,
  held,
}: {
  entity: Entity;
  to: string;
  /** The blocks the editor can't save yet, by name. */
  held: readonly string[];
}) {
  const live = useLiveDraft(entity.id);
  const { say } = useMessages();
  // It comes as the editor does, after the card: between presses, never under one.
  const draft = useSteady(live.draft);
  const { state } = live;
  if (!draft) return null;
  const now: Waiting | null = !state.loaded
    ? null
    : held.length
      ? "held"
      : state.dirty
        ? "typing"
        : state.pending
          ? "writing"
          : state.signingCheckpoint
            ? "pins"
            : "nothing";
  const needed = now !== null && now !== "nothing" && now !== "held";
  const them = held.length === 1 ? "it" : "them";
  const turn = (which: Waiting) =>
    now === which ? {} : { className: "nb-turn-off", "aria-hidden": true as const };
  return (
    // Its room is kept while the editor reads the draft, with nothing in it to read yet.
    <div
      className={`alert alert-info nb-sign-first${now ? "" : " nb-sign-reading"}`}
      role="note"
      aria-hidden={now ? undefined : true}
    >
      <p className="nb-turns">
        <span {...turn("typing")}>Your latest typing isn’t saved yet. {ON_A_REVISION}</span>
        <span {...turn("writing")}>
          Your latest writing is autosaved but isn’t in a revision yet. {ON_A_REVISION}
        </span>
        <span {...turn("pins")}>
          A signature covers the exact revisions of the records, tables and files this entry shows.
          Checkpoint now to pin them, then read the revision you sign.
        </span>
        <span {...turn("nothing")}>
          You sign revision {String(state.revision)}, which has everything written here.
        </span>
        {now === "held" ? (
          <span>
            {notSavedYet(held)} Revision {String(state.revision)} has only what’s saved. Put {them}{" "}
            right, then checkpoint and read the revision you sign.
          </span>
        ) : null}
      </p>
      <Button
        busy={state.checkpointing}
        busyText="Checkpointing…"
        disabled={!needed}
        {...(needed
          ? {}
          : {
              label:
                now === "held"
                  ? "Checkpoint now: put right what isn’t saved first"
                  : "Checkpoint now: nothing new to checkpoint",
            })}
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

/** What a signature on a notebook entry waits for, if anything: `held` is a block the
 * editor can't save yet. */
type Waiting = "typing" | "writing" | "pins" | "held" | "nothing";

const ON_A_REVISION =
  "A signature is given on a revision, so checkpoint it first, then read the revision you sign.";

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
            {each.entities.length ? (
              <ul>
                {each.entities.map((r) => (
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

function Wanted({
  change,
  stage,
  held,
  onSign,
}: {
  change: SignCan;
  /** Blocks the entry's editor on this page can't save yet, by name: signing waits. */
  held: readonly string[];
  /** The review stage it decides, and who's named for it, if it's one. */
  stage: ReviewStage | undefined;
  onSign: (slot: Slot) => void;
}) {
  const id = useId();
  const me = useQuery(meQuery).data;
  const count = change.signatures.length;
  const named = stage?.assignment;
  const summary = stage ? stageSummary(stage) : undefined;
  return (
    <>
      <h3 className="section-title">
        {change.field_label}: {change.to_label}
      </h3>
      {summary?.flag ? (
        <p className="muted">{summary.flag}</p>
      ) : named && named.status !== "completed" ? (
        <p className="muted">
          {named.assignee.id === me?.id
            ? "You’re named to review it"
            : `${named.assignee.name} is named to review it`}
          {summary?.due ? `, due ${summary.due.text}` : ""}.
          {summary?.due?.overdue ? (
            <>
              {" "}
              <Badge>Overdue</Badge>
            </>
          ) : null}
        </p>
      ) : null}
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
                    {slot.why_not ??
                      (held.length ? `Not given yet. ${notSavedYet(held)}` : "Not given yet.")}
                  </span>
                )}
              </div>
              {slot.given ? null : (
                <div className="row-actions">
                  <Button
                    variant="primary"
                    disabled={!slot.allowed || held.length > 0}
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
            {each.entities.length
              ? each.entities.map((r, i) => (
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
  reviews,
  onClose,
}: {
  entity: Entity;
  change: SignCan;
  slot: Slot;
  /** Submitting it for review: who reviews each stage, named as it's signed. */
  reviews: ReviewAssignments | null;
  onClose: () => void;
}) {
  const dialogId = useId();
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
  // The stages its author names someone for as they submit it, each as it's kept so far.
  const assignable = reviews?.stages.filter((s) => s.can_assign) ?? [];
  const [drafts, setDrafts] = useState<Record<string, StageDraft>>(() =>
    Object.fromEntries(assignable.map((s) => [s.id, startingDraft(s)])),
  );
  const [stageErrors, setStageErrors] = useState<Record<string, StageErrors>>({});
  // The stage being named, for its error if naming someone for it fails.
  const [naming, setNaming] = useState<string | null>(null);
  const route = useApiMutation(
    async ({
      header,
      sends,
    }: {
      header: IfMatch;
      sends: { stage: string; body: AssignmentIn }[];
    }) => {
      for (const { stage, body } of sends) {
        setNaming(stage);
        await assignReviewer(entity.id, stage, header, body);
      }
    },
  );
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
  const routeProblem = route.error ? problemOf(route.error) : undefined;
  const routeStage = assignable.find((s) => s.id === naming);
  // A refusal of the person or the reason named is the stage's own; anything else is said
  // over the dialog, naming the stage.
  const routeErrors: Record<string, StageErrors> =
    routeProblem && routeStage
      ? routeProblem.code === "reviewer_ineligible"
        ? { [routeStage.id]: { assignee: routeProblem.detail } }
        : fieldErrors(routeProblem)["reason"]
          ? { [routeStage.id]: { reason: fieldErrors(routeProblem)["reason"] ?? "" } }
          : {}
      : {};
  const problem =
    begin.error && !isStale(begin.error)
      ? problemOf(begin.error)
      : routeProblem && !Object.keys(routeErrors).length
        ? {
            ...routeProblem,
            detail: `${routeStage ? `${routeStage.label}: ` : ""}${routeProblem.detail}`,
          }
        : undefined;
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
      busy={route.isPending || begin.isPending || begin.isSuccess || rev.rereading}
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
        // Everything still to do is said at once, not one thing per try.
        const reasonMissing = reasonRequired && !reason.trim();
        const agreementMissing = acknowledging && !agreed;
        setMissing(reasonMissing ? "reason" : agreementMissing ? "agreement" : "");
        const plans = assignable.map((s) => ({
          stage: s,
          plan: planStage(s, drafts[s.id] ?? startingDraft(s)),
        }));
        const wrong = Object.fromEntries(
          plans
            .filter((p) => Object.keys(p.plan.errors).length)
            .map((p) => [p.stage.id, p.plan.errors]),
        );
        setStageErrors(wrong);
        if (reasonMissing || agreementMissing || Object.keys(wrong).length) return;
        const sends = plans.flatMap((p) =>
          p.plan.send ? [{ stage: p.stage.id, body: p.plan.send }] : [],
        );
        rev.submit((header, now) => {
          const sign = () => {
            begin.mutate(
              { header, entry: now.entry?.revision },
              {
                onSuccess: (started) => {
                  leave.to(started.sign_in_url);
                },
              },
            );
          };
          // Whoever's named is saved first: if that's refused, nothing is signed.
          if (sends.length) route.mutate({ header, sends }, { onSuccess: sign });
          else sign();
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
      {reviews && assignable.length ? (
        <section className="review-route" aria-labelledby={`${dialogId}-reviewers`}>
          <h3 className="section-title" id={`${dialogId}-reviewers`}>
            Who reviews it
          </h3>
          <p className="muted">
            Name someone for each stage. It reaches their inbox when it gets to their stage. Left
            empty, anyone who can review it may sign, but it’s in nobody’s inbox.
          </p>
          {assignable.map((s) => (
            <StageEditor
              key={s.id}
              entity={entity}
              stage={s}
              legend={s.label}
              draft={drafts[s.id] ?? startingDraft(s)}
              errors={{ ...stageErrors[s.id], ...routeErrors[s.id] }}
              onChange={(next) => {
                setDrafts((was) => ({ ...was, [s.id]: next }));
                setStageErrors((was) =>
                  Object.fromEntries(Object.entries(was).filter(([stage]) => stage !== s.id)),
                );
                route.reset();
              }}
            />
          ))}
        </section>
      ) : null}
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
  if (done?.entity !== entity.id) return null;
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
