/**
 * The feature editor: a sequence's hand annotation changed a feature at a time, from its
 * sequence viewer, its record's Features table and map, or its edit form, as Benchling's
 * and SnapGene's editors change theirs. A feature is added over the bases selected, or by
 * typing where it lies, and edited or removed from where it's shown.
 *
 * From the viewer and the record page each change is saved at once, as one edit of the
 * record's features: from the revision the person read (If-Match), with their reason where
 * Iki asks for one, so it's a revision with who and why, as every edit is. If someone else
 * saved meanwhile, nothing of theirs is overwritten: the dialog says so, the page reads
 * their change, and the person saves again from it. In the edit form a change is made to
 * the form's features, saved with the rest of the form.
 */

import { isStale, unwrap } from "@ikisci/sdk";
import { useQueryClient } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
  type SubmitEvent,
} from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";

import { fieldErrors, iki, problemOf, useApiMutation } from "./api";
import {
  CORRECTION_HELP,
  changeReason,
  lapseText,
  MISSING_REASON,
  pendingSignatures,
  type ChangeReason,
} from "./change-reasons";
import { ENTITIES, entityQuery, recordSearch, type Entity, type EntityType } from "./entities";
import {
  FEATURE_TYPES,
  boundsOf,
  canEditFeatures,
  checkFeature,
  draftOf,
  featureList,
  featureShape,
  featuresViewer,
  findFeature,
  newDraft,
  placedByParts,
  withFeature,
  withoutFeature,
  type Bounds,
  type FeatureDraft,
  type FeatureEditRequest,
  type FeatureErrors,
  type FeatureShape,
  type Strand,
} from "./features";
import { useForm } from "./forms";
import { changedProblem, useRevisioned, type IfMatch } from "./revisioned";
import { locationText, readFeatures } from "./sequence";
import {
  Button,
  ConfirmDialog,
  ErrorSummary,
  FieldError,
  RadioField,
  TextField,
  useMessages,
} from "./ui";

const STRAND_LABELS: Record<Strand, string> = {
  forward: "Forward",
  reverse: "Reverse",
  none: "None",
};

/** A feature as people read it: its name, or its type and place in the list. */
export function featureLabel(item: unknown, index: number): string {
  const { type, name } = draftOf(item);
  return name || `${type || "Feature"} ${String(index + 1)}`;
}

/** Where a feature lies, in GenBank's words (146..469, join(…)), as the viewer says it. */
function whereOf(item: unknown, bounds: Bounds): string | null {
  if (bounds.length === null) return null;
  const [read] = readFeatures([item], bounds.length);
  return read ? locationText(read) : null;
}

// --- The dialog ---------------------------------------------------------------------

function describedBy(...ids: (string | false | undefined)[]): string | undefined {
  return ids.filter(Boolean).join(" ") || undefined;
}

/** A field of the dialog's own: a feature's type, from common keys or typed, or a position. */
function InputField({
  label,
  value,
  onChange,
  error,
  help,
  list,
  numeric = false,
  takesFocus = false,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  error: string | undefined;
  help?: string | undefined;
  /** The suggestions it offers as it's typed in (a native combo box), by ID. */
  list?: string;
  numeric?: boolean;
  /** The field the person just asked for, as the dialog opens. */
  takesFocus?: boolean;
}) {
  const id = useId();
  return (
    <div className={error ? "field field-invalid" : "field"}>
      <label htmlFor={id}>{label}</label>
      <FieldError id={`${id}-error`} error={error} />
      <input
        id={id}
        type="text"
        value={value}
        required
        list={list}
        autoComplete="off"
        spellCheck={false}
        inputMode={numeric ? "numeric" : undefined}
        className={numeric ? "input-number" : undefined}
        // eslint-disable-next-line jsx-a11y/no-autofocus -- the field the dialog opened for
        autoFocus={takesFocus}
        aria-invalid={error ? "true" : undefined}
        aria-describedby={describedBy(error && `${id}-error`, help && `${id}-help`)}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
      {help ? (
        <p className="field-help" id={`${id}-help`}>
          {help}
        </p>
      ) : null}
    </div>
  );
}

