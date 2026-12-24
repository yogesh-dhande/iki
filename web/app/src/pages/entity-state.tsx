/**
 * A record's state fields (ADR 0125): each one's state, whether it locks the record, and a
 * control to set it to another, offering the states this person may set and saying why
 * not of the others.
 */

import { unwrap, type Schemas, isStale } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";

import { fieldErrors, iki, problemOf, useApiMutation } from "../api";
import { CalendarNote, judgesDates, RefusedOn } from "../calendar";
import {
  ENTITIES,
  editReturns,
  entityQuery,
  stateFields,
  stateLabel,
  unsentLabel,
  unsentState,
  type Entity,
  type EntityType,
  type FieldDef,
} from "../entities";
import {
  pinnedFlow,
  typeFlowQuery,
  versionedFlowName,
  type ReviewFlow,
  type TypeFlow,
} from "../flow";
import { FlowDiagram, useRoleLabels } from "../flow-diagram";
import { flowModel, nextFrom } from "../flow-model";
import {
  Badge,
  Button,
  buttonClass,
  ConfirmDialog,
  RadioField,
  TextField,
  useMessages,
} from "../ui";
import { listed } from "../requests";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";

type StateCan = Schemas["StateCan"];

/** The badges for a page's header: each state field's state, and that the record's locked. */
export function StateBadges({
  entity,
  type,
  drawn,
}: {
  entity: Entity;
  type: EntityType | undefined;
  /** Its pinned review flow, as its page read it. */
  drawn?: TypeFlow | null;
}) {
  const fields = useStateFields(entity, type, drawn).fields;
  if (!fields.length) return null;
  // A request's service states before it's sent (ADR 0132): one badge says so.
  const unsent = fields.filter((f) => unsentState(entity, f));
  return (
    <>
      {fields
        .filter((f) => !unsent.includes(f))
        .map((f) => (
          <span key={f.name}>
            {" "}
            <Badge>{stateLabel(f, stateOf(entity, f))}</Badge>
          </span>
        ))}
      {unsent.length ? (
        <>
          {" "}
          <Badge muted>{unsentLabel(entity)}</Badge>
        </>
      ) : null}
      {entity.locked ? (
        <>
          {" "}
          <Badge muted>Locked</Badge>
        </>
      ) : null}
    </>
  );
}

/** The state a record's state field is in, by name. */
function stateOf(entity: Entity, field: FieldDef): string {
  const value = entity.values[field.name];
  return typeof value === "string" ? value : "";
}

function either(words: string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} or ${words[words.length - 1] ?? ""}`;
}

function and(words: string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} and ${words[words.length - 1] ?? ""}`;
}

/** Why a locked record can't change: the fields whose states lock it, and the states that
 * would unlock each. */
export function lockedWhy(
  entity: Entity,
  type: EntityType | undefined,
  states: FieldDef[] = stateFields(type),
): string {
  const returns = editReturns(entity, type);
  if (entity.can.correct && returns.length) {
    return `Locked. Correcting a value will return ${listed(returns.map((r) => r.description))}. Each correction needs a reason.`;
  }
  const fields = states.filter((f) => entity.locked_by.includes(f.name));
  const held = fields.map((f) => `its ${f.label} is ${stateLabel(f, stateOf(entity, f))}`);
  const until = fields
    .map((f) => {
      const open = f.states.filter((s) => !s.locks && s.set_by.length).map((s) => s.label);
      return open.length ? `its ${f.label} is set to ${either(open)}` : "";
    })
    .filter(Boolean);
  const how = until.length ? `, until ${and(until)}` : "";
  return `Locked, as ${and(held)}: its other values can’t change, nor can it be archived${how}.`;
}

/** The review flow a reviewed record is pinned to (ADR 0306), or undefined for a record
 * that isn't reviewed, until it's read. `drawn` is its flow as its page read it, so the
 * page is drawn with it rather than moving when it arrives. */
export function usePinned(
  entity: Entity,
  type: EntityType | undefined,
  drawn?: TypeFlow | null,
): ReviewFlow | undefined {
  const procedure = entity.values["review_procedure"];
  const flow = entity.values["review_flow"];
  const pinned = typeof procedure === "string" && typeof flow === "string";
  const read = useQuery({
    ...typeFlowQuery(type?.name ?? "", {
      project: entity.owner_project?.id,
      procedure: pinned ? procedure : undefined,
      flow: pinned ? flow : undefined,
    }),
    enabled: pinned && Boolean(type),
    ...(pinned && drawn ? { initialData: drawn } : {}),
  });
  return pinnedFlow(read.data);
}

