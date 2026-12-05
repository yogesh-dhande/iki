/**
 * Writing a comment (ADR 0362): a text box that grows as it's written, where typing @
 * suggests the people who can read the record, as GitHub and Slack do. Picking one puts
 * "@Their Name" in the text and sends their ID with the message, so they're told; taking
 * the name out of the text takes them off it.
 *
 * Its suggestions follow WAI-ARIA's combobox pattern for a text box: focus stays in the
 * box, ↑ and ↓ move the suggestion (named by `aria-activedescendant`), ↵ or Tab picks it,
 * and Esc closes the suggestions, or, with none open, cancels. ⌘↵ (Ctrl+↵) sends.
 */

import { useQuery } from "@tanstack/react-query";
import {
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type Ref,
} from "react";

import {
  BODY_LIMIT,
  mentionableQuery,
  mentionAt,
  mentionsIn,
  mentionText,
  type Mentionable,
  type Picked,
  type Written,
} from "./comments";
import { Button, FieldError } from "./ui";

/** How long typing after @ pauses before the server is asked: a request a word, not a key. */
const PAUSE_MS = 150;
/** Past this, the box says how many characters are left. */
const NEAR_LIMIT = BODY_LIMIT - 400;

export interface ComposerHandle {
  focus: () => void;
  /** Empties it, once what it sent is saved. */
  clear: () => void;
}

function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebounced(value);
    }, ms);
    return () => {
      window.clearTimeout(timer);
    };
  }, [value, ms]);
  return debounced;
}

/** Whether `query` could name `person`, as the server matches: in their name or email. */
function couldBe(person: Mentionable, query: string): boolean {
  const q = query.trim().toLowerCase();
  return !q || person.name.toLowerCase().includes(q) || person.email.toLowerCase().includes(q);
}