const count = new Intl.NumberFormat();

interface DialogProps {
  title: string;
  submitLabel: string;
  busyText: string;
  initial: FeatureDraft;
  /** Its place and strand are its parts': only its type and name are edited here. */
  placed: boolean;
  /** Where it lies, for one placed by its parts. */
  where: string | null;
  shape: FeatureShape;
  bounds: Bounds;
  /** A new feature: the list must have room for it. */
  adding: boolean;
  listed: number;
  /** Saved at once, with a reason, as an edit of the record: none in the edit form. */
  reason: Asked | null;
  busy: boolean;
  /** What it says above its fields: that it changed meanwhile, or what Iki refused. */
  notice: ReactNode;
  /** Nothing can be saved: the feature was changed or removed meanwhile. */
  blocked?: boolean;
  onSubmit: (draft: FeatureDraft, reason: string) => void;
  onCancel: () => void;
}

/** The reason a change saved at once asks for (ADR 0392). */
interface Asked {
  /** Why it needs one, or null when it's optional. */
  why: ChangeReason | null;
  /** What a lapse says: the signatures given on the record's revision. */
  lapse?: string | undefined;
  /** Iki refused it for want of a reason: the refusal, said on the field. */
  refused?: unknown;
}

/** What the record says a change of `field` needs, as `entity` was read: a feature added to
 * an empty list is a first fill. A features field is JSON, one value to Iki, so adding a
 * feature to those saved changes a saved value (ADR 0392). */
function askedOf(entity: Entity, field: string, refused: unknown): Asked {
  const why = changeReason(entity, [field]);
  const asked = fieldErrors(refused ? problemOf(refused) : undefined)["reason"] !== undefined;
  return {
    why,
    lapse: why === "lapse" ? lapseText(pendingSignatures(entity)) : undefined,
    refused: asked ? refused : undefined,
  };
}

/** The Reason field of a change saved at once, with what it needs said above it. */
function ReasonField({
  asked,
  value,
  onChange,
  error,
}: {
  asked: Asked;
  value: string;
  onChange: (value: string) => void;
  error: string | undefined;
}) {
  return (
    <>
      {asked.lapse ? (
        <div className="alert alert-warning" role="alert">
          <p>{asked.lapse}</p>
        </div>
      ) : null}
      <TextField
        label="Reason"
        value={value}
        onChange={onChange}
        error={error}
        maxLength={2000}
        optional={asked.why === null && error === undefined}
        multiline
        help={
          asked.why === "correction"
            ? CORRECTION_HELP
            : "Why, for the record. It’s kept in its history."
        }
      />
    </>
  );
}

