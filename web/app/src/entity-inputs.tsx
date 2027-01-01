/**
 * One input for each kind of entity field, wired as the design system's
 * fields are: a label, errors and help linked through `aria-describedby`,
 * `aria-invalid` on invalid inputs. Numbers are text inputs with a decimal
 * keyboard (the browser's number input changes on scroll and reads "1,5"
 * differently by locale). References are picked with a combo box that
 * searches as people type; people with one that finds only those the field can name.
 */

import "@ikisci/science/quantity-input";
import "@ikisci/science/sequence-input";
import type { QuantityInputData } from "@ikisci/science/quantity-input";
import type { SequenceInputData } from "@ikisci/science/sequence-input";
import {
  queryOptions,
  useQueries,
  useQuery,
  useQueryClient,
  type QueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";
import {
  createElement,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { reasonFlags } from "./change-reasons";
import {
  formatSize,
  inSentence,
  pickerQuery,
  typeLabel,
  type EntityType,
  type FieldDef,
  type PickerFound,
} from "./entities";
import {
  emptyDraft,
  instantChoice,
  newItem,
  propertySchema,
  readDateTime,
  rowFields,
  typedDateTime,
  type DateTimeDraft,
  type Draft,
  type Picked,
  type RowDraft,
  type Schemaed,
  type QuantityDraft,
} from "./entity-values";
import { exactFirst } from "./exact-first";
import { FeaturesInput, type FeaturesContext } from "./feature-editor";
import { FilePicker, takesText } from "./file-picker";
import { UploadLimit, UploadStatus } from "./file-upload";
import { refreshFor } from "./refreshed-when";
import { optionLabel } from "./filters";
import { describeHelm, isProblem, useHelmReading } from "./helm";
import {
  fetchOptionMatches,
  LAB_LISTS,
  listOf,
  LONG_LIST,
  matching,
  namedOptionsQuery,
  optionText,
  retiredOf,
  type ListOption,
  type ListScope,
} from "./lab-lists";
import { formatsQuery, useMedia } from "./media";
import { browserZone } from "./time-zone";
import { nameableQuery } from "./people";
import { registriesQuery } from "./registries";
import { SearchPicker, type Matches } from "./search-picker";
import {
  discardDraftUpload,
  progressLabel,
  sizeAgainstLimit,
  upload,
  uploadError,
  uploadLimitsQuery,
  type Progress,
} from "./uploads";
import { Button } from "./ui";

export interface InputProps {
  field: FieldDef;
  /** What the field's value is checked against. */
  type: Schemaed;
  types: EntityType[];
  draft: Draft;
  onChange: (draft: Draft) => void;
  error?: string | undefined;
  /** Shown under the input, after the field's own description. */
  note?: string | undefined;
  disabled?: boolean;
  /** Where files are chosen from. */
  projectId: string;
  /** In a list: the item's label, which screen readers hear but the page doesn't show. */
  itemLabel?: string | undefined;
  /** The API's messages by where they point (`values/components/1/part`), for a list of
   * rows' fields (ADR 0137), and where this input's value is among them. */
  errors?: Record<string, string> | undefined;
  path?: string | undefined;
  /** Whose lab lists (ADR 0270) a reference to one picks from, where there's no project:
   * a registry's, by its ID. With neither, every registry the reader sees. */
  registryId?: string | undefined;
  /** A filter's: a lab list's archived and superseded options are offered too, marked,
   * as records may still name them. */
  everyOption?: boolean | undefined;
  /** A form's: the field is the features its type's sequence viewer draws, and this is the
   * sequence they lie along. They're listed and edited a feature at a time. */
  features?: FeaturesContext | undefined;
  /** A form's: a rule needs it or another of the fields it names given (ADR 0127), so it
   * isn't marked optional, though it may be left empty when another is given. */
  needed?: boolean | undefined;
}

/** Whether a field's label says it's optional: not required, nor needed by a rule. */
function optional(field: FieldDef, needed: boolean | undefined): boolean {
  return !field.required && !needed;
}

function describedBy(...ids: (string | false | undefined)[]): string | undefined {
  return ids.filter(Boolean).join(" ") || undefined;
}

/** The text under a field: its description, then what this form adds. */
function helpText(field: FieldDef, note: string | undefined): string | undefined {
  return [field.description, note].filter(Boolean).join(" ") || undefined;
}

function Shell({
  id,
  label,
  optional,
  error,
  help,
  children,
  hiddenLabel = false,
}: {
  id: string;
  label: string;
  optional: boolean;
  error: string | undefined;
  help: string | undefined;
  children: ReactNode;
  hiddenLabel?: boolean;
}) {
  return (
    <div className={error ? "field field-invalid" : "field"}>
      <label htmlFor={id} className={hiddenLabel ? "visually-hidden" : undefined}>
        {label}
        {optional && !hiddenLabel ? <span className="optional"> (optional)</span> : null}
      </label>
      {error ? (
        <p className="field-error" id={`${id}-error`}>
          {error}
        </p>
      ) : null}
      {children}
      {help ? (
        <p className="field-help" id={`${id}-help`}>
          {help}
        </p>
      ) : null}
    </div>
  );
}

export function FieldInput(props: InputProps) {
  const { field } = props;
  if (field.type === "list") return <ListInput {...props} />;
  if (field.type === "json" && props.features) {
    return <FeaturesField {...props} features={props.features} />;
  }
  switch (field.type) {
    case "quantity":
      return <QuantityInput {...props} />;
    case "bool":
      return <BoolInput {...props} />;
    case "enum":
      return <EnumInput {...props} />;
    case "ref":
      return <RefInput {...props} />;
    case "person":
      return <PersonInput {...props} />;
    case "file":
      return <FileInput {...props} />;
    case "row":
      return <RowInput {...props} />;
    case "datetime":
      return <DateTimeInput {...props} />;
    default:
      return <TextInput {...props} />;
  }
}

/** A sequence's features, listed and edited a feature at a time, and as JSON. */
function FeaturesField(props: InputProps & { features: FeaturesContext }) {
  const { field, draft, onChange, error, note, disabled, itemLabel, features } = props;
  const id = useId();
  return (
    <FeaturesInput
      id={id}
      label={itemLabel ?? field.label}
      help={helpText(field, note)}
      error={error}
      required={field.required}
      disabled={!!disabled}
      text={(draft as string | null) ?? ""}
      onChange={onChange}
      context={features}
    />
  );
}

/**
 * A list's row (ADR 0137): an input for each of its fields, each with what the API said
 * of it. The row's own schema checks them as the type's checks its fields.
 */
function RowInput(props: InputProps) {
  const { field, draft, onChange, type, itemLabel, errors, path } = props;
  const row = draft as RowDraft;
  const schema = { values_schema: propertySchema(type, field.name).items ?? {} } as Schemaed;
  const latest = useRef(row);
  useLayoutEffect(() => {
    latest.current = row;
  }, [row]);
  return (
    <fieldset className="row-input">
      <legend className="visually-hidden">{itemLabel ?? field.label}</legend>
      {rowFields(field).map((cell) => (
        <FieldInput
          {...props}
          key={cell.name}
          field={roleChoice(field, cell)}
          type={schema}
          draft={row.cells[cell.name] ?? null}
          error={path ? errors?.[`${path}/${cell.name}`] : undefined}
          note={undefined}
          needed={undefined}
          itemLabel={undefined}
          onChange={(next) => {
            // The row keeps what it was read as, so its other fields are sent as stored.
            const changed = {
              ...latest.current,
              cells: { ...latest.current.cells, [cell.name]: next },
            };
            latest.current = changed;
            onChange(changed);
          }}
        />
      ))}
    </fieldset>
  );
}

/**
 * A row's role, where its roles are every role it may have (ADR 0164: a subtype's, or a
 * string's that names them): a choice of them, by their labels, rather than text to type.
 */
function roleChoice(field: FieldDef, cell: FieldDef): FieldDef {
  const row = field.row;
  if (!row?.closed || row.by !== cell.name || cell.type !== "string") return cell;
  return {
    ...cell,
    type: "enum",
    values: row.roles.map((r) => r.name),
    states: row.roles.map((r) => ({ name: r.name, label: r.label })) as FieldDef["states"],
  };
}

/** Expose the native input to the containing field's label, help and validation. */
function fieldOptions(id: string, props: InputProps, error = props.error) {
  const help = helpText(props.field, props.note);
  const description = describedBy(error && `${id}-error`, help && `${id}-help`);
  return {
    inputId: id,
    label: props.itemLabel ?? props.field.label,
    required: props.field.required,
    disabled: !!props.disabled,
    invalid: !!error,
    ...(description && { describedBy: description }),
  };
}

function TextInput(props: InputProps) {
  const schema = propertySchema(props.type, props.field.name);
  if (schema["x-iki-format"] === "helm") return <HelmInput {...props} />;
  return <PlainTextInput {...props} />;
}

/**
 * A HELM field (ADR 0144): read as it's typed, by the module the server reads it with,
 * saying what it holds or what's wrong and where. The reading is announced politely, so
 * a screen reader hears it once typing settles.
 */
function HelmInput(props: InputProps) {
  const { field, draft, onChange, error, note, itemLabel, needed } = props;
  const id = useId();
  const help = helpText(field, note);
  const text = (draft as string | null) ?? "";
  const reading = useHelmReading(text);
  const problem = reading && isProblem(reading) ? describeHelm(reading) : undefined;
  const shown = problem ?? error;
  return (
    <Shell
      id={id}
      label={itemLabel ?? field.label}
      optional={optional(field, needed)}
      error={shown}
      help={help}
      hiddenLabel={itemLabel !== undefined}
    >
      {createElement("iki-sequence-input", {
        data: {
          ...fieldOptions(id, props, shown),
          value: text,
          format: "helm",
          reading: reading && !isProblem(reading) ? describeHelm(reading) : "",
        } satisfies SequenceInputData,
        "onvalue-change": (event: CustomEvent<string>) => {
          onChange(event.detail);
        },
      })}
    </Shell>
  );
}

function PlainTextInput(props: InputProps) {
  const { field, draft, onChange, error, note, disabled, type, itemLabel, needed } = props;
  const id = useId();
  const help = helpText(field, note);
  const schema = propertySchema(type, field.name);
  const shared = {
    id,
    value: draft as string,
    disabled,
    onChange: (event: { target: { value: string } }) => {
      onChange(event.target.value);
    },
    "aria-invalid": error ? ("true" as const) : undefined,
    "aria-describedby": describedBy(error && `${id}-error`, help && `${id}-help`),
    "aria-required": field.required || undefined,
  };
  let input: ReactNode;
  switch (field.type) {
    case "text":
      input = <textarea rows={4} {...shared} />;
      break;
    case "json":
      input = <textarea rows={6} className="input-code" spellCheck={false} {...shared} />;
      break;
    case "date":
      input = <input type="date" {...shared} />;
      break;
    case "int":
    case "float":
      input = (
        <input
          type="text"
          inputMode={field.type === "int" ? "numeric" : "decimal"}
          autoComplete="off"
          spellCheck={false}
          className="input-number"
          {...shared}
        />
      );
      break;
    default: {
      const sequence = schema["x-iki-format"]?.endsWith("_sequence");
      input = sequence ? (
        createElement("iki-sequence-input", {
          data: {
            ...fieldOptions(id, props),
            value: (draft as string | null) ?? "",
          } satisfies SequenceInputData,
          "onvalue-change": (event: CustomEvent<string>) => {
            onChange(event.detail);
          },
        })
      ) : (
        <input type="text" autoComplete="off" {...shared} />
      );
    }
  }
  return (
    <Shell
      id={id}
      label={itemLabel ?? field.label}
      optional={optional(field, needed)}
      error={error}
      help={help}
      hiddenLabel={itemLabel !== undefined}
    >
      {input}
    </Shell>
  );
}

/**
 * A date and time, in the browser's time zone, which it names (ADR 0035). Where the clocks
 * go back and the time typed happens twice, it asks which; where they go forward and it
 * doesn't happen, it says so at once. A time with a fraction of a second shows it.
 */
function DateTimeInput(props: InputProps) {
  const { field, draft, onChange, error, note, disabled, itemLabel, needed } = props;
  const id = useId();
  const typed = (draft as DateTimeDraft | null) ?? { wall: "" };
  const reading = readDateTime(typed);
  const help = [helpText(field, note), `In your time zone (${browserZone()}).`]
    .filter(Boolean)
    .join(" ");
  const shown = error ?? (reading.kind === "none" ? reading.message : undefined);
  const label = itemLabel ?? field.label;
  return (
    <Shell
      id={id}
      label={label}
      optional={optional(field, needed)}
      error={shown}
      help={help}
      hiddenLabel={itemLabel !== undefined}
    >
      <input
        type="datetime-local"
        id={id}
        // To the second, or to the millisecond for a time given to a fraction of one.
        step={typed.wall.includes(".") ? 0.001 : 1}
        value={typed.wall}
        disabled={disabled}
        aria-invalid={shown ? "true" : undefined}
        aria-describedby={describedBy(shown && `${id}-error`, `${id}-help`)}
        aria-required={field.required || undefined}
        onChange={(event) => {
          onChange(typedDateTime(typed, event.target.value));
        }}
      />
      {reading.kind === "two" ? (
        <fieldset className="choices time-choice" disabled={disabled}>
          <legend>
            {reading.message.replace(/ Choose which\.$/, "")} Which {reading.clock} is{" "}
            {inSentence(label)}?
          </legend>
          {reading.instants.map((instant, index) => (
            <label className="choice" key={instant.ms} htmlFor={`${id}-${String(index)}`}>
              <input
                type="radio"
                id={`${id}-${String(index)}`}
                name={`${id}-instant`}
                checked={typed.offset === instant.offset}
                onChange={() => {
                  onChange({ ...typed, offset: instant.offset });
                }}
              />
              <span>{instantChoice(reading.clock, instant, index === 0)}</span>
            </label>
          ))}
        </fieldset>
      ) : null}
    </Shell>
  );
}

function QuantityInput(props: InputProps) {
  const { field, draft, onChange, error, note, itemLabel, needed } = props;
  const id = useId();
  const help = helpText(field, note);
  return (
    <Shell
      id={id}
      label={itemLabel ?? field.label}
      optional={optional(field, needed)}
      error={error}
      help={help}
      hiddenLabel={itemLabel !== undefined}
    >
      {createElement("iki-quantity-input", {
        data: {
          ...fieldOptions(id, props),
          value: draft as QuantityDraft,
          units: field.input_units,
          referenceUnit: field.unit_symbol ?? field.unit ?? "",
          // A quantity entered in its own units takes only those (ADR 0316).
          only: Boolean(field.entered_unit_field),
        } satisfies QuantityInputData,
        "onvalue-change": (event: CustomEvent<QuantityDraft>) => {
          onChange(event.detail);
        },
      })}
    </Shell>
  );
}

function BoolInput({ field, draft, onChange, error, note, disabled, needed }: InputProps) {
  const id = useId();
  const help = helpText(field, note);
  const options = [
    { value: "true", label: "Yes" },
    { value: "false", label: "No" },
    ...(field.required ? [] : [{ value: "", label: "Not set" }]),
  ];
  return (
    <fieldset
      className={error ? "field field-invalid" : "field"}
      aria-describedby={describedBy(error && `${id}-error`, help && `${id}-help`)}
      disabled={disabled}
    >
      <legend>
        {field.label}
        {optional(field, needed) ? <span className="optional"> (optional)</span> : null}
      </legend>
      {error ? (
        <p className="field-error" id={`${id}-error`}>
          {error}
        </p>
      ) : null}
      <div className="choices choices-inline">
        {options.map((option) => (
          <label className="choice" key={option.value} htmlFor={`${id}-${option.value || "unset"}`}>
            <input
              type="radio"
              id={`${id}-${option.value || "unset"}`}
              name={id}
              value={option.value}
              checked={draft === option.value}
              onChange={() => {
                onChange(option.value);
              }}
            />
            <span>{option.label}</span>
          </label>
        ))}
      </div>
      {help ? (
        <p className="field-help" id={`${id}-help`}>
          {help}
        </p>
      ) : null}
    </fieldset>
  );
}

function EnumInput({
  field,
  draft,
  onChange,
  error,
  note,
  disabled,
  itemLabel,
  needed,
}: InputProps) {
  const id = useId();
  const help = helpText(field, note);
  return (
    <Shell
      id={id}
      label={itemLabel ?? field.label}
      optional={optional(field, needed)}
      error={error}
      help={help}
      hiddenLabel={itemLabel !== undefined}
    >
      <select
        id={id}
        value={draft as string}
        disabled={disabled}
        aria-invalid={error ? "true" : undefined}
        aria-describedby={describedBy(error && `${id}-error`, help && `${id}-help`)}
        aria-required={field.required || undefined}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      >
        <option value="">{field.required ? "Choose one" : "Not set"}</option>
        {field.values.map((v) => (
          <option key={v} value={v}>
            {optionLabel(field, v)}
          </option>
        ))}
      </select>
    </Shell>
  );
}

/** A record as its picker's box shows it once it's chosen: whose it is beside its ID,
 * where the list said, so what the form will send is plain. */
function pickedLabel(picked: Picked): string {
  const id = picked.project ? `${picked.hrid} · ${picked.project}` : picked.hrid;
  return picked.title && picked.title !== picked.hrid ? `${picked.title} (${id})` : id;
}

const HERE = "In this project";

/** Which part of a project's picker a record is listed in. */
function refSection(item: Picked): string {
  return item.elsewhere ? "In other projects" : HERE;
}

/** "a protein", "a protein or a DNA sequence", "a protein, a conjugate or a compound". */
export function orList(words: string[]): string {
  return new Intl.ListFormat("en", { type: "disjunction" }).format(words);
}

/** An entity as a reference picker lists it. One function, so options aren't rebuilt for
 * the same answer. */
function refOption(item: Picked) {
  return (
    <>
      <span>{item.title !== item.hrid ? item.title : item.hrid}</span>
      {item.title !== item.hrid ? <span className="muted"> {item.hrid}</span> : null}
      {item.project ? <span className="muted"> · {item.project}</span> : null}
    </>
  );
}

/** A picker's answer as its options, and whether more match: each record that shares its
 * ID with another (one registry entry's records in several projects), or that's outside the
 * form's project, says whose it is. */
function pickable({ entities, elsewhere, more, onlyHere }: PickerFound): Matches<Picked> {
  const shared = new Map<string, number>();
  for (const e of entities) shared.set(e.hrid, (shared.get(e.hrid) ?? 0) + 1);
  const items = entities.map((e) => {
    const outside = elsewhere.has(e.id);
    const named = outside || (shared.get(e.hrid) ?? 0) > 1;
    return {
      id: e.id,
      hrid: e.hrid,
      title: e.title,
      ...(!e.locked ? reasonFlags(e) : {}),
      ...(named && e.owner_project ? { project: e.owner_project.name } : {}),
      ...(outside ? { elsewhere: true } : {}),
    };
  });
  return { items, more, partly: onlyHere ? onlyHereText(items.length > 0) : undefined };
}

/** What a project's picker says when other projects weren't searched, as too broad. */
function onlyHereText(listed: boolean): string {
  return listed
    ? "Only this project’s records are listed. This search matches too much across projects."
    : "Nothing in this project matches. This search matches too much across projects.";
}

/** A reference: to a lab list's option, a dropdown of the list (ADR 0270); to a record, a
 * search. */
function RefInput(props: InputProps) {
  const list = listOf(props.field, props.types);
  if (!list) return <RecordRefInput {...props} />;
  if (props.projectId)
    return <OptionsIn {...props} list={list} scope={{ project: props.projectId }} />;
  if (props.registryId) {
    return <OptionsIn {...props} list={list} scope={{ registry: props.registryId }} />;
  }
  return <OptionsAcross {...props} list={list} />;
}

/** A reference to a record: a search of its types' records (SearchPicker). */
function RecordRefInput({
  field,
  types,
  draft,
  onChange,
  error,
  note,
  disabled,
  itemLabel,
  projectId,
  needed,
}: InputProps) {
  const label = itemLabel ?? field.label;
  return (
    <RecordPicker
      label={label}
      to={field.to}
      types={types}
      value={draft as Picked | null}
      onChange={onChange}
      error={error}
      help={helpText(field, note)}
      required={field.required}
      optional={optional(field, needed)}
      disabled={disabled}
      hiddenLabel={itemLabel !== undefined}
      projectId={projectId}
    />
  );
}

/** A record search: a reference's, or a record chosen outside a form (what a draw went
 * into, say). In a project's form (`projectId`), the project's records are listed first,
 * then other projects', each under its heading and each saying whose it is. */
export function RecordPicker({
  label,
  to = [],
  types,
  value,
  onChange,
  error,
  help,
  required,
  optional,
  disabled,
  hiddenLabel,
  projectId = "",
}: {
  label: string;
  /** The types it finds records of: any entity's, with none. */
  to?: readonly string[];
  types: EntityType[];
  value: Picked | null;
  onChange: (picked: Picked | null) => void;
  error?: string | undefined;
  help?: string | undefined;
  required?: boolean | undefined;
  /** Its label says it's optional: by default, when it isn't required. */
  optional?: boolean | undefined;
  disabled?: boolean | undefined;
  hiddenLabel?: boolean | undefined;
  projectId?: string | undefined;
}) {
  const target =
    !to.length || to.includes("iki/core.Entity")
      ? "any entity"
      : orList(to.map((t) => inSentenceLabel(typeLabel(types, t))));
  return (
    <SearchPicker
      label={label}
      help={help ?? `Type an ID or a name to find ${target}.`}
      error={error}
      required={required}
      optional={optional}
      disabled={disabled}
      hiddenLabel={hiddenLabel}
      value={value}
      onChange={onChange}
      find={{ query: (typed) => ({ ...pickerQuery(to, typed, projectId), select: pickable }) }}
      textOf={pickedLabel}
      render={refOption}
      sectionOf={projectId ? refSection : undefined}
      firstSection={HERE}
      emptyText={nothingMatches}
    />
  );
}

function nothingMatches(typed: string): string {
  return typed ? `Nothing matches “${typed}”.` : "None yet.";
}

// --- Lab lists' options (ADR 0270) --------------------------------------------------

/** An option as a dropdown offers it. `group`: its registry's name, where the dropdown
 * offers several registries' options. */
interface Choice extends Picked {
  /** As a long list's search matches it (`matching`), by its label or code. */
  label: string;
  code: string;
  group?: string;
}

function choiceOf(option: ListOption, group?: string): Choice {
  const retired = retiredOf(option);
  return {
    id: option.id,
    hrid: option.hrid,
    title: option.label,
    label: option.label,
    code: option.code,
    ...(option.description ? { note: option.description } : {}),
    ...(retired ? { retired } : {}),
    ...(group ? { group } : {}),
  };
}

/** An option, as a dropdown shows it: "Dialysis (archived)". */
function choiceText(choice: Picked): string {
  return optionText(choice.title, choice.retired);
}

/** Whether a choice is what a draft names: a form's by its ID; a filter's from its
 * address, by its HRID. */
function names(choice: Picked, picked: Picked): boolean {
  return choice.id === picked.id || (Boolean(picked.hrid) && choice.hrid === picked.hrid);
}

/** What a list offers a picker, before anything's typed. */
interface Offered {
  /** Its first options (SHOWN_MATCHES), in its order: every one, when `whole`. */
  choices: Choice[];
  /** The first answer held every option: they're narrowed in the browser as people type. */
  whole: boolean;
  loading: boolean;
  failed: boolean;
  /** What the draft names, read by its HRID where that's all the draft has (a filter's
   * address), when it isn't among `choices`. */
  named: Choice | undefined;
  /** A search of the API for what's typed, for a list longer than its first answer. */
  search: (typed: string) => ReturnType<typeof choicesQuery>;
}

/** Where a list's options are read: a registry, by its name where there are several. */
interface Place {
  scope: ListScope;
  group?: string | undefined;
}

/** The first matches for what's typed in each of `places`, as one answer: each place's
 * by its name, where it has one, as each registry's options are its own. */
function choicesQuery(name: string, places: readonly Place[], typed: string, every: boolean) {
  return queryOptions({
    queryKey: [...LAB_LISTS, "choices", name, places, every, typed.trim()],
    queryFn: async ({ signal }): Promise<Matches<Choice>> => {
      const found = await Promise.all(
        places.map((p) => fetchOptionMatches(name, p.scope, typed, every, signal)),
      );
      return {
        // The one whose code or whole label is what's typed first, from whichever place.
        items: exactFirst(
          found.flatMap((f, index) => f.items.map((o) => choiceOf(o, places[index]?.group))),
          typed,
          (c) => c.code,
          (c) => c.label,
        ),
        more: found.some((f) => f.more),
      };
    },
    staleTime: 30_000,
  });
}

/** A list's options in `places` for a picker: its first ones, what the draft names, and
 * how to find the rest. */
function useOffered(
  props: InputProps & { list: EntityType },
  places: readonly Place[] | undefined,
): Offered {
  const { list } = props;
  const every = props.everyOption ?? false;
  const first = useQuery({
    ...choicesQuery(list.name, places ?? [], "", every),
    enabled: places !== undefined,
  });
  // A filter's address names its option by HRID alone; a record's draft says what it is.
  const picked = props.draft as Picked | null;
  const lookup =
    picked && !picked.code && first.data && !first.data.items.some((c) => c.hrid === picked.hrid)
      ? [picked.hrid]
      : [];
  const named = useQueries({
    queries: (places ?? []).map((p) => namedOptionsQuery(list.name, p.scope, "hrid", lookup)),
    combine: firstNamed,
  });
  return useMemo(
    (): Offered => ({
      choices: first.data?.items ?? [],
      whole: first.data !== undefined && !first.data.more,
      loading: places === undefined || first.isPending,
      failed: first.isError,
      named: named ? choiceOf(named) : undefined,
      search: (typed) => choicesQuery(list.name, places ?? [], typed, every),
    }),
    [first.data, first.isPending, first.isError, named, list.name, places, every],
  );
}

/** A search's answer, as a picker takes it. */
function asFound(found: Matches<Choice>): Choice[] | Matches<Choice> {
  return found;
}

/** The option the answers name, if one does. */
function firstNamed(answers: UseQueryResult<ListOption[]>[]): ListOption | undefined {
  return answers.flatMap((a) => a.data ?? [])[0];
}

/** A reference to a lab list's option in a project's registry, or a given registry. */
function OptionsIn(props: InputProps & { list: EntityType; scope: ListScope }) {
  const { scope } = props;
  const places = useMemo(() => [{ scope }], [scope]);
  return <OptionChoice {...props} offered={useOffered(props, places)} />;
}

/** Across projects, as the lists of every project filter: every registry's options the
 * reader sees, by registry when there are several, as each registry's are its own. */
function OptionsAcross(props: InputProps & { list: EntityType }) {
  const registries = useQuery(registriesQuery());
  const places = useMemo(() => {
    const seen = registries.data;
    if (!seen) return undefined;
    return seen.map((r) => ({
      scope: { registry: r.id },
      group: seen.length > 1 ? r.name : undefined,
    }));
  }, [registries.data]);
  const offered = useOffered(props, places);
  return (
    <OptionChoice
      {...props}
      offered={registries.isError ? { ...offered, loading: false, failed: true } : offered}
    />
  );
}

/**
 * A lab list's options, as a dropdown: a select of the active ones in the list's order,
 * searched as people type once the list is long (LONG_LIST), by the API once it's longer
 * than its first answer (SHOWN_MATCHES). What the record names already stays offered,
 * marked, though the list doesn't offer it any more: it keeps it unless someone chooses
 * another (ADR 0270).
 */
function OptionChoice(props: InputProps & { list: EntityType; offered: Offered }) {
  const { list, draft, offered } = props;
  const picked = draft as Picked | null;
  const everyOption = props.everyOption ?? false;
  const listed = useMemo(
    () => (picked ? offered.choices.find((c) => names(c, picked)) : undefined),
    [picked, offered.choices],
  );
  const read = picked && offered.named && names(offered.named, picked) ? offered.named : undefined;
  // What it names that isn't offered: an option retired since, which a whole list that
  // doesn't have it says; or, before the options come, or past a long list's first ones,
  // what the record says it is.
  const held = useMemo(
    (): Choice | undefined =>
      picked && !listed && !read
        ? {
            ...picked,
            label: picked.title,
            code: picked.code ?? "",
            ...(picked.retired || !offered.whole || everyOption
              ? {}
              : { retired: "archived" as const }),
          }
        : undefined,
    [picked, listed, read, offered.whole, everyOption],
  );
  const own = listed ? undefined : (read ?? held);
  const choices = useMemo(
    () => (own ? [own, ...offered.choices] : offered.choices),
    [own, offered.choices],
  );
  const chosen = listed ?? own ?? null;
  const none = offered.whole && offered.choices.length === 0;
  const status = offered.loading
    ? LOADING_OPTIONS
    : offered.failed
      ? "Couldn’t load its options. Try again in a moment."
      : none
        ? `There are no ${inSentence(list.label_plural)} to choose yet: the list’s curators add them on its page.`
        : undefined;
  const ready = !offered.loading && !offered.failed;
  if (ready && (!offered.whole || offered.choices.length > LONG_LIST)) {
    return (
      <OptionSearch
        {...props}
        choices={choices}
        chosen={chosen}
        status={status}
        search={offered.whole ? undefined : offered.search}
      />
    );
  }
  return <OptionSelect {...props} choices={choices} chosen={chosen} status={status} />;
}

const LOADING_OPTIONS = "Loading its options…";

interface ChoiceProps extends InputProps {
  list: EntityType;
  choices: Choice[];
  chosen: Choice | null;
  /** Loading, failed or empty: said under it, and it can't be changed meanwhile. */
  status: string | undefined;
}

function chosenDraft(choice: Choice | null): Picked | null {
  if (!choice) return null;
  return {
    id: choice.id,
    hrid: choice.hrid,
    title: choice.title,
    code: choice.code,
    ...(choice.retired ? { retired: choice.retired } : {}),
  };
}

function OptionSelect({
  field,
  choices,
  chosen,
  status,
  onChange,
  error,
  note,
  disabled,
  itemLabel,
  needed,
}: ChoiceProps) {
  const id = useId();
  // Loading is said in the dropdown, not in a line under it: a line that went as the
  // options came would move everything below it, the form's buttons too, as they're
  // pressed. What stays (none to choose, or unreadable) is said under it.
  const loading = status === LOADING_OPTIONS;
  const help =
    [helpText(field, note), loading ? undefined : status].filter(Boolean).join(" ") || undefined;
  const groups = [...new Set(choices.map((c) => c.group ?? ""))];
  const option = (c: Choice) => (
    <option key={c.id} value={c.id} title={c.note}>
      {choiceText(c)}
    </option>
  );
  return (
    <Shell
      id={id}
      label={itemLabel ?? field.label}
      optional={optional(field, needed)}
      error={error}
      help={help}
      hiddenLabel={itemLabel !== undefined}
    >
      <select
        id={id}
        value={chosen?.id ?? ""}
        disabled={(disabled ?? false) || (status !== undefined && !chosen && choices.length === 0)}
        aria-invalid={error ? "true" : undefined}
        aria-describedby={describedBy(error && `${id}-error`, help && `${id}-help`)}
        aria-required={field.required || undefined}
        aria-busy={loading || undefined}
        onChange={(event) => {
          onChange(chosenDraft(choices.find((c) => c.id === event.target.value) ?? null));
        }}
      >
        <option value="">
          {loading && !chosen ? LOADING_OPTIONS : field.required ? "Choose one" : "Not set"}
        </option>
        {groups.length > 1
          ? groups.map((g) => (
              <optgroup key={g} label={g || "Chosen"}>
                {choices.filter((c) => (c.group ?? "") === g).map(option)}
              </optgroup>
            ))
          : choices.map(option)}
        {loading && chosen ? <option disabled>{LOADING_OPTIONS}</option> : null}
      </select>
    </Shell>
  );
}

/** An option as a long list's search lists it: its label, its registry where there are
 * several, and its description, muted. One function, as refOption is. */
function choiceOption(item: Choice) {
  return (
    <>
      <span>{choiceText(item)}</span>
      {item.group ? <span className="muted"> · {item.group}</span> : null}
      {item.note ? <span className="listbox-note">{item.note}</span> : null}
    </>
  );
}

/** A long list's options (ADR 0270): a combo box that narrows them as people type, by
 * label or code, in the list's order. As a reference's search (RecordRefInput), with its
 * keyboard, Escape and list placement: narrowed in the browser when every option came in
 * the first answer, or else found by the API as typed, which gives the first matches
 * (SHOWN_MATCHES) and says when there are more, for a list of thousands. */
function OptionSearch({
  field,
  list,
  choices,
  chosen,
  status,
  search,
  onChange,
  error,
  note,
  disabled,
  itemLabel,
  needed,
}: ChoiceProps & {
  /** The API's search, for a list longer than its first answer; else it's narrowed here. */
  search: Offered["search"] | undefined;
}) {
  const help = [
    helpText(field, note) ??
      `Type to find one of the ${inSentence(list.label_plural)}, by name or code.`,
    status,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <SearchPicker
      label={itemLabel ?? field.label}
      help={help}
      error={error}
      required={field.required}
      optional={optional(field, needed)}
      disabled={disabled}
      hiddenLabel={itemLabel !== undefined}
      value={chosen}
      onChange={(choice) => {
        onChange(chosenDraft(choice));
      }}
      find={
        search
          ? { query: (typed: string) => ({ ...search(typed), select: asFound }) }
          : { options: choices, match: matching }
      }
      textOf={choiceText}
      render={choiceOption}
      emptyText={noOptionMatches}
    />
  );
}

function noOptionMatches(typed: string): string {
  return typed ? `No option matches “${typed}”.` : "No options yet.";
}

/** A person, as a picker shows them: `hrid` holds their email address. */
function personText(picked: Picked): string {
  return picked.hrid && picked.hrid !== picked.title
    ? `${picked.title} (${picked.hrid})`
    : picked.title;
}

/** A person as a picker lists them (see refOption). */
function personOption(item: Picked) {
  return (
    <>
      <span>{item.title}</span>
      {item.hrid && item.hrid !== item.title ? <span className="muted"> {item.hrid}</span> : null}
    </>
  );
}

/** Someone found, as a picker offers them. */
function personPicked(found: {
  items: readonly { id: string; email: string; name: string }[];
}): Picked[] {
  // The first page of who matches: the suggestions are a few, for the text typed.
  return found.items.map((p) => ({ id: p.id, hrid: p.email, title: p.name }));
}

export interface PersonPickerProps {
  label: string;
  projectId: string;
  /** Only those holding this lab role in the project: the field's. */
  role?: string | null | undefined;
  roleLabel?: string | null | undefined;
  value: Picked | null;
  onChange: (picked: Picked | null) => void;
  error?: string | undefined;
  help?: string | undefined;
  required?: boolean;
  /** Its label says it's optional: by default, when it isn't required. */
  optional?: boolean | undefined;
  disabled?: boolean;
  /** In a list: the label screen readers hear, which the page doesn't show. */
  hiddenLabel?: boolean;
}

/**
 * Someone a record can name (ADR 0122): a combo box that finds, as people type, only those
 * who can be named in the project, holding the field's lab role if it has one. Nobody else
 * is listed, so nobody learns who else exists.
 */
export function PersonPicker({
  label,
  projectId,
  role,
  roleLabel,
  value,
  onChange,
  error,
  help,
  required = false,
  optional,
  disabled = false,
  hiddenLabel = false,
}: PersonPickerProps) {
  return (
    <SearchPicker
      label={label}
      help={
        help ??
        (roleLabel
          ? `Type a name or email address: someone with the ${roleLabel} role in this project.`
          : "Type a name or email address: someone in this project.")
      }
      error={error}
      required={required}
      optional={optional}
      disabled={disabled}
      hiddenLabel={hiddenLabel}
      value={value}
      onChange={onChange}
      // The suggestions are only ever those for the text in the box (see nameableQuery),
      // so they don't change as someone moves to choose one.
      find={{
        query: (typed) => ({ ...nameableQuery(projectId, role, typed), select: personPicked }),
      }}
      textOf={personText}
      render={personOption}
      emptyText={nobodyMatches}
    />
  );
}

function nobodyMatches(typed: string): string {
  return typed ? `Nobody here matches “${typed}”.` : "Nobody can be named here yet.";
}

function PersonInput({
  field,
  draft,
  onChange,
  error,
  note,
  disabled,
  projectId,
  itemLabel,
  needed,
}: InputProps) {
  return (
    <PersonPicker
      label={itemLabel ?? field.label}
      projectId={projectId}
      role={field.role}
      roleLabel={field.role_label}
      value={draft as Picked | null}
      onChange={onChange}
      error={error}
      help={helpText(field, note)}
      required={field.required}
      optional={optional(field, needed)}
      disabled={disabled ?? false}
      hiddenLabel={itemLabel !== undefined}
    />
  );
}

/** A type's label in a sentence, with its article: "a protein", "an RNA". */
export function inSentenceLabel(label: string): string {
  const article = /^[aeiou]/i.test(label) ? "an" : "a";
  return `${article} ${inSentence(label)}`;
}

/**
 * What a form's file fields say they take, asked for as the form's page loads: the
 * formats they're named by, and the deployment's upload limit. A file field says them in
 * the help line above its buttons, so words that came after the form would move those
 * buttons as they're pressed. A read that fails is said in place, as before.
 */
export async function loadFileRules(client: QueryClient): Promise<void> {
  const noop = () => undefined;
  await Promise.all([
    client.query(formatsQuery).catch(noop),
    client.query(uploadLimitsQuery).catch(noop),
  ]);
}

/** A file: one uploaded from this computer, or one already in the project. In a list,
 * a chosen file is one line (the list says what it takes, once). */
function FileInput({
  field,
  type,
  draft,
  onChange,
  error,
  note,
  disabled,
  projectId,
  itemLabel,
  needed,
}: InputProps) {
  const id = useId();
  const picked = draft as Picked | null;
  // In a list of files, the rules are its items'.
  const own = propertySchema(type, field.name);
  const schema = own.items ?? own;
  const client = useQueryClient();
  const media = useMedia();
  const allowed = schema["x-iki-media-types"] ?? [];
  const maxSize = schema["x-iki-max-size"];
  const [progress, setProgress] = useState<Progress | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const transfer = useRef<AbortController | null>(null);
  const box = useRef<HTMLFieldSetElement>(null);
  // Set when what has focus here is about to give way to another control: an upload's
  // progress for the chooser, the file for its progress, the chooser for a removed file.
  const refocus = useRef(false);
  const inList = itemLabel !== undefined;
  const help = inList
    ? undefined
    : helpText(
        field,
        [note, takesText({ accepts: allowed, maxSize }, media)].filter(Boolean).join(" "),
      );
  const shownError = problem ?? error;
  const label = itemLabel ?? field.label;

  async function send(file: File, acquiredAt = "") {
    setProblem(null);
    if (!inList) refocus.current = true;
    if (maxSize != null && file.size > maxSize) {
      const said = sizeAgainstLimit(file.size, maxSize);
      setProblem(`${file.name} is ${said.size}: choose one up to ${said.limit}.`);
      onChange(emptyDraft(field));
      return;
    }
    const controller = new AbortController();
    transfer.current = controller;
    // The file this one takes the place of, if this form uploaded it, leaves Files in time.
    if (picked?.id) void discardDraftUpload(picked.id);
    onChange({ id: "", hrid: "", title: file.name, uploading: true });
    try {
      const made = await upload(
        file,
        projectId,
        setProgress,
        controller.signal,
        allowed,
        acquiredAt,
        { draft: true },
      );
      onChange({ id: made.id, hrid: "", title: made.name, size: made.size });
      refreshFor(client, "files uploaded");
    } catch (failure) {
      onChange(emptyDraft(field));
      if (!controller.signal.aborted) setProblem(uploadError(failure));
    } finally {
      transfer.current = null;
      setProgress(null);
    }
  }

  // Leaving the form stops what's still sending.
  useEffect(
    () => () => {
      transfer.current?.abort();
    },
    [],
  );

  // A file chosen with others, in a list: this input sends it.
  const started = useRef<File | null>(null);
  const given = picked?.file;
  useEffect(() => {
    if (given && started.current !== given) {
      started.current = given;
      void send(given, picked.acquiredAt);
    }
    // send is this render's; the file is what matters.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [given]);

  const chosen = picked && !picked.uploading && picked.id ? picked : null;
  const phase = picked?.uploading ? (progress?.phase ?? "starting") : null;
  // Focus goes to what took the place of the control that had it: Cancel while it
  // uploads (the progress while it's checked), then Remove, or the chooser again if it
  // failed. Only when nothing else has taken focus meanwhile.
  useEffect(() => {
    const here = box.current;
    if (!refocus.current || !here) return;
    const active = document.activeElement;
    if (active && active !== document.body && !here.contains(active)) {
      refocus.current = false;
      return;
    }
    const target =
      here.querySelector<HTMLElement>(".upload button") ??
      here.querySelector<HTMLElement>(".upload") ??
      here.querySelector<HTMLElement>(".file-chosen button") ??
      here.querySelector<HTMLElement>('input[type="file"]');
    if (target && target !== active) target.focus();
    if (!phase) refocus.current = false;
  }, [phase, chosen?.id, problem]);

  if (inList && chosen) {
    return (
      <p className="list-input-file">
        <span className="visually-hidden">{label}: </span>
        {chosen.title}
        {chosen.size != null ? <span className="muted"> {formatSize(chosen.size)}</span> : null}
      </p>
    );
  }

  return (
    <fieldset
      ref={box}
      className={shownError ? "field field-invalid" : "field"}
      aria-describedby={describedBy(shownError && `${id}-error`, !inList && `${id}-help`)}
      disabled={disabled}
    >
      <legend className={inList ? "visually-hidden" : undefined}>
        {label}
        {optional(field, needed) && !inList ? <span className="optional"> (optional)</span> : null}
      </legend>
      {shownError ? (
        <p className="field-error" id={`${id}-error`}>
          {shownError}
        </p>
      ) : null}
      {inList ? null : (
        // A list says the upload limit once, for all its files.
        <p className="field-help" id={`${id}-help`}>
          {help}
          {help ? " " : null}
          <UploadLimit fieldMax={maxSize} />
        </p>
      )}
      {/* Said when a file is chosen, or once its upload is checked. */}
      <p className="visually-hidden" role="status">
        {chosen ? `Chosen: ${chosen.title}` : ""}
      </p>
      {picked?.uploading && progress ? (
        <div className="upload" tabIndex={-1}>
          {/* Screen readers hear each step, not every percent. */}
          <p className="visually-hidden" role="status">
            {progressLabel(progress, picked.title)}
          </p>
          <p aria-hidden="true">
            <UploadStatus name={picked.title} progress={progress} />
          </p>
          {progress.phase === "checking" || progress.phase === "scanning" ? (
            <progress aria-label={progressLabel(progress, picked.title)} />
          ) : (
            <progress
              aria-label={`${progress.phase === "hashing" ? "Reading" : "Uploading"} ${picked.title}`}
              max={progress.total || 1}
              value={progress.done}
            />
          )}
          {progress.phase !== "checking" && progress.phase !== "scanning" ? (
            <Button
              variant="quiet"
              label={`Cancel uploading ${picked.title}`}
              onClick={() => {
                transfer.current?.abort();
              }}
            >
              Cancel
            </Button>
          ) : null}
        </div>
      ) : (
        <div className="file-choice">
          {chosen ? (
            <p className="file-chosen">
              <span className="visually-hidden">Chosen: </span>
              <span className="file-chosen-name">{chosen.title}</span>
              {chosen.size != null ? (
                <span className="muted"> {formatSize(chosen.size)}</span>
              ) : null}
              <Button
                variant="quiet"
                label={`Remove ${chosen.title}`}
                onClick={() => {
                  setProblem(null);
                  refocus.current = true;
                  void discardDraftUpload(chosen.id);
                  onChange(emptyDraft(field));
                }}
              >
                Remove
              </Button>
            </p>
          ) : null}
          <div className="field-sub">
            <label htmlFor={`${id}-upload`}>{chosen ? "Upload another" : "Upload a file"}</label>
            <input
              id={`${id}-upload`}
              type="file"
              accept={media.accept(allowed)}
              aria-invalid={shownError ? "true" : undefined}
              aria-describedby={describedBy(shownError && `${id}-error`)}
              onChange={(event) => {
                const chosen = event.target.files?.[0];
                event.target.value = "";
                if (chosen) void send(chosen);
              }}
            />
          </div>
          <div className="field-sub">
            <Button
              onClick={() => {
                setPicking(true);
              }}
            >
              {chosen ? "Choose another already here" : "Or choose one already here"}
            </Button>
          </div>
        </div>
      )}
      <FilePicker
        isOpen={picking}
        onClose={() => {
          setPicking(false);
        }}
        projectId={projectId}
        label={label}
        takes={{ accepts: allowed, maxSize }}
        chosen={chosen ? [chosen.id] : []}
        onChoose={([file]) => {
          if (!file) return;
          setProblem(null);
          if (chosen && chosen.id !== file.id) void discardDraftUpload(chosen.id);
          onChange({ id: file.id, hrid: "", title: file.name, size: file.size });
        }}
        onUpload={([file], acquiredAt) => {
          if (file) void send(file, acquiredAt);
        }}
      />
    </fieldset>
  );
}

function ListInput(props: InputProps) {
  const { field, draft, onChange, error, note, disabled, type, needed } = props;
  const id = useId();
  const items = draft as Draft[];
  const item: FieldDef = { ...field, type: field.items ?? "string", required: false };
  const rows = field.items === "row";
  const noun = rows ? "row" : "item";
  const files = field.items === "file";
  const media = useMedia(files);
  const itemSchema = propertySchema(type, field.name).items ?? {};
  const takes = {
    accepts: itemSchema["x-iki-media-types"] ?? [],
    maxSize: itemSchema["x-iki-max-size"],
  };
  // What each file may be, said once for the list rather than for each file.
  const help = helpText(
    field,
    [note, files ? takesText(takes, media) : ""].filter(Boolean).join(" "),
  );
  // Items change one by one as their files finish uploading, so each change starts from
  // the list as the last one left it, not as this render saw it.
  const latest = useRef(items);
  useLayoutEffect(() => {
    latest.current = items;
  }, [items]);
  const change = (next: Draft[]) => {
    latest.current = next;
    onChange(next);
  };
  const most = propertySchema(type, field.name).maxItems;
  const [tooMany, setTooMany] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  /** Files chosen from this computer: each item's input uploads its own. */
  const addFiles = (chosen: File[], acquiredAt = "") => {
    const room = most == null ? chosen.length : most - latest.current.length;
    if (chosen.length > room) {
      setTooMany(
        `${field.label} takes at most ${String(most)} files: choose ${
          room > 0 ? `up to ${String(room)} more` : "none more, or remove some"
        }.`,
      );
      return;
    }
    setTooMany(null);
    change([
      ...latest.current,
      ...chosen.map((f) => ({
        id: "",
        hrid: "",
        title: f.name,
        uploading: true,
        file: f,
        acquiredAt,
      })),
    ]);
  };
  const shownError = tooMany ?? error;
  const list = useRef<HTMLDivElement>(null);
  const focusItem = (index: number) => {
    // After React draws the new row.
    requestAnimationFrame(() => {
      list.current
        ?.querySelectorAll<HTMLElement>("[data-list-item]")
        [index]?.querySelector<HTMLElement>("input, select, textarea")
        ?.focus();
    });
  };
  return (
    <fieldset
      className={shownError ? "field field-invalid" : "field"}
      aria-describedby={describedBy(
        shownError && `${id}-error`,
        (help !== undefined || files) && `${id}-help`,
      )}
    >
      <legend>
        {field.label}
        {optional(field, needed) ? <span className="optional"> (optional)</span> : null}
      </legend>
      {shownError ? (
        <p className="field-error" id={`${id}-error`}>
          {shownError}
        </p>
      ) : null}
      {help !== undefined || files ? (
        <p className="field-help" id={`${id}-help`}>
          {help}
          {files ? (
            <>
              {help ? " " : null}
              <UploadLimit fieldMax={takes.maxSize} />
            </>
          ) : null}
        </p>
      ) : null}
      <div className="list-input" ref={list}>
        {items.map((d, index) => (
          // Items have no identity but their place in the list.
          <div className="list-input-item" data-list-item key={index}>
            <FieldInput
              {...props}
              field={item}
              draft={d}
              error={rows ? props.errors?.[`values/${field.name}/${String(index)}`] : undefined}
              note={undefined}
              needed={undefined}
              itemLabel={`${field.label}, ${noun} ${String(index + 1)}`}
              path={`values/${field.name}/${String(index)}`}
              onChange={(next) => {
                change(latest.current.map((old, i) => (i === index ? next : old)));
              }}
            />
            <Button
              variant="quiet"
              disabled={disabled ?? false}
              label={
                files && (d as Picked | null)?.id
                  ? `Remove ${(d as Picked).title}`
                  : `Remove ${field.label}, ${noun} ${String(index + 1)}`
              }
              onClick={() => {
                setTooMany(null);
                const removed = files ? (d as Picked | null)?.id : undefined;
                if (removed) void discardDraftUpload(removed);
                change(latest.current.filter((_, i) => i !== index));
                focusItem(Math.max(0, index - 1));
              }}
            >
              Remove
            </Button>
          </div>
        ))}
      </div>
      <div className="list-input-add">
        <Button
          disabled={disabled ?? false}
          label={rows ? `Add a row to ${field.label}` : `Add ${field.label}`}
          onClick={() => {
            change([...latest.current, newItem(field, type)]);
            focusItem(items.length);
          }}
        >
          Add
        </Button>
        {files ? (
          <div className="field-sub">
            <label htmlFor={`${id}-several`}>Or upload several at once</label>
            <input
              id={`${id}-several`}
              type="file"
              multiple
              disabled={disabled ?? false}
              accept={media.accept(takes.accepts)}
              onChange={(event) => {
                const chosen = [...(event.target.files ?? [])];
                event.target.value = "";
                if (chosen.length) addFiles(chosen);
              }}
            />
          </div>
        ) : null}
        {files ? (
          <Button
            disabled={disabled ?? false}
            onClick={() => {
              setPicking(true);
            }}
          >
            Choose files already here
          </Button>
        ) : null}
      </div>
      {files ? (
        <FilePicker
          isOpen={picking}
          onClose={() => {
            setPicking(false);
          }}
          projectId={props.projectId}
          label={field.label}
          takes={takes}
          multiple
          room={most == null ? undefined : Math.max(0, most - items.length)}
          chosen={items.flatMap((d) => ((d as Picked | null)?.id ? [(d as Picked).id] : []))}
          onChoose={(picked) => {
            setTooMany(null);
            change([
              ...latest.current,
              ...picked.map((f) => ({ id: f.id, hrid: "", title: f.name, size: f.size })),
            ]);
          }}
          onUpload={addFiles}
        />
      ) : null}
    </fieldset>
  );
}