export function CommentComposer({
  record,
  label,
  submitLabel,
  busy,
  onSubmit,
  onCancel,
  initial = "",
  picked: initialPicked = [],
  error,
  describedBy,
  takeFocus = false,
  handle,
  children,
}: {
  /** The record whose readers can be mentioned (its API ref). */
  record: string;
  label: string;
  submitLabel: string;
  busy: boolean;
  /** Sends it, with the people picked while writing, whom an answer may name as not told. */
  onSubmit: (written: Written, named: readonly Picked[]) => void;
  onCancel?: () => void;
  /** What it starts with, when a message is edited, and whom that text mentions. */
  initial?: string;
  picked?: readonly Picked[];
  /** The server's word on the text, if it refused it. */
  error?: string | undefined;
  /** An element saying more about where the comment goes. */
  describedBy?: string | undefined;
  takeFocus?: boolean;
  handle?: Ref<ComposerHandle>;
  /** Said under the box, before its buttons: where the comment goes, say. */
  children?: ReactNode;
}) {
  const id = useId();
  const box = useRef<HTMLTextAreaElement>(null);
  const [text, setText] = useState(initial);
  const [picked, setPicked] = useState<Picked[]>([...initialPicked]);
  const [caret, setCaret] = useState(initial.length);
  // A mention's suggestions closed with Esc stay closed until the next @.
  const [closedAt, setClosedAt] = useState<number | null>(null);
  const [active, setActive] = useState(0);
  const [empty, setEmpty] = useState(false);

  useImperativeHandle(handle, () => ({
    focus: () => box.current?.focus(),
    clear: () => {
      setText("");
      setPicked([]);
      setCaret(0);
      setEmpty(false);
    },
  }));

  useEffect(() => {
    if (takeFocus) {
      const el = box.current;
      el?.focus();
      el?.setSelectionRange(el.value.length, el.value.length);
    }
  }, [takeFocus]);

  // Where the caret goes once a picked name is in the box: put there as the box is drawn,
  // before anything else is typed, so the next key lands after the name.
  const placeCaret = useRef<number | null>(null);
  useLayoutEffect(() => {
    const at = placeCaret.current;
    if (at === null) return;
    placeCaret.current = null;
    box.current?.setSelectionRange(at, at);
  });

  const typing = mentionAt(text, caret);
  // A name already picked, and the text typed after it, isn't a mention being typed.
  const picking =
    typing !== null && !picked.some((p) => text.startsWith(`${mentionText(p)} `, typing.start));
  const open = picking && typing.start !== closedAt;
  const query = useDebounced(open ? typing.query : "", PAUSE_MS);
  const people = useQuery({ ...mentionableQuery(record, query), enabled: open });
  // The answer for what was typed before the pause, until the one for what's typed now
  // comes: only the people it names who could still be meant, so Enter never picks someone
  // the text no longer names.
  const shown: Mentionable[] = open
    ? (people.data ?? []).filter((person) => couldBe(person, typing.query))
    : [];
  // A name of three words with no match: it's text, not a mention.
  const listed = open && shown.length > 0;
  const choice = listed ? Math.min(active, shown.length - 1) : -1;
  const listId = `${id}-people`;
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const countId = `${id}-count`;
  // eslint-disable-next-line @typescript-eslint/no-misused-spread -- code points, as the API counts
  const length = [...text].length;
  const over = length > BODY_LIMIT;

  function pick(person: Mentionable) {
    if (!typing) return;
    const inserted = `${mentionText(person)} `;
    const next = text.slice(0, typing.start) + inserted + text.slice(caret);
    const at = typing.start + inserted.length;
    setText(next);
    setPicked((was) =>
      was.some((p) => p.id === person.id) ? was : [...was, { id: person.id, name: person.name }],
    );
    setCaret(at);
    setActive(0);
    placeCaret.current = at;
  }

  function send() {
    if (busy) return;
    if (!text.trim()) {
      setEmpty(true);
      box.current?.focus();
      return;
    }
    if (over) {
      box.current?.focus();
      return;
    }
    onSubmit({ body: text, mentions: mentionsIn(text, picked) }, picked);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (listed && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive((choice + step + shown.length) % shown.length);
      return;
    }
    if (listed && (event.key === "Enter" || event.key === "Tab") && !event.shiftKey) {
      const person = shown[choice];
      if (person && !(event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        pick(person);
        return;
      }
    }
    if (event.key === "Escape") {
      if (open) {
        event.preventDefault();
        event.stopPropagation();
        setClosedAt(typing.start);
        return;
      }
      if (onCancel) {
        event.preventDefault();
        event.stopPropagation();
        onCancel();
      }
      return;
    }
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      send();
    }
  }

  const problem = empty && !text.trim() ? "Write something first." : over ? undefined : error;
  const described = [
    hintId,
    problem ? errorId : null,
    length > NEAR_LIMIT ? countId : null,
    describedBy ?? null,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className="comment-composer">
      <label htmlFor={`${id}-text`} className="visually-hidden">
        {label}
      </label>
      <FieldError id={errorId} error={problem} />
      <div className="comment-box">
        <textarea
          ref={box}
          id={`${id}-text`}
          className="comment-input"
          rows={3}
          value={text}
          placeholder={label}
          aria-invalid={problem || over ? "true" : undefined}
          aria-describedby={described}
          aria-autocomplete="list"
          aria-controls={listed ? listId : undefined}
          aria-activedescendant={listed ? `${listId}-${String(choice)}` : undefined}
          onChange={(event) => {
            setText(event.target.value);
            setCaret(event.target.selectionStart);
            setActive(0);
            if (event.target.value.trim()) setEmpty(false);
            const now = mentionAt(event.target.value, event.target.selectionStart);
            if (closedAt !== null && now?.start !== closedAt) setClosedAt(null);
          }}
          onSelect={(event) => {
            setCaret(event.currentTarget.selectionStart);
          }}
          onKeyDown={onKeyDown}
          onBlur={() => {
            if (typing) setClosedAt(typing.start);
          }}
          onFocus={() => {
            setClosedAt(null);
          }}
        />
        {listed ? (
          <div className="comment-people menu">
            <div id={listId} role="listbox" aria-label="Mention someone">
              {shown.map((person, i) => (
                <div
                  key={person.id}
                  id={`${listId}-${String(i)}`}
                  role="option"
                  tabIndex={-1}
                  aria-selected={i === choice}
                  className="menu-item"
                  data-focused={i === choice ? "true" : undefined}
                  // Keeps the caret in the text, where the mention goes.
                  onMouseDown={(event) => {
                    event.preventDefault();
                    pick(person);
                  }}
                >
                  <span className="comment-person-name">{person.name}</span>
                  <span className="comment-person-email">{person.email}</span>
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </div>
      <p className="visually-hidden" role="status">
        {listed
          ? `${String(shown.length)} ${shown.length === 1 ? "person" : "people"} found. ↑ and ↓ to choose, Enter to mention.`
          : open && people.isSuccess && !people.isPlaceholderData && query === typing.query
            ? "Nobody who can read this record matches."
            : ""}
      </p>
      <p className="comment-hint muted" id={hintId}>
        Type @ to mention someone who can read this record. Comments are plain text.
      </p>
      {length > NEAR_LIMIT ? (
        <p className={over ? "comment-count field-error" : "comment-count muted"} id={countId}>
          {over
            ? `${(length - BODY_LIMIT).toLocaleString()} characters too long: a comment holds ${BODY_LIMIT.toLocaleString()}.`
            : `${(BODY_LIMIT - length).toLocaleString()} characters left.`}
        </p>
      ) : null}
      {children}
      <div className="actions comment-actions">
        <Button variant="primary" busy={busy} busyText="Sending…" onClick={send}>
          {submitLabel}
        </Button>
        {onCancel ? (
          <Button variant="quiet" onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
        ) : null}
      </div>
    </div>
  );
}