/** Adds a feature or edits one: its type, name, where it lies and its strand. */
export function FeatureDialog(props: DialogProps) {
  const { title, initial, placed, shape, bounds, reason: asked, busy, onCancel } = props;
  const [draft, setDraft] = useState(initial);
  const [reason, setReason] = useState("");
  // A refusal for want of a reason is said on the Reason field, which takes focus.
  const form = useForm(asked?.refused ?? null, busy);
  const [listError, setListError] = useState<string>();
  const types = useId();
  const set = (key: keyof FeatureDraft) => (value: string) => {
    setDraft((d) => ({ ...d, [key]: value }));
  };
  const errors = form.errors as FeatureErrors & { reason?: string };
  const length = bounds.length === null ? null : count.format(bounds.length);
  const strands = shape.strands.map((s) => ({ value: s, label: STRAND_LABELS[s] }));

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    // Its own form, never the edit form it's opened from: React passes events up through
    // the portal it's drawn in.
    event.stopPropagation();
    if (busy || props.blocked) return;
    const { list, ...found } = checkFeature(draft, shape, bounds, {
      placed,
      adding: props.adding,
      listed: props.listed,
    });
    setListError(list);
    const checks: Record<string, string | undefined> = { ...found };
    if (asked?.why && !reason.trim()) checks["reason"] = MISSING_REASON[asked.why];
    if (!form.validate(checks) || list) return;
    props.onSubmit(draft, reason.trim());
  }

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable={!busy}
      onOpenChange={(open) => {
        if (!open) onCancel();
      }}
    >
      <Modal className="dialog feature-dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            {title}
          </Heading>
          {props.notice}
          {listError ? <ErrorSummary message={listError} /> : form.alert}
          <form {...form.props} onSubmit={submit}>
            <InputField
              label="Type"
              value={draft.type}
              onChange={set("type")}
              error={errors.type}
              list={types}
              takesFocus
              help="Pick a GenBank feature key, such as CDS or promoter, or type your own."
            />
            <datalist id={types}>
              {FEATURE_TYPES.map((t) => (
                <option key={t.key} value={t.key} label={t.label} />
              ))}
            </datalist>
            {shape.nameMax !== null ? (
              <TextField
                label="Name"
                value={draft.name}
                onChange={set("name")}
                error={errors.name}
                optional
                maxLength={shape.nameMax}
              />
            ) : null}
            {placed ? (
              <p className="muted">
                It lies {props.where ? `at ${props.where}` : "where its parts say"}, in parts with
                their own strands, so where it lies can’t be changed here. Its parts and other
                details are kept as they are.
              </p>
            ) : (
              <>
                <div className="feature-place">
                  <InputField
                    label="Start"
                    value={draft.start}
                    onChange={set("start")}
                    error={errors.start}
                    numeric
                    help={
                      length
                        ? `Its first ${bounds.noun === "bases" ? "base" : "residue"}, from 1 to ${length}.`
                        : `Its first ${bounds.noun === "bases" ? "base" : "residue"}, counting from 1.`
                    }
                  />
                  <InputField
                    label="End"
                    value={draft.end}
                    onChange={set("end")}
                    error={errors.end}
                    numeric
                    help={
                      bounds.circular
                        ? "Its last. Before the start, it runs across the origin."
                        : "Its last, the same as the start or after it."
                    }
                  />
                </div>
                {strands.length ? (
                  <RadioField
                    label="Strand"
                    value={draft.strand}
                    onChange={(strand) => {
                      setDraft((d) => ({ ...d, strand }));
                    }}
                    options={strands}
                    error={errors.strand}
                  />
                ) : null}
              </>
            )}
            {asked ? (
              <ReasonField
                asked={asked}
                value={reason}
                onChange={setReason}
                error={errors.reason}
              />
            ) : (
              <p className="muted">It’s saved with the record’s other changes.</p>
            )}
            <div className="actions">
              <Button
                type="submit"
                variant="primary"
                busy={busy}
                busyText={props.busyText}
                disabled={props.blocked ?? false}
              >
                {props.submitLabel}
              </Button>
              <Button variant="quiet" onClick={onCancel} disabled={busy}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

// --- Saving at once, from the viewer and the record page ------------------------------

/** What's being done: adding one over a range, or editing or removing the one at `index`,
 * as it was read when it was asked for. */
type Doing =
  | { kind: "add"; start: number | null; end: number | null }
  | { kind: "edit"; index: number; feature: unknown }
  | { kind: "remove"; index: number; feature: unknown };

export interface FeatureEditor {
  /** The reader may change the record's features now. */
  editable: boolean;
  /** Opens the dialog for a request, from the viewer or a table. */
  request: (request: FeatureEditRequest) => void;
  /** The dialog, while one's open: to put anywhere on the page. */
  dialog: ReactNode;
}

interface SavedFeature {
  action: "edit" | "remove";
  index: number;
  revision: number;
}

/**
 * Editing `entity`'s features in `field`, saved at once: whether the reader may, and the
 * dialog a request opens. `focusAfterSave` is called after the dialog closes and the saved
 * revision is drawn, so focus can go back to the edited row or the row after a removal.
 */
