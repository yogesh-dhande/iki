/**
 * Creating and editing entities, with forms built from each type's fields.
 *
 * - A new entity's form starts from its fields' defaults. A type with an
 *   identity registers it in the project's registry (ADR 0115): the form
 *   lands on the project's record and says whether that made a new registry
 *   entry, gave the project its own record of one there already, or opened
 *   the record the project had.
 * - An edit can't change a registry entry's values once they're set: its
 *   identity, what's derived from it, and its facts, which only the
 *   registry's registrars change.
 * - An edit sends only the fields that changed, with the revision it
 *   started from (If-Match). If someone else saved in between, nothing is
 *   overwritten: their values come in for the fields this person didn't
 *   touch, the form says what changed, and they save again.
 * - Its plugins' rules (ADR 0127) are checked as it's typed, each field saying
 *   which it breaks. A rule that holds records for review, such as a result's
 *   specification, asks why to save it anyway: it's saved, and held.
 * - Leaving an edit with changes unsaved (a link, Back, closing the tab) asks
 *   first; the save goes to the record without asking.
 * - A new record of a type with an importer (ADR 0052) can be imported from a file
 *   instead, and a reference its identity is (a plasmid's sequence) can import the record
 *   it names, each by a run of the importer in place (entity-import.tsx).
 */

