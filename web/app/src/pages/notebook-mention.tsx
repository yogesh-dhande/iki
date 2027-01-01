/**
 * Records in an entry (ADR 0335): a mention in its text, which reads as its target's name
 * and ID, links to it and shows a card on hover or focus; a record block, which shows a
 * record's key values and files, a worker run's status, times and verified outputs, or a
 * file, as it is while the entry is written and as it was pinned once it's signed; and
 * finding what to mention or show.
 *
 * Each reads its target from the page's references (`ReferencesContext`), which Iki
 * resolved for this reader: one they can't open is a plain reference, with nothing of it
 * shown.
 */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useCallback, useEffect, useId, useMemo, useState, type ReactNode } from "react";

import { formatSize, typeLabel, type EntityType } from "../entities";
import {
  hasReferences,
  mentionRanOut,
  mentionSearchQuery,
  mentionText,
  rankChoices,
  recordChoicesQuery,
  ReferencesContext,
  referencesOf,
  referencesQuery,
  searchable,
  targetKind,
  targetLink,
  useReferences,
  type Choice,
  type DocumentRef,
  type Target,
} from "../notebook-references";
import { inputUnits, unitSymbol } from "../notebook-tables";
import { DEBOUNCE_MS, TOOK_TOO_LONG, TOOK_TOO_LONG_PARTLY } from "../search";
import { SearchPicker } from "../search-picker";
import { TookTooLong } from "../search-slow";
import { RUN_STATUS } from "../status-words";
import { useSettled } from "../steady";
import { ConfirmDialog } from "../ui";
import { useEntryContext } from "./notebook-context";

/** What a target is, in a word or two: its type's label, a worker run or a file. */
export function kindLabel(target: Pick<Target, "type">, types: readonly EntityType[]): string {
  switch (targetKind(target)) {
    case "file":
      return "File";
    case "run":
      return "Worker run";
    case "entity":
      return typeLabel([...types], target.type);
  }
}

/** A choice's kind, as its option says it. */
function choiceKind(choice: Choice): string {
  switch (choice.kind) {
    case "file":
      return "File";
    case "run":
      return "Worker run";
    case "request":
    case "entity":
      return choice.detail;
  }
}

/** An entry's document, with what it mentions and shows resolved for this reader: its
 * saved draft at an edit, or one of its revisions. Nothing's read for a document without
 * any. */
export function WithReferences({
  entryId,
  document,
  body,
  children,
}: {
  entryId: string;
  document: DocumentRef;
  body: Parameters<typeof hasReferences>[0];
  children: ReactNode;
}) {
  const found = useQuery({
    ...referencesQuery(entryId, document),
    enabled: Boolean(entryId) && hasReferences(body),
  });
  const value = useMemo(
    () => referencesOf(found.data ?? [], undefined, found.isFetching),
    [found.data, found.isFetching],
  );
  return <ReferencesContext.Provider value={value}>{children}</ReferencesContext.Provider>;
}

// --- A mention, as it reads ------------------------------------------------------------

/** What a mention's card says: what the target is, its name and its ID. */
export function MentionCardBody({ target }: { target: Target }) {
  const types = useEntryContext()?.types ?? [];
  return (
    <>
      <span className="nb-mention-card-kind">{kindLabel(target, types)}</span>
      <span className="nb-mention-card-title">{target.title}</span>
      {target.hrid && target.hrid !== target.title ? (
        <code className="nb-mention-card-id">{target.hrid}</code>
      ) : null}
    </>
  );
}

/**
 * A mention in text that's read: a link to its target with a card that shows on hover or
 * focus, stays while the pointer is over it, and goes with Escape (WCAG 1.4.13). One the
 * reader can't open says only that.
 */