/** A record's state fields, its review field with its pinned flow's states and their
 * labels ("QA released" under Regulated QC), not the type's names ("released"). */
function useStateFields(
  entity: Entity,
  type: EntityType | undefined,
  drawn: TypeFlow | null | undefined,
) {
  const pinned = usePinned(entity, type, drawn);
  const fields = stateFields(type).map((f) =>
    pinned?.field?.name === f.name ? { ...f, states: pinned.field.states } : f,
  );
  return { pinned, fields };
}

export function EntityState({
  entity,
  type,
  drawn,
}: {
  entity: Entity;
  type: EntityType | undefined;
  /** Its pinned review flow, as its page read it. */
  drawn?: TypeFlow | null;
}) {
  const [chosen, setChosen] = useState<FieldDef | null>(null);
  // The state fields whose flow is open.
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const id = useId();
  const { pinned, fields } = useStateFields(entity, type, drawn);
  if (!fields.length) return null;
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        States
      </h2>
      {entity.locked ? <p className="muted">{lockedWhy(entity, type, fields)}</p> : null}
      <ul className="rows" aria-label="State fields">
        {fields.map((f) => {
          const current = f.states.find((s) => s.name === entity.values[f.name]);
          const options = entity.can.states[f.name] ?? [];
          const allowed = options.some((o) => o.allowed);
          const reasons = [...new Set(options.map((o) => o.why_not).filter(Boolean))];
          const why = `${id}-${f.name}-why`;
          if (unsentState(entity, f)) {
            // Nobody sets it until the request is sent (ADR 0132): its initial state's
            // description, such as "Sent, and waiting", isn't so yet.
            return (
              <li key={f.name} className="row">
                <div className="row-main">
                  <span className="row-title">{f.label}: Not sent yet</span>
                  <span className="row-meta">
                    The service sets it once it’s sent, starting from{" "}
                    {stateLabel(f, f.initial ?? stateOf(entity, f))}.
                  </span>
                </div>
              </li>
            );
          }
          return (
            <li key={f.name} className="row">
              <div className="row-main">
                <span className="row-title">
                  {f.label}: {current?.label ?? stateOf(entity, f)}
                  {current?.locks ? <span className="cell-meta">Locks it</span> : null}
                </span>
                {pinned?.field?.name === f.name ? (
                  <span className="row-meta">Reviewed under {versionedFlowName(pinned)}.</span>
                ) : null}
                <span className="row-meta" id={why}>
                  {current?.description ?? ""}
                  {!allowed && reasons.length ? ` ${reasons.join(" ")}` : ""}
                </span>
              </div>
              <div className="row-actions">
                <button
                  type="button"
                  className={buttonClass("quiet")}
                  aria-expanded={open.has(f.name)}
                  aria-controls={`${id}-${f.name}-flow`}
                  onClick={() => {
                    setOpen((was) => {
                      const now = new Set(was);
                      if (!now.delete(f.name)) now.add(f.name);
                      return now;
                    });
                  }}
                >
                  How it moves
                </button>
                <Button
                  disabled={!allowed}
                  describedBy={why}
                  onClick={() => {
                    setChosen(f);
                  }}
                >
                  {`Set ${f.label}`}
                </Button>
              </div>
              <div className="row-flow" id={`${id}-${f.name}-flow`} hidden={!open.has(f.name)}>
                {open.has(f.name) && type ? (
                  <RecordFlow
                    type={type.name}
                    field={f.name}
                    pinned={pinned?.field?.name === f.name ? pinned : undefined}
                    current={stateOf(entity, f)}
                    options={options}
                  />
                ) : null}
              </div>
            </li>
          );
        })}
      </ul>
      {judgesDates(type) ? <CalendarNote calendar={entity.calendar} /> : null}
      {chosen ? (
        <SetStateDialog
          entity={entity}
          field={chosen}
          options={entity.can.states[chosen.name] ?? []}
          onClose={() => {
            setChosen(null);
          }}
        />
      ) : null}
    </section>
  );
}

/** A record's place in its state field's flow (ADR 0199): the diagram, its state now and
 * the states the reader may move it to. */