import { isApiError, unwrap, isStale } from "@ikisci/sdk";
import { useQuery, useQueryClient, useSuspenseQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { Fragment, useEffect, useRef, useState, type ReactNode, type SubmitEvent } from "react";

import { iki, useApiMutation } from "../api";
import {
  CORRECTION_HELP,
  changeReason,
  lapseText,
  MISSING_REASON,
  onlyAdds,
  pendingSignatures,
} from "../change-reasons";
import {
  ENTITIES,
  editReturns,
  entityQuery,
  recordPageQuery,
  inSentence,
  personName,
  recordSearch,
  revisionQuery,
  stateLabel,
  typeDisplayName,
  typesQuery,
  type Entity,
  type EntityType,
  type FieldDef,
} from "../entities";
import { FieldInput } from "../entity-inputs";
import { SearchPicker } from "../search-picker";
import { featuresContext } from "../feature-editor";
import {
  blankMessage,
  encode,
  formFields,
  initialDraft,
  isBlank,
  same,
  toDraft,
  type Draft,
  type Read,
} from "../entity-values";
import { useForm, useUploadWait } from "../forms";
import { filledFrom, importersOf } from "../importers";
import { usePageTitle } from "../layout";
import { isNotebookType, markJustMade } from "../notebook";
import {
  Button,
  buttonClass,
  ConfirmDialog,
  Loading,
  PageHeader,
  RadioField,
  RelativeTime,
  TextField,
  TypeName,
  useLeaveGuard,
  useMessages,
} from "../ui";
import { APP_TYPE } from "../apps";
import { createdMessage } from "../registries";
import {
  fieldLabels,
  isServiceField,
  listed,
  notReady,
  servicesQuery,
  writableFields,
  type Service,
} from "../requests";
import { fromStep, StepNote, type FromStep } from "./step-note";
import { useRevisioned, type IfMatch } from "../revisioned";
import { actionsQuery } from "../runs";

import {
  breakErrors,
  neededFields,
  neededNotes,
  useHeldBreaks,
  useRuleBreaks,
  type RuleBreak,
} from "../rules";

import { AppPreview } from "./app-preview";
import { FillWith, ImportForField, ImportNew, type FillChoice } from "./entity-import";
import { useProject } from "../project";

type Drafts = Record<string, Draft>;

function draftsOf(type: EntityType, entity: Entity): Drafts {
  return Object.fromEntries(
    formFields(type).map((f) => [f.name, toDraft(f, entity.values[f.name], entity, entity.values)]),
  );
}

/** Each field's value to send, or the checks' messages, by `values/<name>` as the API points. */
function encodeAll(
  type: EntityType,
  fields: FieldDef[],
  drafts: Drafts,
  read?: { drafts: Drafts; values: Record<string, unknown> },
): { values: Record<string, unknown>; errors: Record<string, string> } {
  const values: Record<string, unknown> = {};
  const errors: Record<string, string> = {};
  for (const field of fields) {
    const draft = drafts[field.name] ?? null;
    if (field.required && isBlank(field, draft)) {
      errors[`values/${field.name}`] = blankMessage(field);
      continue;
    }
    const encoded = encode(field, draft, type, read && readOf(field, read));
    if (encoded.ok) values[field.name] = encoded.value;
    else errors[`values/${field.name}`] = encoded.error;
  }
  return { values, errors };
}

/** What a field held as the form read it, so what's still as read is sent as stored. */
function readOf(field: FieldDef, read: { drafts: Drafts; values: Record<string, unknown> }): Read {
  return { draft: read.drafts[field.name] ?? null, value: read.values[field.name] };
}

/** For a request between projects (ADR 0132), the fields the form leaves to the other side,
 * and whose they are. */
function otherSide(type: EntityType, entity?: Entity): string | null {
  const sides = entity?.request;
  const service = sides?.service_fields ?? type.request?.service_fields;
  if (!service) return null;
  const offered = new Set(writableFields(type, entity).map((f) => f.name));
  const left = formFields(type).filter((f) => !offered.has(f.name));
  if (!left.length) return null;
  const labels = fieldLabels(
    type,
    left.map((f) => f.name),
  );
  const asker = sides?.asking_project?.name ?? "The project that asks";
  if (!sides?.service) {
    return `${labels} ${left.length === 1 ? "is" : "are"} for the service it’s sent to: it fills ${left.length === 1 ? "it" : "them"} in once it’s sent.`;
  }
  return sides.yours.includes("service")
    ? `${labels} ${left.length === 1 ? "is" : "are"} ${asker}’s: its Editors change ${left.length === 1 ? "it" : "them"}.`
    : `${labels} ${left.length === 1 ? "is" : "are"} ${sides.service.name}’s: it fills ${left.length === 1 ? "it" : "them"} in.`;
}

function Fields({
  type,
  fields,
  types,
  drafts,
  setDraft,
  errors,
  notes,
  locked,
  projectId,
  creating = false,
  others,
  after,
}: {
  type: EntityType;
  /** The fields to offer: for a request, only its reader's side's. */
  fields: FieldDef[];
  /** What the form leaves to someone else, and why. */
  others?: string | null;
  types: EntityType[];
  drafts: Drafts;
  setDraft: (name: string, draft: Draft) => void;
  errors: Record<string, string>;
  notes: Record<string, string>;
  locked: Set<string>;
  /** The project a field's people and files are from: for a request's service fields (ADR
   * 0132), the service's. */
  projectId: string | ((field: FieldDef) => string);
  /** A new record's: its state fields start in their initial states. */
  creating?: boolean;
  /** What goes under a field, by its name: a new plasmid's sequence's import, say. */
  after?: Record<string, ReactNode>;
}) {
  const computed = type.fields.filter((f) => f.computed && !f.detached);
  // Worked out by an expression as it's saved (ADR 0297), or set by its plugin's actions.
  const worked = computed.filter((f) => f.cel);
  // A hold's fields (ADR 0321) are set by putting it on hold, on its page.
  const held = computed.filter((f) => f.made_by === "holds");
  const byActions = computed.filter((f) => !f.cel && f.made_by !== "holds");
  const kept = type.fields.filter((f) => f.detached);
  // State fields (ADR 0125) start where their type says, and are set on the record's page.
  const stateful = type.fields.filter((f) => f.type === "state" && !f.detached);
  // A new request's service states are the service's, set once it's sent (ADR 0132): not
  // said to start in their initial state, whose name may say it's been sent.
  const service = creating ? (type.request?.service_fields ?? []) : [];
  const states = stateful.filter((f) => !service.includes(f.name));
  const served = stateful.filter((f) => service.includes(f.name));
  const keptFrom = [...new Set(kept.map((f) => f.plugin))].join(", ");
  const needed = neededFields(type);
  return (
    <>
      {fields.map((field) => (
        <Fragment key={field.name}>
          <FieldInput
            field={field}
            type={type}
            types={types}
            draft={drafts[field.name] ?? null}
            onChange={(draft) => {
              setDraft(field.name, draft);
            }}
            error={errors[`values/${field.name}`]}
            errors={errors}
            note={notes[field.name]}
            needed={needed.has(field.name)}
            disabled={locked.has(field.name)}
            projectId={typeof projectId === "string" ? projectId : projectId(field)}
            features={featuresContext(type, field.name, drafts)}
          />
          {after?.[field.name]}
        </Fragment>
      ))}
      {worked.length ? (
        <p className="muted">
          {worked.map((f) => f.label).join(", ")}: worked out from its other values as it’s saved,
          so {worked.length === 1 ? "it isn’t" : "they aren’t"} typed in.
        </p>
      ) : null}
      {byActions.length ? (
        <p className="muted">
          Actions set {byActions.map((f) => inSentence(f.label)).join(", ")}: they aren’t typed in.
        </p>
      ) : null}
      {held.length ? (
        <p className="muted">
          Its hold is set and lifted on its page, with a reason, by those its type lets: it isn’t
          typed in.
        </p>
      ) : null}
      {states.length ? (
        <p className="muted">
          {creating
            ? `${states.map((f) => `${f.label} is ${stateLabel(f, f.initial ?? "")}`).join(", ")} to begin with: `
            : `${states.map((f) => f.label).join(", ")}: `}
          {states.length === 1 ? "it’s" : "they’re"} set on its page, by the lab roles its states
          name.
        </p>
      ) : null}
      {served.length ? (
        <p className="muted">
          {served.map((f) => f.label).join(", ")} {served.length === 1 ? "is" : "are"} the
          service’s: {served.length === 1 ? "it’s" : "they’re"} set once the request is sent.
        </p>
      ) : null}
      {kept.length ? (
        <p className="muted">
          {kept.map((f) => f.label).join(", ")} {kept.length === 1 ? "is" : "are"} from the{" "}
          {keptFrom} plugin, which is detached:{" "}
          {kept.length === 1 ? "it keeps its value" : "they keep their values"}.
        </p>
      ) : null}
      {others ? <p className="muted">{others}</p> : null}
    </>
  );
}

function Reason({
  value,
  onChange,
  error,
  required = false,
  help = "Why, for the record. It’s kept in the entity’s history.",
}: {
  value: string;
  onChange: (value: string) => void;
  error: string | undefined;
  required?: boolean;
  help?: string;
}) {
  return (
    <TextField
      label="Reason"
      value={value}
      onChange={onChange}
      error={error}
      maxLength={2000}
      optional={!required}
      multiline
      help={help}
    />
  );
}

/** The values typed so far that are valid, for checking rules against. */
function typedValues(type: EntityType, drafts: Drafts): Record<string, unknown> {
  return encodeAll(type, formFields(type), drafts).values;
}

/** Whether a save needs a hold reason: every rule it breaks, as the form checks them or as
 * Iki said of these values, holds records. */
function needsHold(found: RuleBreak[]): boolean {
  return found.length > 0 && found.every((b) => b.hold);
}

/** What a new record's save sends: blank fields left out, so the type's defaults apply. */
function givenValues(type: EntityType, fields: FieldDef[], drafts: Drafts) {
  const { values, errors } = encodeAll(type, fields, drafts);
  const given = Object.fromEntries(
    Object.entries(values).filter(([, v]) => v !== null && !(Array.isArray(v) && !v.length)),
  );
  return { given, errors };
}

/** What each field says of the rules a save breaks: a rule that refuses it, as its error; a
 * rule that holds it, beside its notes, as the value isn't wrong (a result out of its
 * specification is kept as measured), and the reason it needs is asked for under the
 * fields. */
function breakMessages(found: RuleBreak[], notes: Record<string, string>) {
  const out = { ...notes };
  for (const b of found.filter((b) => b.hold)) {
    for (const name of b.fields) {
      out[name] = out[name] ? `${b.message} ${out[name]}` : b.message;
    }
  }
  return { errors: breakErrors(found.filter((b) => !b.hold)), notes: out };
}

/** A save's error as its form says it: Iki holding the values isn't one, as the form asks
 * why under its fields instead. */
function formError(error: unknown): unknown {
  return isApiError(error, "hold_reason_required") ? null : error;
}

/** The checks a save makes of the rules it breaks: those that refuse it, by field, and a
 * reason for those that hold it. */
function ruleChecks(found: RuleBreak[], hold: boolean, reason: string): Record<string, string> {
  const errors = breakErrors(found.filter((b) => !b.hold));
  if (hold && !reason.trim()) {
    errors["hold_reason"] = "Say why it’s saved though it breaks these rules.";
  }
  return errors;
}

function HoldReason({
  found,
  value,
  onChange,
  error,
  asked,
}: {
  found: RuleBreak[];
  value: string;
  onChange: (value: string) => void;
  error: string | undefined;
  /** Iki's answer asked for it, after a press: it takes focus as it comes. */
  asked: boolean;
}) {
  const labels = [...new Set(found.filter((b) => b.hold && b.label).map((b) => `“${b.label}”`))];
  // Iki's answer to the press asks for it: it takes focus then, as a refused save's first
  // field does, not as the form opens.
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (asked) box.current?.querySelector("textarea")?.focus();
  }, [asked]);
  return (
    <div className="alert alert-warning" role="note" ref={box}>
      <p>
        {labels.length
          ? `It breaks ${labels.join(" and ")}, so it needs review.`
          : "It breaks rules that ask for review."}{" "}
        It’s saved as it is, with your reason. Someone with the rule’s lab role, other than you,
        then reviews it. Until then, it can’t be set to a state that locks it.
      </p>
      <TextField
        label="Why save it anyway"
        value={value}
        onChange={onChange}
        error={error}
        maxLength={2000}
        multiline
        help="Such as what was measured, and how. It’s kept in the record’s history, and its reviewer reads it."
      />
    </div>
  );
}