export function MentionChip({ id }: { id: string }) {
  const refs = useReferences();
  const cardId = useId();
  const [open, setOpen] = useState(false);
  // Escape closes the card wherever focus is, so one shown by the pointer alone goes too,
  // leaving the pointer and focus where they are (WCAG 1.4.13). It shows again on the next
  // hover or focus.
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  const target = refs.targets.get(id);
  if (!target) {
    const shown = mentionText(id, refs);
    return (
      <span className="nb-mention" data-open="false">
        <span className="nb-mention-name">{shown.name}</span>
      </span>
    );
  }
  return (
    // The card stays while the pointer moves onto it (WCAG 1.4.13); the link shows it on focus.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- hover only, see above
    <span
      className="nb-mention-wrap"
      onMouseEnter={() => {
        setOpen(true);
      }}
      onMouseLeave={() => {
        setOpen(false);
      }}
    >
      <Link
        {...targetLink(target)}
        className="nb-mention"
        data-open="true"
        aria-describedby={cardId}
        onFocus={() => {
          setOpen(true);
        }}
        onBlur={() => {
          setOpen(false);
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape" && open) {
            event.stopPropagation();
            setOpen(false);
          }
        }}
      >
        <span className="nb-mention-name">{target.title}</span>
        {target.hrid && target.hrid !== target.title ? (
          <>
            {" "}
            <span className="nb-mention-id">{target.hrid}</span>
          </>
        ) : null}
      </Link>
      {/* Always there, so the link's description is read whether or not it shows. */}
      <span className="nb-mention-card" role="tooltip" id={cardId} hidden={!open}>
        <MentionCardBody target={target} />
      </span>
    </span>
  );
}

// --- Finding what to mention ------------------------------------------------------------

export interface MentionSearch {
  choices: Choice[];
  /** The choices are the answer for what's typed now. While they're not, the last text's
   * stay on show, so the list doesn't flicker as people type, but none is chosen: Enter
   * waits for this text's answer (ADR 0335). */
  settled: boolean;
  /** What's announced: searching, what to type, nothing found, or how many there are. */
  announced: string;
  /** What's said under the list, when there's nothing to choose. */
  empty: string | null;
  /** The search ran out of time (ADR 0176): what's listed may not be all, and nothing
   * listed isn't "nothing matches". The list says so; `retry` searches again. */
  ranOut: boolean;
  retry: () => void;
}

/** What `typed` finds to mention, the person's recent and their project's first, and never
 * the entry it's typed in. */
export function useMentionSearch(typed: string | null, projectId: string): MentionSearch {
  const self = useEntryContext()?.entryId;
  const q = typed?.trim() ?? "";
  const settledQuery = useSettled(q, DEBOUNCE_MS);
  const enough = searchable(q);
  const typing = enough && q !== settledQuery;
  const recent = useQuery({ ...mentionSearchQuery(""), enabled: typed !== null });
  const found = useQuery({
    ...mentionSearchQuery(settledQuery),
    enabled: typed !== null && enough && !typing,
    placeholderData: keepPreviousData,
  });
  const { refetch } = found;
  const retry = useCallback(() => {
    void refetch();
  }, [refetch]);
  if (typed === null) {
    return { choices: [], settled: true, announced: "", empty: null, ranOut: false, retry };
  }
  // Another text's answer, kept on show while this one's is searched for.
  const placeholder = enough && found.isPlaceholderData;
  const answer = enough ? found.data : recent.data;
  const pending = enough ? typing || found.isPending : recent.isPending;
  // While too little is typed to search, what was used lately narrowed by it.
  const narrowed = (choices: Choice[]) =>
    enough || !q.trim()
      ? choices
      : choices.filter((c) =>
          `${c.title} ${c.hrid ?? ""}`.toLowerCase().includes(q.trim().toLowerCase()),
        );
  // Nothing of this text's yet: never what was used lately in its place.
  const choices =
    enough && answer === undefined
      ? []
      : narrowed(rankChoices(answer, recent.data, projectId, 8, self));
  const settled = !pending && !placeholder;
  const failed = enough ? !typing && found.isError : recent.isError;
  // Of this text's answer, not the last text's kept on show meanwhile.
  const ranOut = enough && settled && mentionRanOut(found.data);
  const empty = failed
    ? "Couldn’t search. Try again in a moment."
    : pending
      ? "Searching…"
      : choices.length
        ? null
        : ranOut
          ? TOOK_TOO_LONG
          : enough
            ? `No record, run or file you can open matches “${q.trim()}”.`
            : q.trim()
              ? "Type 3 letters, or the start of an ID such as SMP-, to search."
              : "Type a name or an ID to search records, runs and files.";
  const announced = !settled
    ? "Searching…"
    : choices.length
      ? `${String(choices.length)} ${choices.length === 1 ? "match" : "matches"}. Up and down to choose, Enter to insert, Escape to close.${ranOut ? ` ${TOOK_TOO_LONG_PARTLY}` : ""}`
      : ranOut
        ? `${TOOK_TOO_LONG} Enter to search again, Escape to close.`
        : (empty ?? "");
  return { choices, settled, announced, empty, ranOut, retry };
}