export function useFeatureEditor(
  entity: Entity,
  type: EntityType | undefined,
  field: string | null | undefined,
  focusAfterSave?: (index: number, action: SavedFeature["action"]) => void,
): FeatureEditor {
  const viewer = type ? featuresViewer(type) : null;
  const editable = Boolean(
    type && viewer && field && viewer.features === field && canEditFeatures(entity, type, field),
  );
  const [doing, setDoing] = useState<Doing | null>(null);
  const [saved, setSaved] = useState<SavedFeature | null>(null);
  const focus = useRef(focusAfterSave);
  useEffect(() => {
    focus.current = focusAfterSave;
  }, [focusAfterSave]);
  const shows = saved !== null && entity.revision >= saved.revision;
  useEffect(() => {
    if (!shows) return;
    // Once the dialog has gone and given focus back.
    const frame = requestAnimationFrame(() => {
      setSaved(null);
      focus.current?.(saved.index, saved.action);
    });
    return () => {
      cancelAnimationFrame(frame);
    };
  }, [shows, saved]);
  const values = entity.values;
  const request = useCallback(
    (r: FeatureEditRequest) => {
      if (!field) return;
      if (r.action === "add") {
        setDoing({ kind: "add", start: r.start, end: r.end });
        return;
      }
      const list = featureList(values[field]);
      if (r.index < 0 || r.index >= list.length) return;
      const feature: unknown = list[r.index];
      setDoing(
        r.action === "edit"
          ? { kind: "edit", index: r.index, feature }
          : { kind: "remove", index: r.index, feature },
      );
    },
    [field, values],
  );
  const close = () => {
    setDoing(null);
  };
  let dialog: ReactNode = null;
  if (doing && editable && type && viewer && field) {
    const shared = { entity, type, field, bounds: boundsOf(entity.values, viewer), onClose: close };
    dialog =
      doing.kind === "remove" ? (
        <RemoveFeature
          {...shared}
          doing={doing}
          onRemoved={(revision) => {
            setDoing(null);
            setSaved({ action: "remove", index: doing.index, revision });
          }}
        />
      ) : (
        <SaveFeature
          {...shared}
          doing={doing}
          onEdited={(index, revision) => {
            setDoing(null);
            setSaved({ action: "edit", index, revision });
          }}
        />
      );
  }
  return { editable, request, dialog };
}

interface Saving {
  entity: Entity;
  type: EntityType;
  field: string;
  bounds: Bounds;
  onClose: () => void;
}

/** The PATCH a change of features is: the whole list, from the revision read. */
function useSaveFeatures(entity: Entity, field: string) {
  return useApiMutation(async (sent: { list: unknown[]; reason: string; header: IfMatch }) =>
    unwrap(
      await iki.PATCH("/api/v1/entities/{ref}", {
        params: { path: { ref: entity.id }, header: sent.header },
        body: { values: { [field]: sent.list }, reason: sent.reason },
      }),
    ),
  );
}

/** What Iki refused a change with, all of it: its errors point into the list, not at the
 * dialog's fields. */
function refusal(error: unknown): string | undefined {
  if (!error || isStale(error)) return undefined;
  const problem = problemOf(error);
  const details = (problem.errors ?? []).map((e) => e.detail);
  return [problem.detail, ...details].filter(Boolean).join(" ");
}

const CHANGED =
  "Someone else saved it while this was open, so nothing was saved yet. The page now shows their change: check it, then save again.";

const GONE =
  "Someone else changed or removed this feature while this was open, so it can’t be saved. Close this and look at it again.";