/** Where the form is: the project, and its registry. */
interface Context {
  project: string;
  registry: string;
}

/** A registry entry's value (ADR 0115) that an edit can't change: its identity, what's
 * derived from it, and a fact, once each is set. */
function entryValue(field: FieldDef): boolean {
  return field.registry !== null && field.registry !== undefined;
}

/** Rules people should know before typing: set once, unique, identity and registry, and
 * the type's rules that its fields left empty break, such as naming one of two. */
function notesFor(
  type: EntityType,
  editing: boolean,
  drafts: Drafts,
  where: Context,
): Record<string, string> {
  const notes: Record<string, string> = {};
  const label = inSentence(type.label);
  const fields = formFields(type);
  for (const f of fields) {
    const parts: string[] = [];
    const set = editing && !isBlank(f, drafts[f.name] ?? null);
    if (f.registry === "fact") {
      parts.push(
        set
          ? `A registry fact: only the ${where.registry} registry’s registrars change it.`
          : `A registry fact: every project with this ${label} has the same one. Once it’s set, only the ${where.registry} registry’s registrars change it.`,
      );
    } else if (f.registry === "derived") {
      parts.push(
        set
          ? "Derived from its identity, in its registry entry: it can’t change."
          : `Derived from its identity. If this ${label} is registered already, the entry’s value is kept.`,
      );
    } else if (f.immutable) {
      parts.push(
        set ? "Set once: it can’t change." : "It can be set once, and can’t change after.",
      );
    }
    if (f.unique) {
      parts.push(`No two ${type.label_plural.toLowerCase()} in a project have the same one.`);
    }
    if (!editing && type.identity.includes(f.name)) {
      parts.push(
        `If this ${label} is registered in ${where.registry} already, ${where.project} gets its own record of it, with the same ID.`,
      );
    }
    if (parts.length) notes[f.name] = parts.join(" ");
  }
  const blank = (name: string) => {
    const f = fields.find((each) => each.name === name);
    return !f || isBlank(f, drafts[name] ?? null);
  };
  const needed = neededNotes(
    type,
    fields.map((f) => f.name),
    blank,
    editing,
  );
  for (const [name, text] of Object.entries(needed)) {
    notes[name] = notes[name] ? `${notes[name]} ${text}` : text;
  }
  return notes;
}

// --- New ---------------------------------------------------------------------------

/** The types a new record may be: from a notebook step, only requests that send samples. */
function creatableTypes(types: EntityType[], step: FromStep | undefined): EntityType[] {
  return types.filter(
    (t) => !t.abstract && !t.detached && (!step || Boolean(t.request?.materials?.length)),
  );
}