function RecordFlow({
  type,
  field,
  pinned,
  current,
  options,
}: {
  type: string;
  field: string;
  /** A reviewed record's review field: the flow it's pinned to, drawn alone. */
  pinned: ReviewFlow | undefined;
  current: string;
  options: StateCan[];
}) {
  const declared = useQuery({ ...typeFlowQuery(type), enabled: !pinned }).data?.fields.find(
    (f) => f.name === field,
  );
  const flow = pinned?.field ?? declared;
  const roles = useRoleLabels();
  if (!flow) return null;
  const model = flowModel(flow, roles);
  const next = nextFrom(model, current);
  const yours = next.filter((n) => options.some((o) => o.name === n.name && o.allowed));
  return (
    <>
      <p className="row-meta">
        {yours.length
          ? `Next for you: ${either(yours.map((n) => n.label))}.`
          : next.length
            ? `It can move to ${either(next.map((n) => n.label))}, but not by you now.`
            : "It doesn’t move on from here."}
      </p>
      <FlowDiagram flow={flow} roles={roles} current={current} options={options} words="hidden" />
    </>
  );
}

function SetStateDialog({
  entity,
  field,
  options,
  onClose,
}: {
  entity: Entity;
  field: FieldDef;
  options: StateCan[];
  onClose: () => void;
}) {
  const [state, setState] = useState(options.find((o) => o.allowed)?.name ?? "");
  const [reason, setReason] = useState("");
  // Said before asking Iki, which would say the same.
  const [missing, setMissing] = useState(false);
  const { say } = useMessages();
  const client = useQueryClient();
  const target = options.find((o) => o.name === state);
  const set = useApiMutation(async (header: IfMatch) =>
    unwrap(
      await iki.POST("/api/v1/entities/{ref}/states/{field}", {
        params: { path: { ref: entity.id, field: field.name }, header },
        body: { state, reason: reason.trim() },
      }),
    ),
  );
  // From the revision the person opened it at, which they reviewed.
  const rev = useRevisioned(entity, { error: set.error, refresh: ENTITIES });
  const problem = set.error && !isStale(set.error) ? problemOf(set.error) : undefined;
  const errors = fieldErrors(problem);
  const reasonError =
    errors["reason"] ??
    (missing && target
      ? `Setting its ${field.label} to ${target.label} needs a reason: say why.`
      : undefined);
  // Iki may ask for a reason the transition doesn't, such as in a regulated project (ADR
  // 0392): then it's asked here too.
  const asks = target?.reason ?? (errors["reason"] !== undefined ? "required" : undefined);
  const from = stateLabel(field, stateOf(rev.read, field));
  return (
    <ConfirmDialog
      isOpen
      title={`Set ${field.label} of ${entity.hrid}`}
      confirmLabel={`Set ${field.label}`}
      confirmVariant="primary"
      busy={set.isPending || rev.rereading}
      problem={
        rev.changed
          ? changedProblem(
              "Someone changed it while this was open. The page now shows their change: check it, then try again.",
            )
          : problem && !errors["reason"]
            ? problem
            : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        if (asks === "required" && !reason.trim()) {
          setMissing(true);
          return;
        }
        rev.submit((header) => {
          set.mutate(header, {
            onSuccess: (saved) => {
              client.setQueryData(entityQuery(saved.hrid).queryKey, saved);
              onClose();
              const now = stateLabel(field, stateOf(saved, field) || state);
              say(`${saved.hrid}’s ${field.label} is ${now} now.`);
            },
          });
        });
      }}
    >
      {/* Under the refusal: the date and zone a date rule refused it on. */}
      {rev.changed ? null : <RefusedOn problem={problem} />}
      <p>
        It’s {from} now. The change is a revision of its own, with your name
        {asks ? " and your reason" : ""}.
      </p>
      <RadioField
        label="Set it to"
        value={state}
        onChange={(value) => {
          setState(value);
          setMissing(false);
        }}
        options={options.map((o) => ({
          value: o.name,
          label: o.label,
          disabled: !o.allowed,
          ...(o.why_not
            ? { description: o.why_not }
            : o.locks
              ? { description: "Locks it: its other values can’t change while it’s in it." }
              : {}),
        }))}
      />
      {asks ? (
        <TextField
          label="Reason"
          value={reason}
          onChange={(value) => {
            setReason(value);
            setMissing(false);
          }}
          maxLength={2000}
          optional={asks === "optional"}
          multiline
          error={reasonError}
          help="Why, for the record. It’s kept in its history."
        />
      ) : null}
    </ConfirmDialog>
  );
}