/** One choice in a list: its name, its ID and what it is. */
export function ChoiceText({ choice }: { choice: Choice }) {
  return (
    <>
      <span className="nb-menu-label">
        {choice.title}
        {choice.hrid && choice.hrid !== choice.title ? (
          <code className="nb-choice-id">{choice.hrid}</code>
        ) : null}
      </span>
      <span className="nb-menu-hint">
        {choiceKind(choice)}
        {choice.recent ? " · Used lately" : choice.here ? " · In this project" : ""}
      </span>
    </>
  );
}

/** The list "@" opens under the text: options the text box points to as they're picked,
 * as ARIA's combobox pattern has it. */
export function MentionList({
  id,
  search,
  index,
  onPick,
}: {
  id: string;
  search: MentionSearch;
  index: number;
  onPick: (choice: Choice) => void;
}) {
  return (
    <div className="nb-slash nb-mention-list menu">
      {search.choices.length ? (
        <div
          id={id}
          role="listbox"
          aria-label="Mention a record, run or file"
          aria-busy={!search.settled}
          data-settled={search.settled ? "true" : "false"}
        >
          {search.choices.map((choice, i) => (
            <div
              key={choice.id}
              id={`${id}-${String(i)}`}
              role="option"
              tabIndex={-1}
              aria-selected={search.settled && i === index}
              className="menu-item"
              data-focused={search.settled && i === index ? "true" : undefined}
              // Keeps the caret in the text, where the mention goes.
              onMouseDown={(event) => {
                event.preventDefault();
                onPick(choice);
              }}
            >
              <ChoiceText choice={choice} />
            </div>
          ))}
        </div>
      ) : null}
      {search.ranOut ? (
        <p className="nb-mention-empty muted">
          <TookTooLong partly={search.choices.length > 0} onRetry={search.retry} keepFocus />
        </p>
      ) : search.empty ? (
        <p className="nb-mention-empty muted">{search.empty}</p>
      ) : null}
      <p className="visually-hidden" role="status">
        {search.announced}
      </p>
    </div>
  );
}

/** Choosing a record, run or file for a record block. */
export function RecordPickerDialog({
  projectId,
  onAdd,
  onClose,
}: {
  projectId: string;
  onAdd: (choice: Choice) => void;
  onClose: () => void;
}) {
  const [chosen, setChosen] = useState<Choice | null>(null);
  const recent = useQuery(mentionSearchQuery("")).data;
  const self = useEntryContext()?.entryId;
  return (
    <ConfirmDialog
      isOpen
      title="Show a record, run or file"
      confirmLabel="Add it"
      confirmVariant="primary"
      confirmDisabled={!chosen}
      busy={false}
      onCancel={onClose}
      onConfirm={() => {
        if (chosen) onAdd(chosen);
      }}
    >
      <p>
        The entry shows its key values and files as they are while you write. Signing or submitting
        the entry pins it to that revision.
      </p>
      <SearchPicker
        label="Record, run or file"
        required
        help="By its name or ID, such as SMP-12. What you used lately comes first."
        value={chosen}
        onChange={setChosen}
        find={{ query: (typed) => recordChoicesQuery(typed, recent, projectId, self) }}
        textOf={(choice) => (choice.hrid ? `${choice.title} (${choice.hrid})` : choice.title)}
        render={(choice) => (
          <span className="nb-choice">
            <ChoiceText choice={choice} />
          </span>
        )}
        emptyText={(typed) =>
          !typed.trim()
            ? "Type a name or an ID to search records, runs and files."
            : searchable(typed)
              ? `No record, run or file you can open matches “${typed.trim()}”.`
              : "Type 3 letters, or the start of an ID such as SMP-, to search."
        }
      />
    </ConfirmDialog>
  );
}

// --- A record block -----------------------------------------------------------------------

function When({ value }: { value: string }) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return <>{value}</>;
  return (
    <time dateTime={value}>
      {date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
    </time>
  );
}

function shownValue(
  target: Target,
  value: NonNullable<Target["values"]>[number],
  types: readonly EntityType[],
): ReactNode {
  if (targetKind(target) === "run") {
    if (value.field === "status") {
      const said: Partial<Record<string, string>> = RUN_STATUS;
      return said[String(value.value)] ?? String(value.value);
    }
    return typeof value.value === "string" ? <When value={value.value} /> : String(value.value);
  }
  const text =
    typeof value.value === "boolean" ? (value.value ? "Yes" : "No") : String(value.value);
  if (!value.unit) return text;
  return `${text} ${unitSymbol(inputUnits(types, target.type, value.field), value.unit)}`;
}

