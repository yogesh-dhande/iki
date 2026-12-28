/**
 * One electronic signature on a record, on a page of its own (ADR 0126): what a QA
 * reviewer opens to check it. It shows the signature as people read it (§11.50), how its
 * signer was authenticated when they signed in again (ADR 0124), what it signed, and
 * checks it again on request (§11.70), with whether the record's current values match its
 * latest revision (ADR 0025), said apart. Nothing on it can be changed.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions, useQuery } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";
import { useId, useState } from "react";

import { iki, problemOf } from "../api";
import { DatesUsed } from "../calendar";
import { recordSearch, type Entity, type EntityType } from "../entities";
import { usePageTitle } from "../layout";
import { TopBar } from "../page-top";
import {
  ASSURANCE_LABEL,
  authenticationDetail,
  authenticationSummary,
  contextClaim,
  PROTOCOL_LABEL,
} from "../signature-authentication";
import { Badge, Button, buttonClass, Loading, PageTitle, ProblemAlert } from "../ui";
import { useEntity } from "./entity-header";
import { SIGNATURE_STATUS } from "../status-words";
import { CurrentCheck, unseenText } from "./entity-signatures";
import { NotFound } from "./errors";
import { UtcTime } from "./revision-text";

type Signature = Schemas["SignatureOut"];

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function signatureQuery(id: string) {
  return queryOptions({
    queryKey: ["signatures", id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/signatures/{signature_id}", {
          params: { path: { signature_id: id } },
          signal,
        }),
      ),
  });
}

/** The signature at `/entities/$ref/signatures/$signatureId/`. */
export function SignaturePage() {
  const { entity, type } = useEntity();
  const { signatureId } = useParams({ from: "/entities/$ref/signatures/$signatureId" });
  if (!UUID.test(signatureId)) return <NotFound />;
  return <SignatureOn entity={entity} type={type} id={signatureId} />;
}

function SignatureOn({
  entity,
  type,
  id,
}: {
  entity: Entity;
  type: EntityType | undefined;
  id: string;
}) {
  const found = useQuery(signatureQuery(id));
  const signature = found.data;
  const name = signature ? `${signature.label} signature` : "Signature";
  const title = `${name} on ${entity.hrid}`;
  usePageTitle(title);
  // Another record's signature isn't this record's, whatever its address says.
  if (signature && signature.entity !== entity.id) return <NotFound />;
  const search = recordSearch(entity);
  return (
    <>
      <TopBar
        crumbs={[
          <Link to="/entities/">Entities</Link>,
          <Link to="/entities/types/$/" params={{ _splat: entity.type }} search={{}}>
            {type?.label_plural ?? type?.label ?? entity.type}
          </Link>,
          <Link to="/entities/$ref/" params={{ ref: entity.hrid }} search={search}>
            {entity.hrid}
          </Link>,
          name,
        ]}
      />
      <div className="record-heading">
        <div className="record-title">
          <PageTitle>{title}</PageTitle>
        </div>
        {signature ? <p className="record-meta">{signature.manifestation}</p> : null}
      </div>
      {found.error ? <ProblemAlert problem={problemOf(found.error)} /> : null}
      {found.isPending ? <Loading label="Loading the signature…" /> : null}
      {signature ? <SignatureBody entity={entity} signature={signature} /> : null}
    </>
  );
}

