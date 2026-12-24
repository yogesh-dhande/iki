/**
 * Form state the way the server-rendered forms behave: one alert at the top,
 * errors next to each field, and focus on the first invalid field after a
 * failed submit. Required fields are checked here first, so people get plain
 * words without a round trip; the API still checks everything.
 *
 * What it says changes when it's sent, and only then: while it's being sent (`pending`),
 * it says what it said before, as a server form's page stays till the next one loads, so
 * the alert and the fields' errors above its buttons don't go and come back while the
 * answer comes.
 */

import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";

import { fieldErrors, problemOf } from "./api";
import { filesIn, type Draft } from "./entity-values";
import { listed } from "./requests";
import { CHECK_FIELDS, ErrorSummary, problemMessage, TextField } from "./ui";
import { useKept } from "./steady";

type Checks = Record<string, string | false | undefined>;

/** `error`: the sending's error, if it failed. `pending`: whether it's being sent. */
export function useForm(error: unknown, pending = false) {
  const id = useId();
  const [own, setChecked] = useState<Record<string, string>>({});
  const [attempt, setAttempt] = useState(0);
  // Held while it's sent, not while a press is on: what a press sends is checked by its
  // click, and its errors (and `aria-invalid`, for focus) come with it. The alert and the
  // fields' errors hold themselves through a press.
  const checked = useKept(own, pending);
  const failed = useKept(error, pending);
  const problem = failed ? problemOf(failed) : undefined;
  const local = Object.keys(checked).length > 0;
  const errors = local ? checked : fieldErrors(problem);

  useEffect(() => {
    if (pending || (attempt === 0 && !error)) return;
    document.getElementById(id)?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }, [id, attempt, error, pending]);

  const alert: ReactNode = (
    <ErrorSummary message={local ? CHECK_FIELDS : problemMessage(problem)} />
  );

  return {
    /** Spread on the <form>. */
    props: { id, noValidate: true },
    errors,
    alert,
    /** Runs the checks; true when the form can be sent. */
    validate(checks: Checks): boolean {
      const found: Record<string, string> = {};
      for (const [field, message] of Object.entries(checks)) {
        if (message) found[field] = message;
      }
      setChecked(found);
      setAttempt((n) => n + 1);
      return Object.keys(found).length === 0;
    },
  };
}

/** The message when the value is blank. */
export function required(value: string, message: string): string | false {
  return value.trim() === "" && message;
}

/**
 * Focus for a Reason field, as a form's first problem takes it: `ref` is on what holds the
 * field. The function it gives moves focus there, as does each refusal Iki gives for it.
 */
export function useReasonFocus(ref: RefObject<HTMLElement | null>, refused: unknown): () => void {
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    if (asked) ref.current?.querySelector<HTMLElement>("textarea, input")?.focus();
  }, [asked, ref]);
  useEffect(() => {
    if (refused) ref.current?.querySelector<HTMLElement>("textarea, input")?.focus();
  }, [refused, ref]);
  return () => {
    setAsked((n) => n + 1);
  };
}

/**
 * A form's submit waiting for the files it's still uploading, as GitHub's upload waits to
 * be committed: `waiting` makes its button unavailable, `describedBy` names why, and `note`,
 * put just after its buttons, says which files it's waiting for and, once they're up, tells
 * screen readers it can go (`ready`: "start the run").
 */
export function useUploadWait(drafts: Iterable<Draft>, ready: string) {
  const id = useId();
  const { uploading, uploaded } = filesIn(drafts);
  // What it last saw uploading, and what it said once they were up: worked out as the files
  // change, while rendering, from what it saw before.
  const key = JSON.stringify([uploading, uploaded]);
  const [seen, setSeen] = useState({ key, uploading, said: "" });
  if (seen.key !== key) {
    const done = seen.uploading.filter((name) => uploaded.includes(name));
    const verb = done.length === 1 ? "has" : "have";
    setSeen({
      key,
      uploading,
      said:
        !uploading.length && done.length
          ? `${listed(done)} ${verb} uploaded: you can ${ready} now.`
          : "",
    });
  }
  const said = seen.said;
  return {
    waiting: uploading.length > 0,
    describedBy: uploading.length ? id : undefined,
    note: (
      <>
        {uploading.length ? (
          <p className="muted" id={id}>
            Waiting for {listed(uploading)} to finish uploading.
          </p>
        ) : null}
        {/* Polite, and there from the start, so it's heard when it changes. */}
        <p className="visually-hidden" role="status">
          {said}
        </p>
      </>
    ),
  };
}

/**
 * The Reason field of a dialog's change (ADR 0392): shown when `asked`, `required` when
 * the change needs one, and whenever Iki refuses the change for want of one. The refusal is
 * said at the field, and anything else in the dialog's alert (its `problem`).
 */
export function useDialogReason(
  error: unknown,
  asked: boolean,
  required: boolean,
  help = "Why, for the record. It’s kept in its history.",
) {
  const [value, setValue] = useState("");
  const [missing, setMissing] = useState(false);
  const problem = error ? problemOf(error) : undefined;
  const refused = fieldErrors(problem)["reason"];
  const needed = required || refused !== undefined;
  const ref = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(ref, refused);
  return {
    /** What to send: nothing when it's blank. */
    body: value.trim() ? { reason: value.trim() } : {},
    problem: refused ? undefined : problem,
    /** Whether it can be sent: asks for the reason when it needs one and has none. */
    ready(): boolean {
      if (needed && !value.trim()) {
        setMissing(true);
        ask();
        return false;
      }
      return true;
    },
    field:
      asked || needed ? (
        <div ref={ref}>
          <TextField
            label="Reason"
            value={value}
            onChange={(next) => {
              setValue(next);
              setMissing(false);
            }}
            error={refused ?? (missing ? "Give a reason for this change." : undefined)}
            maxLength={2000}
            optional={!needed}
            multiline
            help={help}
          />
        </div>
      ) : null,
  };
}