export function NewEntity() {
  const project = useProject();
  const types = useSuspenseQuery(typesQuery).data;
  const search = useSearch({ from: "/projects/$slug/entities/new" });
  const step = fromStep(search);
  const type = creatableTypes(types, step).find((t) => t.name === search.type);
  // Whether the type was chosen here: Continue gives way to the form, and its first field
  // takes the focus Continue had.
  const [chosen, setChosen] = useState(false);
  usePageTitle(`New ${type ? inSentence(type.label) : "entity"} · ${project.name}`);
  if (!type) {
    return (
      <ChooseType
        step={step}
        onChosen={() => {
          setChosen(true);
        }}
      />
    );
  }
  // A new form for each type: drafts don't carry between types.
  return (
    <NewEntityForm key={type.name} type={type} types={types} step={step} focusFirst={chosen} />
  );
}

/** A type a new record may be, as the type picker offers it: its label, and its plugin
 * where another type has the same label. */
interface TypeOption {
  id: string;
  type: EntityType;
  shown: { label: string; plugin?: string | undefined };
}

/** The types whose label, name or plugin has what's typed in it. */
function matchTypes(options: readonly TypeOption[], typed: string): TypeOption[] {
  const q = typed.trim().toLowerCase();
  if (!q) return [...options];
  return options.filter((o) =>
    [o.type.label, o.type.name, o.type.plugin].some((text) => text.toLowerCase().includes(q)),
  );
}

function typeText(option: TypeOption): string {
  return option.shown.plugin
    ? `${option.shown.label} (${option.shown.plugin})`
    : option.shown.label;
}

function typeOption(option: TypeOption) {
  return <TypeName shown={option.shown} />;
}

function noTypeMatches(typed: string): string {
  return typed ? `No type matches “${typed}”.` : "No types to choose.";
}

/** A description's first sentence: what a type is, in a line. */
function firstSentence(text: string): string {
  const found = /^.*?[.!?](?=\s+[A-Z0-9“"(])/s.exec(text.trim());
  return found ? found[0] : text.trim();
}

function ChooseType({ step, onChosen }: { step: FromStep | undefined; onChosen: () => void }) {
  const project = useProject();
  const types = useSuspenseQuery(typesQuery).data;
  const navigate = useNavigate({ from: "/projects/$slug/entities/new" });
  const creatable = creatableTypes(types, step).sort((a, b) => a.label.localeCompare(b.label));
  const options = creatable.map((t): TypeOption => ({
    id: t.name,
    type: t,
    shown: typeDisplayName(t, creatable),
  }));
  const [choice, setChoice] = useState<TypeOption | null>(null);
  const [error, setError] = useState<string | undefined>(undefined);
  return (
    <section className="card form-card" aria-labelledby="new-entity-title">
      <h2 className="section-title" id="new-entity-title">
        {step ? "Send samples to a service" : "New entity"}
      </h2>
      {step ? <StepNote step={step}>Choose the kind of request to send them on.</StepNote> : null}
      {creatable.length === 0 ? (
        <p className="empty">
          {step
            ? "No installed plugin has a request that sends samples to a service."
            : "No plugins with entity types are installed."}
        </p>
      ) : (
        <form
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            if (!choice) {
              setError("Choose a type.");
              return;
            }
            onChosen();
            void navigate({ search: (was) => ({ ...was, type: choice.id }) });
          }}
        >
          <SearchPicker
            label="Type"
            required
            help={
              choice
                ? firstSentence(choice.type.description ?? "") ||
                  `A record of the ${choice.type.plugin} plugin.`
                : `Choose a type. Start typing its name, such as “${step ? "assay" : "sample"}”, to find it.`
            }
            error={error}
            value={choice}
            onChange={(value) => {
              setChoice(value);
              setError(undefined);
            }}
            find={{ options, match: matchTypes }}
            textOf={typeText}
            render={typeOption}
            emptyText={noTypeMatches}
          />
          <div className="actions">
            <Button type="submit" variant="primary">
              Continue
            </Button>
            <Link
              to="/projects/$slug/entities/"
              params={{ slug: project.slug }}
              className={buttonClass("quiet")}
            >
              Cancel
            </Link>
          </div>
        </form>
      )}
    </section>
  );
}

