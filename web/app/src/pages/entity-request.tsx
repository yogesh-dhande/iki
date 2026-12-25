/**
 * A request between projects on its page (ADR 0132): the project that asks and the service
 * it's sent to, who sent it and when, what it sent the service and the results that came
 * of it; and, until it's sent, sending it. A result's page says whose it is until it's
 * released.
 */

import { unwrap, isStale } from "@ikisci/sdk";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useDeferredValue, useId, useState } from "react";

import { iki, problemOf, projectQuery, seesProjectQuery, useApiMutation } from "../api";
import {
  ENTITIES,
  entityQuery,
  hasIdentity,
  inSentence,
  personName,
  stateLabel,
  typesQuery,
  type Entity,
  type EntityType,
  type Ref,
} from "../entities";
import {
  fieldLabels,
  notReady,
  servicesQuery,
  twoSidesQuery,
  type RequestSides,
  type Service,
  type TwoSides,
} from "../requests";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import { hasLines, requestLinesQuery } from "./request-lines";
import {
  Button,
  buttonClass,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RadioField,
  RelativeTime,
  TextField,
  useMessages,
} from "../ui";

interface ProjectRef {
  id: string;
  name: string;
  slug: string;
}

/** A project by name: a link, if the reader can open it. Each side of a request may not
 * see the other's project. */
function ProjectName({ project }: { project: ProjectRef | null }) {
  const visible = useQuery({ ...seesProjectQuery(project?.slug ?? ""), enabled: !!project }).data;
  if (!project) return <span className="muted">A project you can’t see</span>;
  if (!visible) return <>{project.name}</>;
  return (
    <Link to="/projects/$slug/" params={{ slug: project.slug }}>
      {project.name}
    </Link>
  );
}

interface Shown {
  hrid: string;
  title: string;
  type: string;
  archived: boolean;
}

/** A record, linked: its title and HRID. A registry entry's record opens in `project`, the
 * project whose record it is (ADR 0115). */
function RecordLink({
  record,
  project,
  types,
}: {
  record: Shown;
  project: string | undefined;
  /** Read once by a list of them, not by each: a request can send a thousand. */
  types: EntityType[] | undefined;
}) {
  const search = project && hasIdentity(types, record.type) ? { project } : {};
  return (
    <>
      <Link to="/entities/$ref/" params={{ ref: record.hrid }} search={search}>
        {record.title}
      </Link>
      {record.title !== record.hrid ? <span className="muted"> {record.hrid}</span> : null}
      {record.archived ? <span className="muted"> (archived)</span> : null}
    </>
  );
}

/** The records a request's `sends` fields name now, as far as the reader can read them. */
export function namedRecords(entity: Entity, sends: readonly string[]): Ref[] {
  const ids = sends.flatMap((name) => {
    const value = entity.values[name];
    const all: unknown[] = Array.isArray(value) ? value : [value];
    return all.filter((v): v is string => typeof v === "string");
  });
  return [...new Set(ids)].flatMap((id) => {
    const found = entity.refs[id];
    return found ? [found] : [];
  });
}

/** From how many records a list of them scrolls in a box of its own, 16rem high: what a
 * request sent can be a thousand samples, which would put its samples' table, below, out
 * of reach. Nine such records are taller than the box, so a list of nine or more fills it. */
const LONG = 9;

/** The space a list of records will take, kept while it's read: the box a long one scrolls
 * in, so nothing below moves as it comes, or the line that says it's being read. */
function Reading({ label, expected }: { label: string; expected: number }) {
  return expected >= LONG ? (
    <div className="record-scroll">
      <Loading label={label} />
    </div>
  ) : (
    <Loading label={label} />
  );
}