function SaveFeature({
  entity,
  type,
  field,
  bounds,
  doing,
  onClose,
  onEdited,
}: Saving & {
  doing: Exclude<Doing, { kind: "remove" }>;
  onEdited: (index: number, revision: number) => void;
}) {
  const { say } = useMessages();
  const client = useQueryClient();
  const save = useSaveFeatures(entity, field);
  const rev = useRevisioned(entity, { error: save.error, refresh: ENTITIES });
  const shape = featureShape(type, field);
  const read = featureList(rev.read.values[field]);
  const editing = doing.kind === "edit";
  // Where the feature is in what was read, which someone else may have changed.
  const at = editing ? findFeature(read, doing.index, doing.feature) : null;
  const gone = editing && at === null;
  const [initial] = useState(() =>
    doing.kind === "edit" ? draftOf(doing.feature) : newDraft(doing),
  );
  const name = editing ? featureLabel(doing.feature, doing.index) : "";
  const asked = askedOf(rev.read, field, save.error);
  // Said on the Reason field when that's what Iki refused it for.
  const problem = asked.refused ? undefined : refusal(save.error);
  return (
    <FeatureDialog
      title={editing ? `Edit ${name}` : `Add a feature to ${entity.title}`}
      submitLabel={editing ? "Save" : "Add feature"}
      busyText="Saving…"
      initial={initial}
      placed={editing && placedByParts(doing.feature)}
      where={editing ? whereOf(doing.feature, bounds) : null}
      shape={shape}
      bounds={bounds}
      adding={!editing}
      listed={read.length}
      reason={asked}
      busy={save.isPending || rev.rereading}
      blocked={gone}
      notice={
        gone ? (
          <div className="alert alert-warning" role="alert">
            <p>{GONE}</p>
          </div>
        ) : rev.changed ? (
          <div className="alert alert-warning" role="alert">
            <p>{CHANGED}</p>
          </div>
        ) : problem ? (
          <ErrorSummary message={problem} pending={save.isPending} />
        ) : null
      }
      onSubmit={(draft, reason) => {
        rev.submit((header, from) => {
          const list = featureList(from.values[field]);
          const index =
            doing.kind === "edit" ? findFeature(list, doing.index, doing.feature) : null;
          if (doing.kind === "edit" && index === null) return;
          const next = withFeature(list, index, draft, shape);
          save.mutate(
            { list: next.list, reason, header },
            {
              onSuccess: (saved) => {
                client.setQueryData(
                  entityQuery(saved.hrid, recordSearch(saved).project).queryKey,
                  saved,
                );
                if (editing) onEdited(next.index, saved.revision);
                else onClose();
                const label = featureLabel(next.list[next.index], next.index);
                say(
                  `${editing ? "Saved" : "Added"} ${label}. Saved revision ${String(saved.revision)} of ${saved.hrid}.`,
                );
              },
            },
          );
        });
      }}
      onCancel={onClose}
    />
  );
}