function SignatureBody({ entity, signature }: { entity: Entity; signature: Signature }) {
  const ids = useId();
  const auth = signature.authentication;
  const methods = auth.methods;
  return (
    <>
      <section className="card" aria-labelledby={`${ids}-auth`}>
        <h2 className="section-title" id={`${ids}-auth`}>
          How it was authenticated
        </h2>
        <p>
          <strong>{authenticationSummary(auth)}.</strong>
        </p>
        <p className="muted">{authenticationDetail(auth, signature.signer_name)}</p>
        <dl className="summary">
          <dt>Check Iki made</dt>
          <dd>{auth.assurance ? ASSURANCE_LABEL[auth.assurance] : "Not recorded"}</dd>
          <dt>Signed in again</dt>
          <dd>
            <UtcTime value={auth.authenticated_at} seconds />
          </dd>
          <dt>Identity provider</dt>
          <dd>
            {PROTOCOL_LABEL[auth.protocol]} · <code>{auth.issuer}</code>
          </dd>
          <dt>Account at the provider</dt>
          <dd>
            <code>{auth.subject}</code>
          </dd>
          <dt>Authentication context ({contextClaim(auth)})</dt>
          <dd>{auth.context ? <code>{auth.context}</code> : "None reported"}</dd>
          {auth.protocol === "oidc" ? (
            <>
              <dt>Authentication methods (amr)</dt>
              <dd>
                {methods.length
                  ? methods.map((m, i) => (
                      <span key={m}>
                        {i ? ", " : ""}
                        <code>{m}</code>
                      </span>
                    ))
                  : "None reported"}
              </dd>
            </>
          ) : null}
        </dl>
      </section>
      <section className="card" aria-labelledby={`${ids}-what`}>
        <h2 className="section-title" id={`${ids}-what`}>
          What it signed
        </h2>
        <blockquote className="statement">
          <p>
            <strong>{signature.meaning_label}.</strong> {signature.statement}
          </p>
        </blockquote>
        <dl className="summary">
          <dt>Signer</dt>
          <dd>
            {signature.signer_name} ({signature.signer_email})
          </dd>
          <dt>Signed</dt>
          <dd>
            <UtcTime value={signature.signed_at} seconds />
          </dd>
          <dt>Revision</dt>
          <dd>
            {/* The revision it signs, as it was then (ADR 0189). */}
            <Link
              to="/entities/$ref/revisions/$number/"
              params={{ ref: entity.hrid, number: String(signature.revision) }}
              search={recordSearch(entity)}
            >
              {signature.hrid} revision {signature.revision}
            </Link>
            {signature.entry_revision === null
              ? null
              : `, with registry entry revision ${String(signature.entry_revision)}`}
          </dd>
          <dt>For</dt>
          <dd>
            Setting {signature.change.field_label.toLowerCase()} from {signature.change.from_label}{" "}
            to {signature.change.to_label}, signature {signature.index + 1} of {signature.of}
          </dd>
          <dt>Reason</dt>
          <dd>{signature.reason ? `“${signature.reason}”` : "None given"}</dd>
          {signature.evidence.map((each) => (
            <SignedOn key={each.name} each={each} />
          ))}
          {signature.date_rules?.length ? (
            <>
              <dt>Date used for this decision</dt>
              <dd>
                <DatesUsed rules={signature.date_rules} withRules />
              </dd>
            </>
          ) : null}
          <dt>Where it stands</dt>
          <dd>
            <Badge muted={signature.status !== "carried"}>
              {SIGNATURE_STATUS[signature.status]}
            </Badge>{" "}
            {signature.status_detail}
          </dd>
        </dl>
      </section>
      <Check signature={signature} />
    </>
  );
}

/** The records it was given on (ADR 0333), each at the revision it names. */
function SignedOn({ each }: { each: Schemas["SignedOnOut"] }) {
  return (
    <>
      <dt>On its {each.label.toLowerCase()}</dt>
      <dd>
        {each.entities.length
          ? each.entities.map((r, i) => (
              <span key={r.hrid}>
                {i ? ", " : ""}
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
            : "None"}
        {each.unseen ? ` ${unseenText(each.unseen)}` : null}
      </dd>
    </>
  );
}

/** Checks it again, now, from the database: its key, what it signed and the history; and,
 * as a result of its own, whether the record's current values match its latest revision. */
function Check({ signature }: { signature: Signature }) {
  const ids = useId();
  const [asked, setAsked] = useState(false);
  const checked = useQuery({
    queryKey: ["signatures", signature.id, "verification"],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/signatures/{signature_id}/verification", {
          params: { path: { signature_id: signature.id } },
          signal,
        }),
      ),
    enabled: asked,
    staleTime: 0,
  });
  const result = checked.data;
  return (
    <section className="card" aria-labelledby={`${ids}-check`}>
      <h2 className="section-title" id={`${ids}-check`}>
        Check it
      </h2>
      <p className="muted">
        Signed on {signature.deployment} with its key <code>{signature.key}</code>. Checking it
        again reads it from the database now: anything changed outside Iki, even in SQL, fails a
        check. It also checks the record’s current values against its latest revision.
      </p>
      {checked.error ? <ProblemAlert problem={problemOf(checked.error)} /> : null}
      {result && !checked.isError ? (
        result.valid ? (
          <p role="status">
            <Badge>Verified</Badge> Its key, what it signed and the record’s history all check out.
          </p>
        ) : (
          <div className="alert alert-error" role="alert">
            <p>This signature doesn’t verify:</p>
            <ul>
              {result.checks
                .filter((c) => !c.ok)
                .map((c) => (
                  <li key={c.name}>{c.detail}</li>
                ))}
            </ul>
          </div>
        )
      ) : null}
      {result?.current && !checked.isError ? <CurrentCheck current={result.current} /> : null}
      <div className="actions">
        <Button
          busy={asked && checked.isFetching}
          busyText="Checking…"
          onClick={() => {
            if (asked) void checked.refetch();
            else setAsked(true);
          }}
        >
          Check this signature
        </Button>
        <a className={buttonClass()} href={`/api/v1/signatures/${signature.id}`}>
          Signature as JSON
        </a>
      </div>
    </section>
  );
}