/** Records, each linked, in the project whose record each is. */
function RecordList({
  records,
  label,
  project,
  releases,
}: {
  records: readonly (Ref | TwoSides["sent"][number])[];
  label: string;
  /** For references, the project they're in: the request's. */
  project?: string | undefined;
  releases?: TwoSides["result_releases"] | undefined;
}) {
  const types = useQuery(typesQuery).data;
  const receipts = new Map(releases?.map((r) => [r.entity, r]));
  return (
    <ul
      className={records.length >= LONG ? "value-list record-scroll" : "value-list"}
      aria-label={label}
    >
      {records.map((r) => {
        const receipt = "id" in r ? receipts.get(r.id) : undefined;
        return (
          <li key={r.hrid}>
            <RecordLink
              record={r}
              project={"owner_project" in r ? r.owner_project?.slug : project}
              types={types}
            />
            {receipt ? (
              <Link className="row-meta" to="/entities/$ref/audit/" params={{ ref: r.hrid }}>
                {receipt.reviewed_revision != null
                  ? `Reviewed revision ${String(receipt.reviewed_revision)} · `
                  : ""}
                {receipt.signed_revision != null
                  ? `Signed revision ${String(receipt.signed_revision)} · `
                  : ""}
                Released at revision {receipt.released_revision}
              </Link>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

/** What a request is for, on each side: who fills in what. */
function about(type: EntityType, sides: RequestSides): string {
  const asker = sides.asking_project?.name ?? "The project that asks";
  const theirs = sides.service_fields.length ? fieldLabels(type, sides.service_fields) : "";
  if (!sides.service) {
    return theirs
      ? `${asker} asks a service for this. Once it’s sent, the service fills in ${theirs}; until then, no one can.`
      : `${asker} asks a service for this.`;
  }
  return theirs
    ? `${sides.service.name} fills in ${theirs}. ${asker}’s Editors change the rest.`
    : `${sides.service.name} works on it. ${asker}’s Editors change it.`;
}

export function EntityRequest({ entity, type }: { entity: Entity; type: EntityType }) {
  const id = useId();
  const sides = entity.request;
  const sent = sides?.submitted ?? false;
  // A request that sent material has its samples' lines below (request-lines.tsx), which the
  // person works through. What it sent can be a thousand records, read whole: it's read once
  // the first lines have come (or couldn't), so the two don't share the wire, in the space the
  // lines say it takes, so the table doesn't move as it comes.
  const lined = hasLines(type, entity);
  const lines = useInfiniteQuery({
    ...requestLinesQuery(entity.id),
    enabled: lined,
    select: (data) => Object.values(data.pages[0]?.counts ?? {}).reduce((a, b) => a + b, 0),
  });
  const both = useQuery({
    ...twoSidesQuery(entity.id),
    enabled: sent && (!lined || !lines.isPending),
  });
  // Drawn when there's time: a thousand links aren't to hold up a box checked as they come.
  const shown = useDeferredValue(both.data);
  if (!sides) return null;
  const sending = !sent && sides.yours.includes("asker") && !entity.archived;
  const named = namedRecords(entity, sides.sends);
  const here = entity.owner_project?.slug;
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        Request
      </h2>
      <p className="muted">{about(type, sides)}</p>
      <dl className="summary">
        <dt>Asked by</dt>
        <dd>
          <ProjectName project={sides.asking_project} />
        </dd>
        <dt>Sent to</dt>
        <dd>
          {sides.service ? (
            <ProjectName project={sides.service} />
          ) : (
            <span className="muted">{sides.submission_info.label}</span>
          )}
        </dd>
        {sent ? (
          <>
            <dt>Sent</dt>
            <dd>
              By {personName(sides.submitted_by)}
              {sides.submitted_at ? (
                <>
                  , <RelativeTime value={sides.submitted_at} />
                </>
              ) : null}
            </dd>
            <dt>What it sent</dt>
            <dd>
              {both.error ? (
                <ProblemAlert problem={problemOf(both.error)} />
              ) : !shown ? (
                <Reading label="Finding what it sent…" expected={lines.data ?? 0} />
              ) : shown.sent.length ? (
                <RecordList records={shown.sent} label="What it sent" />
              ) : (
                <span className="muted">No records</span>
              )}
            </dd>
            <dt>Results</dt>
            <dd>
              {!shown ? null : shown.results.length ? (
                <RecordList
                  records={shown.results}
                  label="Results"
                  releases={shown.result_releases}
                />
              ) : (
                <span className="muted">
                  {sides.yours.includes("service") ? "None yet" : "None released yet"}
                </span>
              )}
            </dd>
          </>
        ) : sides.sends.length ? (
          <>
            <dt>What it sends</dt>
            <dd>
              {named.length ? (
                <RecordList records={named} label="What it sends" project={here} />
              ) : (
                <span className="muted">
                  Nothing yet: name records in its {fieldLabels(type, sides.sends)}
                </span>
              )}
            </dd>
          </>
        ) : null}
      </dl>
      {sent && type.request?.receives && sides.yours.includes("service") ? (
        <div className="actions">
          <Link
            className={buttonClass("primary")}
            to="/storage/receive/$ref/"
            params={{ ref: entity.hrid }}
          >
            Receive what it sent
          </Link>
        </div>
      ) : null}
      {sending ? <Sending entity={entity} type={type} sides={sides} named={named} /> : null}
    </section>
  );
}

/** Sending it, for the asking project's Editors: unless no service takes it from them, or
 * their project keeps its records to itself. */
function Sending({
  entity,
  type,
  sides,
  named,
}: {
  entity: Entity;
  type: EntityType;
  sides: RequestSides;
  named: Ref[];
}) {
  const id = useId();
  const owner = sides.asking_project ?? entity.owner_project;
  const project = useQuery({ ...projectQuery(owner?.slug ?? ""), enabled: Boolean(owner) });
  const services = useQuery({
    ...servicesQuery(owner?.id ?? "", type.name),
    enabled: Boolean(owner),
  });
  const [open, setOpen] = useState(false);
  if (!owner) return null;
  if (services.error) return <ProblemAlert problem={problemOf(services.error)} />;
  // A service that can't take it yet is shown as such, never offered: sent, it's refused.
  const ready = services.data?.filter((s) => s.available) ?? [];
  const waiting = services.data?.filter((s) => !s.available) ?? [];
  const why =
    project.data && !project.data.allow_sharing
      ? `${owner.name} doesn’t allow sharing its entities outside it, so it can’t send requests. Its Admins can allow it in its settings.`
      : services.data && !services.data.length
        ? `No service takes ${inSentence(type.label_plural)} from ${owner.name} yet. A service’s Admins choose what it takes, in its settings.`
        : services.data && !ready.length
          ? waiting.map((s) => `${s.project.name} isn’t ready yet. ${notReady(s)}`).join(" ")
          : "";
  return (
    <>
      <div className="actions">
        <Button
          variant="primary"
          disabled={Boolean(why) || !services.data}
          describedBy={why ? `${id}-why` : undefined}
          onClick={() => {
            setOpen(true);
          }}
        >
          Send to a service…
        </Button>
      </div>
      {why ? (
        <p className="muted" id={`${id}-why`}>
          {why}
        </p>
      ) : null}
      {open && services.data ? (
        <SendDialog
          entity={entity}
          type={type}
          sides={sides}
          named={named}
          services={services.data}
          onClose={() => {
            setOpen(false);
          }}
        />
      ) : null}
    </>
  );
}

function SendDialog({
  entity,
  type,
  sides,
  named,
  services,
  onClose,
}: {
  entity: Entity;
  type: EntityType;
  sides: RequestSides;
  named: Ref[];
  services: Service[];
  onClose: () => void;
}) {
  const { say } = useMessages();
  const client = useQueryClient();
  const ready = services.filter((s) => s.available);
  const [chosen, setChosen] = useState(ready.length === 1 ? (ready[0]?.project.id ?? "") : "");
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const send = useApiMutation(async ({ service, header }: { service: string; header: IfMatch }) =>
    unwrap(
      await iki.POST("/api/v1/entities/{ref}/submit", {
        params: { path: { ref: entity.id }, header },
        body: { service, reason: reason.trim() },
      }),
    ),
  );
  const service = ready.find((s) => s.project.id === chosen);
  // What it sends is the revision the person opened this at, which they reviewed.
  const rev = useRevisioned(entity, { error: send.error, refresh: ENTITIES });
  return (
    <ConfirmDialog
      isOpen
      title={`Send ${entity.hrid} to a service`}
      confirmLabel={service ? `Send to ${service.project.name}` : "Send"}
      confirmVariant="primary"
      busy={send.isPending || rev.rereading}
      problem={
        rev.changed
          ? changedProblem(
              "Someone changed it while this was open. The page now shows their change: check it, then send it again.",
            )
          : send.error && !isStale(send.error)
            ? problemOf(send.error)
            : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        if (!service) {
          setMissing(true);
          return;
        }
        rev.submit((header) => {
          send.mutate(
            { service: service.project.id, header },
            {
              onSuccess: (saved) => {
                client.setQueryData(entityQuery(saved.hrid).queryKey, saved);
                onClose();
                say(`Sent ${saved.hrid} to ${service.project.name}.`);
              },
            },
          );
        });
      }}
    >
      <RadioField
        label="Service"
        value={chosen}
        onChange={(value) => {
          setChosen(value);
          setMissing(false);
        }}
        options={services.map((s) => {
          const about = s.available
            ? s.description
            : `not ready yet. ${notReady(s)}${s.description ? ` ${s.description}` : ""}`;
          return {
            value: s.project.id,
            label: s.project.name,
            disabled: !s.available,
            ...(about ? { description: about } : {}),
          };
        })}
        error={missing ? "Choose the service to send it to." : undefined}
      />
      <p>
        {service?.project.name ?? "The service"} reads this {inSentence(type.label)}
        {sides.sends.length
          ? ` and the records its ${fieldLabels(type, sides.sends)} name, now or later`
          : ""}
        : nothing else of {sides.asking_project?.name ?? "this project"}’s.
      </p>
      {named.length ? (
        <>
          <p>It sends these with it now:</p>
          <RecordList records={named} label="Sent with it" project={entity.owner_project?.slug} />
        </>
      ) : null}
      <p>
        It can’t be taken back: once it’s sent, it stays with{" "}
        {service?.project.name ?? "the service"}, and can’t go to another.
      </p>
      <TextField
        label="Reason"
        value={reason}
        onChange={setReason}
        maxLength={2000}
        optional
        multiline
        help="Why, for the record."
      />
    </ConfirmDialog>
  );
}

/** A request's result (ADR 0132): the service's until it releases it to the project that
 * asked, where it then stays. */
export function ResultNote({ entity, type }: { entity: Entity; type: EntityType }) {
  const types = useQuery(typesQuery).data;
  const spec = type.result;
  if (!spec) return null;
  const of = entity.values[spec.of];
  const request = typeof of === "string" ? entity.refs[of] : undefined;
  const field = type.fields.find((f) => f.name === spec.released_field);
  const state = entity.values[spec.released_field];
  const released = typeof state === "string" && spec.released_states.includes(state);
  const states = spec.released_states.map((s) => (field ? stateLabel(field, s) : s));
  const service = entity.owner_project?.name ?? "the service";
  return (
    <div className="alert alert-info" role="note">
      <p>
        A result of{" "}
        {request ? (
          <RecordLink record={request} project={undefined} types={types} />
        ) : (
          "a request you can’t read"
        )}
        .{" "}
        {released
          ? "It’s released to the project that asked for it, where it stays."
          : `It’s ${service}’s until its ${field?.label ?? spec.released_field} is ${states.join(" or ")}: then the project that asked for it reads it too.`}
      </p>
    </div>
  );
}