function RemoveFeature({
  entity,
  field,
  bounds,
  doing,
  onClose,
  onRemoved,
}: Saving & {
  doing: Extract<Doing, { kind: "remove" }>;
  onRemoved: (revision: number) => void;
}) {
  const { say } = useMessages();
  const client = useQueryClient();
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const save = useSaveFeatures(entity, field);
  const rev = useRevisioned(entity, { error: save.error, refresh: ENTITIES });
  const read = featureList(rev.read.values[field]);
  const gone = findFeature(read, doing.index, doing.feature) === null;
  const name = featureLabel(doing.feature, doing.index);
  const where = whereOf(doing.feature, bounds);
  const asked = askedOf(rev.read, field, save.error);
  const refused = asked.refused ? fieldErrors(problemOf(save.error))["reason"] : undefined;
  const problem = refused ? undefined : refusal(save.error);
  // Focus goes to the reason it needs, as a form's first problem takes it.
  const reasonBox = useRef<HTMLDivElement>(null);
  const [tries, setTries] = useState(0);
  useEffect(() => {
    if (tries || refused) reasonBox.current?.querySelector<HTMLElement>("textarea")?.focus();
  }, [tries, refused, save.error]);
  return (
    <ConfirmDialog
      isOpen
      title={`Remove ${name}?`}
      confirmLabel="Remove"
      busy={save.isPending || rev.rereading}
      confirmDisabled={gone}
      problem={
        gone
          ? changedProblem(GONE)
          : rev.changed
            ? changedProblem(CHANGED)
            : problem
              ? { ...problemOf(save.error), detail: problem, errors: [] }
              : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        if (asked.why && !reason.trim()) {
          setMissing(true);
          setTries((n) => n + 1);
          return;
        }
        rev.submit((header, from) => {
          const list = featureList(from.values[field]);
          const index = findFeature(list, doing.index, doing.feature);
          if (index === null) return;
          save.mutate(
            { list: withoutFeature(list, index), reason: reason.trim(), header },
            {
              onSuccess: (saved) => {
                client.setQueryData(
                  entityQuery(saved.hrid, recordSearch(saved).project).queryKey,
                  saved,
                );
                onRemoved(saved.revision);
                say(`Removed ${name}. Saved revision ${String(saved.revision)} of ${saved.hrid}.`);
              },
            },
          );
        });
      }}
    >
      <p>
        {name}
        {where ? ` (${draftOf(doing.feature).type}, ${where})` : ""} is removed from {entity.hrid}’s
        features. Its earlier revisions keep it.
      </p>
      <div ref={reasonBox}>
        <ReasonField
          asked={asked}
          value={reason}
          onChange={(value) => {
            setReason(value);
            setMissing(false);
          }}
          error={refused ?? (missing && asked.why ? MISSING_REASON[asked.why] : undefined)}
        />
      </div>
    </ConfirmDialog>
  );
}

// --- In the edit form -----------------------------------------------------------------

/** What a form's features field is placed against, from the form's other fields. */
export interface FeaturesContext {
  shape: FeatureShape;
  bounds: Bounds;
}

/** A form's features field's context: from the type's sequence viewer that names it, and
 * the bases and topology typed in the form. None for any other field. */
export function featuresContext(
  type: EntityType,
  field: string,
  drafts: Record<string, unknown>,
): FeaturesContext | undefined {
  const viewer = featuresViewer(type);
  if (viewer?.features !== field) return undefined;
  const bases = drafts[viewer.sequence];
  const values = {
    [viewer.sequence]: typeof bases === "string" ? bases.trim() : "",
    ...(viewer.topology ? { [viewer.topology]: drafts[viewer.topology] } : {}),
  };
  return { shape: featureShape(type, field), bounds: boundsOf(values, viewer) };
}