/** Whether it shows as it is now or as it was pinned, and what's newer. */
function PinNote({ target, signing }: { target: Target; signing: boolean }) {
  const kind = targetKind(target);
  const link = targetLink(target);
  if (!target.pinned) {
    return (
      <p className="nb-record-pin muted">
        {kind === "file"
          ? "A file doesn’t change: this is the version the entry keeps."
          : signing
            ? "Shown as it is now. Signing or submitting the entry pins this revision."
            : "Shown as it is now."}
      </p>
    );
  }
  const pinnedAt =
    kind === "run"
      ? "Pinned as it was when the entry was signed or submitted."
      : kind === "file"
        ? "A file doesn’t change: this is the version the entry keeps."
        : `Pinned at revision ${String(target.revision)}${
            target.entry_revision != null
              ? `, registry entry revision ${String(target.entry_revision)}`
              : ""
          }, when the entry was signed or submitted.`;
  return (
    <>
      <p className="nb-record-pin">{pinnedAt}</p>
      {target.newer_version_available ? (
        <p className="nb-record-newer" role="note">
          <strong>A newer version exists.</strong>{" "}
          {kind === "entity" && target.revision != null && target.hrid ? (
            <>
              <Link
                to="/entities/$ref/revisions/$number/"
                params={{ ref: target.hrid, number: String(target.revision) }}
              >
                See revision {String(target.revision)}, as pinned
              </Link>{" "}
              or <Link {...link}>see {target.title} now</Link>.
            </>
          ) : (
            <>
              The entry keeps what it pinned. <Link {...link}>See {target.title} now</Link>.
            </>
          )}
        </p>
      ) : null}
    </>
  );
}

/**
 * A record block: its target's key values and files, a worker run's status, times and
 * verified outputs, or a file. `blockId` finds what Iki resolved for it, pins and all; a
 * block not saved yet shows what was picked until it is.
 */
export function RecordBlockView({
  blockId,
  recordId,
  editing = false,
}: {
  blockId: string | null | undefined;
  recordId: string;
  /** While the entry's written here: says what signing does to it. */
  editing?: boolean;
}) {
  const refs = useReferences();
  const types = useEntryContext()?.types ?? [];
  const id = useId();
  const target = blockId ? refs.blocks.get(blockId) : undefined;
  if (target === null) {
    return (
      <div className="nb-record nb-record-private">
        <p className="nb-record-kind">Record</p>
        <p className="muted">A record you can’t open. Nothing of it is shown here.</p>
      </div>
    );
  }
  if (!target) {
    const picked = refs.picked.get(recordId);
    return (
      <div className="nb-record" aria-busy="true">
        <p className="nb-record-kind">{picked ? choiceKind(picked) : "Record"}</p>
        <p className="nb-record-title">{picked?.title ?? "Reading it…"}</p>
        <p className="muted">Its values show once it’s saved.</p>
      </div>
    );
  }
  const kind = targetKind(target);
  const files = target.files ?? [];
  const values = target.values ?? [];
  return (
    <div className="nb-record" role="group" aria-labelledby={`${id}-kind ${id}-title`}>
      <p className="nb-record-kind" id={`${id}-kind`}>
        {kindLabel(target, types)}
      </p>
      <p className="nb-record-title" id={`${id}-title`}>
        <Link {...targetLink(target)}>
          {target.title}
          {target.hrid && target.hrid !== target.title ? (
            <>
              {" "}
              <code className="nb-mention-id">{target.hrid}</code>
            </>
          ) : null}
        </Link>
      </p>
      <PinNote target={target} signing={editing} />
      {values.length ? (
        <dl className="nb-record-values">
          {values.map((value) => (
            <div key={value.field} className="nb-record-value">
              <dt>{value.label}</dt>
              <dd>{shownValue(target, value, types)}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {files.length && kind !== "file" ? (
        <div className="nb-record-files">
          <p className="nb-record-files-title" id={`${id}-files`}>
            {kind === "run" ? "Verified outputs" : "Files"}
          </p>
          <ul aria-labelledby={`${id}-files`}>
            {files.map((file) => (
              <li key={file.id}>
                {file.artifact ? (
                  <span className="nb-file-name">{file.name}</span>
                ) : (
                  <Link to="/files/$id/" params={{ id: file.id }} className="nb-file-name">
                    {file.name}
                  </Link>
                )}{" "}
                <span className="muted">{formatSize(file.size)}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : kind === "file" && files[0] ? (
        <p className="muted">
          {formatSize(files[0].size)} · {files[0].media_type}
        </p>
      ) : kind === "run" ? (
        <p className="muted">No verified outputs yet.</p>
      ) : null}
    </div>
  );
}