function NewEntityForm({
  type,
  types,
  step,
  focusFirst,
}: {
  type: EntityType;
  types: EntityType[];
  /** The notebook step it's sent from (ADR 0335): it's made and sent to a service at once. */
  step: FromStep | undefined;
  /** Whether its first field takes focus as it opens: the control that had it has gone. */
  focusFirst: boolean;
}) {
  const project = useProject();
  const navigate = useNavigate();
  const { say } = useMessages();
  const services = useQuery({ ...servicesQuery(project.id, type.name), enabled: Boolean(step) });
  const [serviceId, setServiceId] = useState("");
  const [drafts, setDrafts] = useState<Drafts>(() =>
    Object.fromEntries(formFields(type).map((f) => [f.name, initialDraft(f, type)])),
  );
  const [reason, setReason] = useState("");
  const [holdReason, setHoldReason] = useState("");
  // A new request is its project's alone: the service's fields wait until it's sent.
  const fields = writableFields(type);
  const { given, errors: invalid } = givenValues(type, fields, drafts);
  const held = useHeldBreaks(type, useRuleBreaks(type, typedValues(type, drafts)), given);
  const found = held.found;

  // What's sent is passed in, as the person pressed it: never read from a render after.
  const create = useApiMutation(
    async (sent: {
      values: Record<string, unknown>;
      holdReason: string | null;
      sendTo: string | null;
    }) =>
      unwrap(
        await iki.POST("/api/v1/entities", {
          ...(step && sent.sendTo !== null ? { headers: { "Idempotency-Key": step.key } } : {}),
          body: {
            type: type.name,
            project: project.id,
            values: sent.values,
            reason: reason.trim(),
            ...(sent.holdReason !== null ? { hold_reason: sent.holdReason } : {}),
            ...(step && sent.sendTo !== null
              ? {
                  step: { entry: step.entry, block_id: step.blockId },
                  send_to: sent.sendTo,
                }
              : {}),
          },
        }),
      ),
  );
  const ready = services.data?.filter((s) => s.available) ?? [];
  // One service ready to take it is chosen for them.
  const service =
    services.data?.find((s) => s.available && s.project.id === serviceId) ??
    (ready.length === 1 ? ready[0] : undefined);
  const hold = needsHold(found);
  const form = useForm(formError(create.error), create.isPending);
  useEffect(() => {
    if (!focusFirst) return;
    document
      .getElementById(form.props.id)
      ?.querySelector<HTMLElement>(
        'input:not([type="hidden"]):not(:disabled), textarea:not(:disabled), select:not(:disabled)',
      )
      ?.focus();
    // Once, as it opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const said = breakMessages(
    found,
    notesFor(type, false, drafts, { project: project.name, registry: project.registry.name }),
  );
  const label = inSentence(type.label);
  const registers = type.identity.length > 0;
  const uploads = useUploadWait(Object.values(drafts), `create the ${label}`);
  // Its importers (ADR 0052), to fill it in from a file; and, for a reference its identity
  // is, the importers of the record it names, to import that from a file in place.
  const actions = useQuery(actionsQuery).data;
  // Sent from a step, it's typed in: an import makes records of its own.
  const own = actions && !step ? importersOf(actions, types, [type.name]) : [];
  const [fill, setFill] = useState<FillChoice>("type");
  const importing = fill === "import" && own.length > 0;
  const after: Record<string, ReactNode> = {};
  for (const field of fields) {
    if (field.type !== "ref" || !type.identity.includes(field.name) || !actions) continue;
    const theirs = importersOf(actions, types, field.to);
    if (!theirs.length) continue;
    after[field.name] = (
      <ImportForField
        project={project}
        type={type}
        field={field}
        types={types}
        importers={theirs}
        onPicked={(record) => {
          const made = filledFrom(
            type,
            fields,
            drafts,
            field,
            record,
            types.find((t) => t.name === record.type),
          );
          setDrafts(made.drafts);
          return made.filled;
        }}
      />
    );
  }
  const cancel = (
    <Link
      to="/projects/$slug/entities/"
      params={{ slug: project.slug }}
      search={{ type: type.name }}
      className={buttonClass("quiet")}
    >
      Cancel
    </Link>
  );

  function send() {
    if (uploads.waiting) return;
    const unsent: Record<string, string> =
      step && !service ? { send_to: "Choose the service to send it to." } : {};
    if (!form.validate({ ...ruleChecks(found, hold, holdReason), ...invalid, ...unsent })) return;
    const values = given;
    const to = step && service ? service.project : null;
    create.mutate(
      { values, holdReason: hold ? holdReason.trim() : null, sendTo: to?.id ?? null },
      {
        onError: (error) => {
          held.answered(error, values);
        },
        onSuccess: (made) => {
          if (isNotebookType(type)) markJustMade(made.id);
          void navigate({
            to: "/entities/$ref/",
            params: { ref: made.hrid },
            search: recordSearch(made, project.slug),
          }).then(() => {
            say(to ? `Sent ${made.hrid} to ${to.name}.` : createdMessage(made, project));
          });
        },
      },
    );
  }

  return (
    <>
      <section className="card form-card" aria-labelledby="new-entity-title">
        {/* Under the project's heading and tabs, as its other pages are. */}
        <h2 className="section-title" id="new-entity-title">
          {step ? `Send samples to a service: new ${label}` : `New ${label}`}
        </h2>
        {step ? (
          <StepNote step={step}>
            The {label} is made in {project.name} and sent at once, and it’s recorded against that
            step once, even if you press Send again after a timeout.
          </StepNote>
        ) : null}
        <p>
          {registers
            ? `Registered in the ${project.registry.name} registry, with one ID wherever it’s used. ${project.name}’s record of it is its own: its members can read it, and its Editors can change it.`
            : `In ${project.name}: its members can read it, and its Editors can change it.`}{" "}
          <Link to="/types/$/" params={{ _splat: type.name }}>
            About {inSentence(type.label_plural)}
          </Link>
        </p>
        {own.length ? (
          <FillWith value={fill} onChange={setFill} importers={own} project={project} />
        ) : null}
        {importing ? (
          <ImportNew project={project} type={type} types={types} importers={own} cancel={cancel} />
        ) : (
          <>
            {form.alert}
            <form
              {...form.props}
              onSubmit={(event: SubmitEvent<HTMLFormElement>) => {
                event.preventDefault();
                send();
              }}
            >
              <Fields
                type={type}
                fields={fields}
                after={after}
                others={
                  type.request
                    ? [
                        otherSide(type),
                        step ? null : "Once it’s made, send it to a service from its page.",
                      ]
                        .filter(Boolean)
                        .join(" ")
                    : null
                }
                types={types}
                drafts={drafts}
                setDraft={(name, draft) => {
                  setDrafts((current) => ({ ...current, [name]: draft }));
                }}
                errors={{ ...said.errors, ...form.errors }}
                creating
                notes={said.notes}
                locked={new Set()}
                projectId={project.id}
              />
              {hold ? (
                <HoldReason
                  found={found}
                  value={holdReason}
                  onChange={setHoldReason}
                  error={form.errors["hold_reason"]}
                  asked={held.fromIki}
                />
              ) : null}
              {step ? (
                <SendTo
                  services={services.data}
                  failed={Boolean(services.error)}
                  chosen={service?.project.id ?? ""}
                  onChange={setServiceId}
                  error={form.errors["send_to"]}
                />
              ) : null}
              <Reason value={reason} onChange={setReason} error={form.errors["reason"]} />
              <div className="actions">
                <Button
                  type="submit"
                  variant="primary"
                  busy={create.isPending}
                  busyText={step ? "Sending…" : "Creating…"}
                  disabled={uploads.waiting}
                  describedBy={uploads.describedBy}
                >
                  {step
                    ? service
                      ? `Send to ${service.project.name}`
                      : "Send"
                    : `Create ${label}`}
                </Button>
                {cancel}
              </div>
              {uploads.note}
            </form>
          </>
        )}
      </section>
      {type.name === APP_TYPE ? (
        <AppPreview type={type} types={types} drafts={drafts} project={project} />
      ) : null}
    </>
  );
}

/** The service a request made from a step goes to: one not ready yet is shown, never
 * offered. */
function SendTo({
  services,
  failed,
  chosen,
  onChange,
  error,
}: {
  services: Service[] | undefined;
  failed: boolean;
  chosen: string;
  onChange: (id: string) => void;
  error: string | undefined;
}) {
  if (failed)
    return <p className="field-error">The services couldn’t be read. Reload to try again.</p>;
  if (!services) return <Loading label="Reading the services…" />;
  if (!services.length)
    return (
      <p className="field-error">
        No service takes these from this project yet. A service’s Admins choose what it takes, in
        its settings.
      </p>
    );
  return (
    <RadioField
      label="Service"
      value={chosen}
      onChange={onChange}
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
      error={error}
    />
  );
}

// --- Edit --------------------------------------------------------------------------

/** Where its edit form is: Entities, its type's table, the record, then Edit. */
function editCrumbs(entity: Entity, type: EntityType | undefined): ReactNode[] {
  return [
    <Link to="/entities/">Entities</Link>,
    <Link to="/entities/types/$/" params={{ _splat: entity.type }} search={{}}>
      {type?.label_plural ?? entity.type}
    </Link>,
    <Link to="/entities/$ref/" params={{ ref: entity.hrid }} search={recordSearch(entity)}>
      {entity.hrid}
    </Link>,
    "Edit",
  ];
}

export function EditEntity() {
  const { ref } = useParams({ from: "/entities/$ref/edit" });
  const { project } = useSearch({ from: "/entities/$ref" });
  // Read again whenever the tab comes back, however recently it was: someone may have
  // saved or locked it meanwhile, and the form says so before anything is sent.
  const entity = useSuspenseQuery({
    ...recordPageQuery(ref, project),
    select: ({ entity }) => entity,
    refetchOnWindowFocus: "always",
  }).data;
  const types = useSuspenseQuery(typesQuery).data;
  const type = types.find((t) => t.name === entity.type);
  usePageTitle(`Edit ${entity.title} (${entity.hrid})`);
  // Whether it can be edited is as it was when the form opened: if it's locked or archived
  // while open, the form says so and keeps what was typed, rather than going.
  const [opened, setOpened] = useState(entity);
  if (opened.id !== entity.id) setOpened(entity);
  const shown = opened.id === entity.id ? opened : entity;
  if (!type || !(shown.can.edit || shown.can.correct) || shown.archived) {
    return (
      <section className="card form-card">
        <PageHeader crumbs={editCrumbs(entity, type)} title={`Edit ${entity.title}`} />
        <p>
          {!type
            ? `Its type, ${entity.type}, isn’t installed any more, so it can’t be edited.`
            : entity.archived
              ? "It’s archived, so it can’t change. Restore it first."
              : entity.locked
                ? "Its current state prevents you from editing its values."
                : "Only Editors in its owner project can change it."}
        </p>
        <Link to="/entities/$ref/" params={{ ref: entity.hrid }} search={recordSearch(entity)}>
          Back to {entity.hrid}
        </Link>
      </section>
    );
  }
  return <EditEntityForm key={entity.id} entity={entity} type={type} types={types} />;
}

/** Whether its reader may change its values now. */
function editable(entity: Entity): boolean {
  return !entity.archived && (entity.can.edit || entity.can.correct);
}

/** A record that became locked, archived or not the reader's to edit while its form was
 * open: what happened, by whom and when where its latest revision says, and that what was
 * typed is still there to copy. */
function LostNotice({ entity }: { entity: Entity }) {
  const latest = useQuery(revisionQuery(entity.hrid, entity.revision)).data;
  const by = latest?.user ? personName(latest.user) : undefined;
  const what = entity.archived
    ? "was archived"
    : entity.locked
      ? "was locked"
      : "can’t be changed by you any more";
  const how =
    latest?.kind === "state_changed" && latest.state
      ? `${by ?? "Someone"} set its ${latest.state.field.label} to ${latest.state.to.label}`
      : latest?.kind === "archived"
        ? `${by ?? "Someone"} archived it`
        : undefined;
  return (
    <div className="alert alert-warning" role="alert">
      <p>
        {entity.hrid} {what} while you were editing, so nothing can be saved.
        {how && latest?.created_at ? (
          <>
            {" "}
            {how} <RelativeTime value={latest.created_at} />.
          </>
        ) : null}
      </p>
      <p>What you typed is still below, to copy.</p>
    </div>
  );
}

interface Conflict {
  /** Fields someone else changed that this person hadn't: they now show the new values. */
  updated: string[];
  /** Fields both changed: this person's values are kept. */
  both: string[];
  /** For a request sent to its service meanwhile, which pins how the service reviews its
   * deliverables in a revision of its own (ADR 0305): who sent it, and to which. */
  sent: { by: string; to: string } | null;
}

/** Who sent a request, and to which service, if it was sent since `was` was read. */
function sentSince(latest: Entity, was: Entity): Conflict["sent"] {
  const sides = latest.request;
  if (!sides?.submitted || was.request?.submitted) return null;
  return { by: personName(sides.submitted_by), to: sides.service?.name ?? "its service" };
}

function EditEntityForm({
  entity: opened,
  type,
  types,
}: {
  entity: Entity;
  type: EntityType;
  types: EntityType[];
}) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const { say } = useMessages();
  // What the form started from: the entity as read, and its fields as drafts.
  const [baseDrafts, setBaseDrafts] = useState(() => draftsOf(type, opened));
  const [drafts, setDrafts] = useState<Drafts>(baseDrafts);
  const [reason, setReason] = useState("");
  const [holdReason, setHoldReason] = useState("");
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const [unchanged, setUnchanged] = useState(false);
  // What's sent is passed in, as the person pressed it: never read from a render after.
  const save = useApiMutation(
    async (sent: { values: Record<string, unknown>; holdReason: string | null; header: IfMatch }) =>
      unwrap(
        await iki.PATCH("/api/v1/entities/{ref}", {
          params: { path: { ref: opened.id }, header: sent.header },
          body: {
            values: sent.values,
            reason: reason.trim(),
            ...(sent.holdReason !== null ? { hold_reason: sent.holdReason } : {}),
          },
        }),
      ),
  );
  // Saved from the revision it opened at. If someone saved since, their values come in
  // where this person hadn't typed, the form says what changed, and nothing is saved
  // until they save again.
  const rev = useRevisioned(opened, {
    error: save.error,
    refresh: ENTITIES,
    onCatchUp: (latest, was) => {
      const theirs = draftsOf(type, latest);
      const updated: string[] = [];
      const both: string[] = [];
      const next: Drafts = { ...drafts };
      for (const f of writableFields(type, latest)) {
        if (same(theirs[f.name], baseDrafts[f.name])) continue;
        if (same(drafts[f.name], baseDrafts[f.name])) {
          next[f.name] = theirs[f.name] ?? null;
          updated.push(f.label);
        } else if (!same(drafts[f.name], theirs[f.name])) {
          both.push(f.label);
        }
      }
      setBaseDrafts(theirs);
      setDrafts(next);
      setConflict({ updated, both, sent: sentSince(latest, was) });
    },
  });
  const base = { entity: rev.read, drafts: baseDrafts };
  // For a request between projects (ADR 0132), only the reader's side's fields.
  const fields = writableFields(type, opened);
  // Set once, or a registry entry's value: only its registrars change a fact (ADR 0115).
  const locked = new Set(
    fields
      .filter(
        (f) =>
          (f.immutable || (opened.entry && entryValue(f))) &&
          !isBlank(f, base.drafts[f.name] ?? null),
      )
      .map((f) => f.name),
  );
  const changed = fields.filter((f) => {
    if (locked.has(f.name) || same(drafts[f.name], base.drafts[f.name])) return false;
    // Reformatting a number or trimming a label can leave the submitted value unchanged.
    const read = readOf(f, { drafts: base.drafts, values: base.entity.values });
    const next = encode(f, drafts[f.name] ?? null, type, read);
    const previous = encode(f, base.drafts[f.name] ?? null, type, read);
    return !next.ok || !previous.ok || !same(next.value, previous.value);
  });
  // Locked, archived or no longer theirs to edit while it was open: it says so at once,
  // keeps what was typed to copy, and saves nothing.
  const lost = !editable(opened);
  const canSave = editable(base.entity) && !lost;
  const returns = changed.length && canSave ? editReturns(base.entity, type) : [];
  // Only rules reading what it changes, as the server checks an edit.
  const proposed = { ...base.entity.values, ...typedValues(type, drafts) };
  const clearing = changed.some(
    (field) =>
      field.reason_on_clear &&
      base.entity.values[field.name] === true &&
      proposed[field.name] !== true,
  );
  const changedNames = new Set(changed.map((f) => f.name));
  // Why what's changed needs a reason (ADR 0392): asked for once it does, never for a first
  // fill of a regulated record's empty field, or for items added to its list.
  const added = changed
    .filter((f) => {
      const read = readOf(f, { drafts: base.drafts, values: base.entity.values });
      return onlyAdds(f, drafts[f.name] ?? null, type, read);
    })
    .map((f) => f.name);
  const replaced = [...changedNames].filter((name) => !added.includes(name));
  const why = canSave ? changeReason(base.entity, replaced, added) : null;
  const pending = why === "lapse" ? pendingSignatures(base.entity) : [];
  for (const r of returns) {
    proposed[r.field] = r.to;
    changedNames.add(r.field);
  }
  const encoded = encodeAll(type, changed, drafts, {
    drafts: base.drafts,
    values: base.entity.values,
  });
  const held = useHeldBreaks(type, useRuleBreaks(type, proposed, changedNames), encoded.values);
  const found = held.found;
  // Leaving with changes unsaved asks first; the save's own navigation doesn't.
  const leave = useLeaveGuard(changed.length > 0);

  const hold = needsHold(found);
  const form = useForm(isStale(save.error) ? null : formError(save.error), save.isPending);
  const uploads = useUploadWait(Object.values(drafts), "save your changes");
  const said = breakMessages(
    found,
    notesFor(type, true, base.drafts, {
      project: opened.owner_project?.name ?? "the project",
      registry: opened.entry?.registry.name ?? "",
    }),
  );

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSave || uploads.waiting) return;
    setUnchanged(false);
    const values = encoded.values;
    const errors = { ...encoded.errors };
    if (!reason.trim()) {
      if (why === "lapse") errors["reason"] = MISSING_REASON.lapse;
      else if (clearing) errors["reason"] = "Give a reason for clearing this flag.";
      else if (why) errors["reason"] = MISSING_REASON[why];
      else if (returns.length) errors["reason"] = MISSING_REASON.reopened;
    }
    if (!form.validate({ ...ruleChecks(found, hold, holdReason), ...errors })) return;
    if (changed.length === 0) {
      setUnchanged(true);
      return;
    }
    rev.submit((header) => {
      setConflict(null);
      save.mutate(
        { values, header, holdReason: hold ? holdReason.trim() : null },
        {
          onError: (error) => {
            held.answered(error, values);
          },
          onSuccess: (saved) => {
            const search = recordSearch(saved);
            client.setQueryData(entityQuery(saved.hrid, search.project).queryKey, saved);
            void navigate({
              to: "/entities/$ref/",
              params: { ref: saved.hrid },
              search,
              ignoreBlocker: true,
            }).then(() => {
              say(`Saved revision ${String(saved.revision)} of ${saved.hrid}.`);
            });
          },
        },
      );
    });
  }

  return (
    <>
      <section className="card form-card">
        <PageHeader crumbs={editCrumbs(opened, type)} title={`Edit ${opened.title}`} />
        {lost ? (
          <LostNotice entity={opened} />
        ) : conflict ? (
          <div className="alert alert-warning" role="alert">
            <p>
              {conflict.sent
                ? `${conflict.sent.by} sent ${base.entity.hrid} to ${conflict.sent.to}`
                : `Someone else saved ${base.entity.hrid}`}{" "}
              while you were editing (it’s at revision {base.entity.revision} now), so nothing was
              saved yet.
            </p>
            <ul>
              {conflict.updated.length ? (
                <li>
                  {conflict.updated.join(", ")} now{" "}
                  {conflict.updated.length === 1 ? "has its" : "have their"} new{" "}
                  {conflict.updated.length === 1 ? "value" : "values"}.
                </li>
              ) : null}
              {conflict.both.length ? (
                <li>
                  You both changed {conflict.both.join(", ")}: yours{" "}
                  {conflict.both.length === 1 ? "is" : "are"} kept. Check{" "}
                  <Link
                    to="/entities/$ref/audit/"
                    params={{ ref: base.entity.hrid }}
                    search={recordSearch(base.entity)}
                    target="_blank"
                  >
                    their change
                  </Link>{" "}
                  before you save.
                </li>
              ) : null}
            </ul>
            <p>Save again to keep your changes.</p>
          </div>
        ) : unchanged ? (
          <div className="alert alert-warning" role="alert">
            <p>Nothing to save: you haven’t changed anything.</p>
          </div>
        ) : (
          form.alert
        )}
        <form {...form.props} onSubmit={submit}>
          <Fields
            type={type}
            fields={fields}
            others={otherSide(type, opened)}
            types={types}
            drafts={drafts}
            setDraft={(name, draft) => {
              setDrafts((current) => ({ ...current, [name]: draft }));
            }}
            errors={{ ...said.errors, ...form.errors }}
            notes={said.notes}

            locked={locked}
            projectId={(field) => {
              const sides = opened.request;
              return sides?.service && isServiceField(sides, field.name)
                ? sides.service.id
                : (opened.owner_project?.id ?? "");
            }}
          />
          {hold ? (
            <HoldReason
              found={found}
              value={holdReason}
              onChange={setHoldReason}
              error={form.errors["hold_reason"]}
              asked={held.fromIki}
            />
          ) : null}
          {returns.length ? (
            <div className="alert alert-warning" role="alert">
              <p>Saving these changes will return {listed(returns.map((r) => r.description))}.</p>
              <p>Earlier signatures apply only to the revisions they signed.</p>
            </div>
          ) : null}
          {why === "lapse" ? (
            <div className="alert alert-warning" role="alert">
              <p>{lapseText(pending)}</p>
            </div>
          ) : null}
          <Reason
            value={reason}
            onChange={setReason}
            error={form.errors["reason"]}
            required={
              why !== null || clearing || returns.length > 0 || form.errors["reason"] !== undefined
            }
            {...(why === "correction" ? { help: CORRECTION_HELP } : {})}
          />
          <div className="actions">
            <Button
              type="submit"
              variant="primary"
              disabled={!canSave || uploads.waiting}
              describedBy={uploads.describedBy}
              busy={save.isPending}
              busyText="Saving…"
            >
              Save changes
            </Button>
            <Link
              to="/entities/$ref/"
              params={{ ref: opened.hrid }}
              search={recordSearch(opened)}
              className={buttonClass("quiet")}
            >
              Cancel
            </Link>
          </div>
          {uploads.note}
        </form>
      </section>
      <ConfirmDialog
        isOpen={leave.asking}
        title="Discard your changes?"
        confirmLabel="Discard changes"
        cancelLabel="Keep editing"
        busy={false}
        onCancel={leave.stay}
        onConfirm={leave.leave}
      >
        <p>
          {listed(changed.map((f) => f.label))} {changed.length === 1 ? "has" : "have"} changes that
          aren’t saved. Discarding them leaves {opened.hrid} as it is.
        </p>
      </ConfirmDialog>
      {type.name === APP_TYPE && opened.owner_project ? (
        <AppPreview type={type} types={types} drafts={drafts} project={opened.owner_project} />
      ) : null}
    </>
  );
}