/** The form's features as typed, if they read as a list. */
function readDraft(text: string): unknown[] | null {
  if (!text.trim()) return [];
  try {
    const value: unknown = JSON.parse(text);
    return Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}

/**
 * A features field in a form: its features listed, each edited or removed and one added
 * with the feature dialog, and the whole of it as JSON behind a disclosure, for qualifiers
 * and parts. Both change the same draft, the field's JSON, which the form saves.
 */
export function FeaturesInput({
  id,
  label,
  help,
  error,
  required,
  disabled,
  text,
  onChange,
  context,
}: {
  id: string;
  label: string;
  help: string | undefined;
  error: string | undefined;
  required: boolean;
  disabled: boolean;
  text: string;
  onChange: (text: string) => void;
  context: FeaturesContext;
}) {
  const list = readDraft(text);
  const [doing, setDoing] = useState<{ index: number | null } | null>(null);
  const [said, setSaid] = useState("");
  const [open, setOpen] = useState(list === null);
  const { shape, bounds } = context;
  const write = (next: unknown[]) => {
    onChange(next.length ? JSON.stringify(next, null, 2) : "");
  };
  const focusRow = (index: number) => {
    requestAnimationFrame(() => {
      const edit = (at: number) => document.getElementById(`${id}-edit-${String(at)}`);
      (edit(index) ?? edit(index - 1) ?? document.getElementById(`${id}-add`))?.focus();
    });
  };
  const describe = describedBy(error && `${id}-error`, help && `${id}-help`);
  return (
    <fieldset
      className={error ? "field features-input field-invalid" : "field features-input"}
      aria-describedby={describe}
    >
      <legend>
        {label}
        {required ? null : <span className="optional"> (optional)</span>}
      </legend>
      {error ? (
        <p className="field-error" id={`${id}-error`}>
          {error}
        </p>
      ) : null}
      {help ? (
        <p className="field-help" id={`${id}-help`}>
          {help}
        </p>
      ) : null}
      {list === null ? (
        <p className="muted">
          Its JSON below isn’t a list of features, so they can’t be listed. Correct it there.
        </p>
      ) : list.length ? (
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrollable region
        <div className="feature-table" tabIndex={0} role="group" aria-label={`${label}, listed`}>
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Feature</th>
                <th scope="col">Type</th>
                <th scope="col" className="numeric">
                  Start
                </th>
                <th scope="col" className="numeric">
                  End
                </th>
                <th scope="col">Strand</th>
                <th scope="col">
                  <span className="visually-hidden">Change</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {list.map((item, index) => {
                const d = draftOf(item);
                const name = featureLabel(item, index);
                return (
                  <tr key={index}>
                    <td>{name}</td>
                    <td className="muted">{d.type}</td>
                    <td className="numeric">{d.start}</td>
                    <td className="numeric">{d.end}</td>
                    <td>{placedByParts(item) ? "in parts" : STRAND_LABELS[d.strand]}</td>
                    <td className="feature-change">
                      <button
                        type="button"
                        className="button button-quiet"
                        id={`${id}-edit-${String(index)}`}
                        aria-label={`Edit ${name}`}
                        disabled={disabled}
                        onClick={() => {
                          setDoing({ index });
                        }}
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        className="button button-quiet"
                        aria-label={`Remove ${name}`}
                        disabled={disabled}
                        onClick={() => {
                          write(withoutFeature(list, index));
                          setSaid(`Removed ${name}. It goes when you save.`);
                          focusRow(index);
                        }}
                      >
                        Remove
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">No features yet.</p>
      )}
      <p>
        <button
          type="button"
          className="button"
          id={`${id}-add`}
          disabled={disabled || list === null}
          onClick={() => {
            setDoing({ index: null });
          }}
        >
          Add feature
        </button>
      </p>
      <p className="visually-hidden" role="status">
        {said}
      </p>
      <details
        className="disclosure features-json"
        open={open}
        onToggle={(event) => {
          setOpen(event.currentTarget.open);
        }}
      >
        <summary>Edit as JSON</summary>
        <label htmlFor={id} className="visually-hidden">
          {label}, as JSON
        </label>
        <textarea
          id={id}
          rows={8}
          className="input-code"
          spellCheck={false}
          value={text}
          disabled={disabled}
          aria-invalid={error ? "true" : undefined}
          aria-describedby={describe}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        />
      </details>
      {doing && list ? (
        <FeatureDialog
          title={
            doing.index === null
              ? `Add a feature`
              : `Edit ${featureLabel(list[doing.index], doing.index)}`
          }
          submitLabel={doing.index === null ? "Add feature" : "Update feature"}
          busyText="Saving…"
          initial={
            doing.index === null ? newDraft({ start: null, end: null }) : draftOf(list[doing.index])
          }
          placed={doing.index !== null && placedByParts(list[doing.index])}
          where={doing.index === null ? null : whereOf(list[doing.index], bounds)}
          shape={shape}
          bounds={bounds}
          adding={doing.index === null}
          listed={list.length}
          reason={null}
          busy={false}
          notice={null}
          onSubmit={(draft) => {
            const next = withFeature(list, doing.index, draft, shape);
            write(next.list);
            setDoing(null);
            setSaid(
              `${doing.index === null ? "Added" : "Updated"} ${featureLabel(next.list[next.index], next.index)}. It’s saved when you save.`,
            );
          }}
          onCancel={() => {
            setDoing(null);
          }}
        />
      ) : null}
    </fieldset>
  );
}
