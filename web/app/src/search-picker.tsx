/**
 * One combo box that finds what's chosen as people type: a record a reference names,
 * someone a record can name, one of a long lab list's options, or a record chosen outside
 * a form. It's React Aria's hooks, which handle its keyboard, focus and screen reader
 * announcements, with Iki's own Escape, list placement and status line. The inputs that
 * use it say only where it finds and how each one reads, so a fix here reaches every
 * picker.
 *
 * It finds in one of two ways: with a server search for what's typed (`query`), whose
 * answer may say more match than it holds, or by narrowing options it has already
 * (`options`), of which it shows the first matches (SHOWN_MATCHES). Either way it says
 * when there are more to narrow.
 */

import { useQuery, type QueryKey, type UseQueryOptions } from "@tanstack/react-query";
import {
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  type SetStateAction,
} from "react";
import {
  DismissButton,
  useComboBox,
  useListBox,
  useListBoxSection,
  useOption,
  type AriaListBoxOptions,
} from "react-aria";
import {
  Item,
  Section,
  useComboBoxState,
  type ComboBoxState,
  type Key,
  type Node,
} from "react-stately";

import { narrowBy, tooBroadText } from "./entities";
import { narrowText, SHOWN_MATCHES } from "./lab-lists";
import { TOOK_TOO_LONG, TOOK_TOO_LONG_PARTLY } from "./search";
import { SearchAgain } from "./search-slow";

/** Anything a picker offers: it's told apart from the others by its ID. */
export interface Pickable {
  id: string;
}

/** A server search's first matches, and whether more match than it gave. */
export interface Matches<T> {
  items: T[];
  more: boolean;
  /** The search ran out of time (ADR 0176): these may not be all, and none isn't "none
   * match". The list says so, and can search again. */
  ranOut?: boolean;
  /** Only part of where it finds was searched: what the list says about the rest. */
  partly?: string | undefined;
}

/** A server search: its answer for what's typed, every match or the first of them. */
export interface QueryFinder<T extends Pickable, Q, K extends QueryKey> {
  query: (typed: string) => UseQueryOptions<Q, Error, T[] | Matches<T>, K>;
}

/** Options the picker has already, in order, and which of them `typed` matches. */
export interface OptionsFinder<T extends Pickable> {
  options: readonly T[];
  match: (options: readonly T[], typed: string) => T[];
}

export interface SearchPickerProps<T extends Pickable, Q, K extends QueryKey> {
  label: string;
  help: string;
  error?: string | undefined;
  required?: boolean | undefined;
  /** Its label says it's optional: by default, when it isn't required. A field a rule needs
   * it or another given is neither. */
  optional?: boolean | undefined;
  disabled?: boolean | undefined;
  /** In a list: the label screen readers hear, which the page doesn't show. */
  hiddenLabel?: boolean | undefined;
  value: T | null;
  onChange: (value: T | null) => void;
  find: QueryFinder<T, Q, K> | OptionsFinder<T>;
  /** How one reads in the box once it's chosen, and to screen readers in the list. */
  textOf: (item: T) => string;
  /** How one shows in the list. A function of the module, not one made while rendering,
   * so the list isn't built again for the same answer. */
  render: (item: T) => ReactNode;
  /** What the list says when it has none: for what's typed, or with nothing typed (""). */
  emptyText: (typed: string) => string;
  /** The heading of the part of the list one is in, for a list in parts (a project's
   * records, then other projects'): each part under its heading, in the order they first
   * come, once there's more than one part, or a part other than the first named here. */
  sectionOf?: ((item: T) => string) | undefined;
  /** The heading a list's own part has, which alone needs none: "In this project". */
  firstSection?: string | undefined;
}

/** A part of a picker's list, under its heading. */
interface Part<T> {
  part: true;
  id: string;
  heading: string;
  items: T[];
}

/** What a picker's list holds: its options, or its parts, each holding its options. */
type Entry<T> = T | Part<T>;

function isPart<T extends Pickable>(entry: Entry<T>): entry is Part<T> {
  return "part" in entry;
}

/** A list's options in parts, by `sectionOf`, each part where its first option is; or none,
 * where the list is one part and that part is `first`, which needs no heading. */
function partsOf<T>(items: readonly T[], sectionOf: (item: T) => string, first?: string) {
  const parts = new Map<string, T[]>();
  for (const item of items) {
    const heading = sectionOf(item);
    const part = parts.get(heading);
    if (part) part.push(item);
    else parts.set(heading, [item]);
  }
  const headings = [...parts.keys()];
  if (headings.length === 0 || (headings.length === 1 && headings[0] === first)) return null;
  return headings.map((heading): Part<T> => ({
    part: true,
    id: heading,
    heading,
    items: parts.get(heading) ?? [],
  }));
}

/** The text in a picker's box, and the value it was typed over. */
interface Typing {
  text: string;
  over: string | undefined;
}

/** What the list holds, and the line under it. */
interface Found<T> {
  items: T[];
  message: string;
  /** The message says there are more than it shows. */
  more?: boolean;
  /** The search ran out of time: searching again, by its button or Enter. */
  retry?: (() => void) | undefined;
}

/**
 * A picker's options: the chosen one first, where it stays as answers come, then those
 * found. Each answer's rows come after it, so none moves under someone choosing.
 */
function withChosen<T extends Pickable>(found: readonly T[], chosen: T | null): T[] {
  return chosen ? [chosen, ...found.filter((f) => f.id !== chosen.id)] : [...found];
}

/**
 * A combo box that finds as people type. It lists only what's found for the text in the
 * box: a server search says it's searching until that answer comes. Searches can't all be
 * worked out in the browser as people's can (see narrowNameable), and showing another
 * text's answer meanwhile would let the answer land between pressing and releasing, so a
 * click meant for one record chose another, or nothing.
 */
export function SearchPicker<T extends Pickable, Q = T[], K extends QueryKey = QueryKey>(
  props: SearchPickerProps<T, Q, K>,
) {
  const { value, textOf, find } = props;
  // Typed text belongs to the value it was typed over: when the value changes from outside
  // (a row removed above, someone else's change merged in), the new value's text shows.
  const [typing, setTyping] = useState<Typing>({
    text: value ? textOf(value) : "",
    over: value?.id,
  });
  const text = typing.over === value?.id ? typing.text : value ? textOf(value) : "";
  // What was typed, not the chosen one's text.
  const typed = value && text === textOf(value) ? "" : text;
  const box = { ...props, text, typed, setTyping };
  return "query" in find ? <Searched {...box} find={find} /> : <Narrowed {...box} find={find} />;
}

interface BoxProps<T extends Pickable, Q, K extends QueryKey> extends SearchPickerProps<T, Q, K> {
  text: string;
  typed: string;
  setTyping: Dispatch<SetStateAction<Typing>>;
}

/** Found by the server: asked for as typed, not deferred, so no render lists the answer
 * for older text. */
function Searched<T extends Pickable, Q, K extends QueryKey>(
  props: BoxProps<T, Q, K> & { find: QueryFinder<T, Q, K> },
) {
  const { find, typed, value, emptyText } = props;
  const answer = useQuery(find.query(typed));
  const data = answer.data;
  const matched = data === undefined ? undefined : Array.isArray(data) ? data : data.items;
  const more = data !== undefined && !Array.isArray(data) && data.more;
  // Of this text's answer, not the last text's kept on show meanwhile.
  const ranOut =
    data !== undefined && !Array.isArray(data) && data.ranOut === true && !answer.isPlaceholderData;
  const partly =
    data !== undefined && !Array.isArray(data) && !answer.isPlaceholderData
      ? data.partly
      : undefined;
  const items = useMemo(() => withChosen(matched ?? [], value), [matched, value]);
  // Refused as too broad (`search_too_broad`): a picker has no project to choose, so it's
  // narrowed by what's typed.
  const refused = narrowBy(answer.error);
  const message =
    data === undefined
      ? answer.isError
        ? refused
          ? tooBroadText(refused, false)
          : "Couldn’t search. Try again in a moment."
        : "Searching…"
      : ranOut
        ? (matched?.length ?? 0) > 0
          ? TOOK_TOO_LONG_PARTLY
          : TOOK_TOO_LONG
        : (partly ??
          (more ? narrowText(matched?.length ?? 0) : items.length === 0 ? emptyText(typed) : ""));
  const { refetch } = answer;
  const retry = useMemo(
    () =>
      ranOut
        ? () => {
            void refetch();
          }
        : undefined,
    [ranOut, refetch],
  );
  return <PickerBox {...props} found={{ items, message, more, retry }} />;
}

/** Narrowed in the browser: the first matches, and the chosen one. */
function Narrowed<T extends Pickable, Q, K extends QueryKey>(
  props: BoxProps<T, Q, K> & { find: OptionsFinder<T> },
) {
  const { find, typed, value, emptyText } = props;
  const { options, match } = find;
  const matched = useMemo(() => match(options, typed), [match, options, typed]);
  const items = useMemo(() => withChosen(matched.slice(0, SHOWN_MATCHES), value), [matched, value]);
  const more = matched.length > SHOWN_MATCHES;
  const message = more ? narrowText(SHOWN_MATCHES) : items.length === 0 ? emptyText(typed) : "";
  return <PickerBox {...props} found={{ items, message, more }} />;
}

function PickerBox<T extends Pickable, Q, K extends QueryKey>({
  label,
  help,
  error,
  required = false,
  optional = !required,
  disabled = false,
  hiddenLabel = false,
  value,
  onChange,
  textOf,
  render,
  sectionOf,
  firstSection,
  text,
  setTyping,
  found,
}: BoxProps<T, Q, K> & { found: Found<T> }) {
  const { items } = found;
  const inputRef = useRef<HTMLInputElement>(null);
  const listBoxRef = useRef<HTMLUListElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const children = useCallback(
    (entry: Entry<T>) =>
      isPart(entry) ? (
        <Section key={entry.id} title={entry.heading} items={entry.items}>
          {(item: T) => (
            <Item key={item.id} textValue={textOf(item)}>
              {render(item)}
            </Item>
          )}
        </Section>
      ) : (
        <Item key={entry.id} textValue={textOf(entry)}>
          {render(entry)}
        </Item>
      ),
    [textOf, render],
  );
  const entries: Entry<T>[] = useMemo(
    () => (sectionOf ? partsOf(items, sectionOf, firstSection) : null) ?? items,
    [items, sectionOf, firstSection],
  );
  const props = {
    label,
    description: help,
    errorMessage: error,
    isInvalid: Boolean(error),
    isRequired: required,
    isDisabled: disabled,
    validationBehavior: "aria" as const,
    items: entries,
    children,
    inputValue: text,
    onInputChange: (next: string) => {
      setTyping({ text: next, over: next === "" ? undefined : value?.id });
      if (next === "") onChange(null);
    },
    value: value?.id ?? null,
    // On choosing, and on committing (Escape with the list closed, or leaving the box):
    // the box shows what's chosen, or nothing, never text that chose nothing.
    onChange: (key: Key | null) => {
      const chosen = items.find((i) => i.id === key) ?? null;
      onChange(chosen);
      setTyping(chosen ? { text: textOf(chosen), over: chosen.id } : { text: "", over: undefined });
    },
    menuTrigger: "focus" as const,
    allowsEmptyCollection: true,
  };
  const state = useComboBoxState<Entry<T>>(props);
  const { inputProps, listBoxProps, labelProps, descriptionProps, errorMessageProps } = useComboBox(
    { ...props, inputRef, listBoxRef, popoverRef },
    state,
  );
  return (
    <div className={error ? "field field-invalid" : "field"}>
      <label {...labelProps} className={hiddenLabel ? "visually-hidden" : undefined}>
        {label}
        {optional && !hiddenLabel ? <span className="optional"> (optional)</span> : null}
      </label>
      {error ? (
        <p {...errorMessageProps} className="field-error">
          {error}
        </p>
      ) : null}
      <div className="combobox">
        {/* Named by its <label for>, not aria-labelledby too: in Firefox, working out a name
            through aria-labelledby (as axe does) and then changing the form crashed the page. */}
        <input
          {...inputProps}
          onKeyDown={(event) => {
            // Nothing listed because the search ran out of time: Enter searches again.
            if (event.key === "Enter" && found.retry && found.items.length === 0) {
              event.preventDefault();
              found.retry();
              return;
            }
            withEscape(state, value ? textOf(value) : "", inputProps.onKeyDown)(event);
          }}
          aria-labelledby={undefined}
          ref={inputRef}
          spellCheck={false}
          autoComplete="off"
        />
        {state.isOpen ? (
          <Popover state={state} triggerRef={inputRef} popoverRef={popoverRef}>
            <ListBox {...listBoxProps} listBoxRef={listBoxRef} state={state} />
            {/* A status, kept in place while the list is open, so screen readers hear it
                change politely and focus stays in the box. */}
            <p
              className={
                found.more
                  ? "listbox-empty listbox-more"
                  : found.message
                    ? "listbox-empty"
                    : "visually-hidden"
              }
              role="status"
            >
              {found.message}
            </p>
            {found.retry ? (
              <p className="listbox-retry">
                <SearchAgain onRetry={found.retry} keepFocus />
              </p>
            ) : null}
          </Popover>
        ) : null}
      </div>
      <p {...descriptionProps} className="field-help">
        {help}
      </p>
    </div>
  );
}

/**
 * Escape in a picker's box, as in WAI-ARIA's combo box pattern and GitHub's and Slack's
 * pickers: with the list open, it closes the list and keeps what's typed; with it closed,
 * it puts back what's chosen (its text), or clears the box if nothing is, as leaving the
 * box does. Either way the key goes no further, so a dialog the picker is in stays open;
 * once there's nothing to undo, it does, and closes the dialog. React Aria's own Escape
 * would put the chosen value back at once, and with nothing chosen, close a list that
 * opened again straight away for the text still in the box.
 */
function withEscape<T>(
  state: ComboBoxState<T>,
  shown: string,
  onKeyDown: ((event: KeyboardEvent<HTMLInputElement>) => void) | undefined,
) {
  return (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Escape" && (state.isOpen || state.inputValue !== shown)) {
      event.preventDefault();
      event.stopPropagation();
      // Closed as it is: what's typed stays, and typing more opens it again.
      if (state.isOpen) state.toggle();
      // Committed: `onChange` gets what's chosen, or nothing, and the box shows it.
      else state.revert();
      return;
    }
    onKeyDown?.(event);
  };
}

/** The most of a picker's list that shows before it scrolls: the stylesheet's 18rem. */
const LIST_HEIGHT_REM = 18;
/** Room a list keeps from the edge of what's visible, and the least it's given. */
const LIST_MARGIN = 12;
const LIST_MIN_HEIGHT = 120;

/** Where a field's list has room: below it unless there's more above. Measured against
 * the window and any scrolling box the field is in (a dialog's body), once, when it opens. */
function listRoom(field: HTMLElement): { above: boolean; maxHeight: number } {
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
  const tallest = LIST_HEIGHT_REM * rem;
  const box = field.getBoundingClientRect();
  let top = 0;
  let bottom = window.visualViewport?.height ?? window.innerHeight;
  for (let up = field.parentElement; up; up = up.parentElement) {
    const { overflowY } = getComputedStyle(up);
    if (overflowY === "visible") continue;
    const clip = up.getBoundingClientRect();
    top = Math.max(top, clip.top);
    bottom = Math.min(bottom, clip.bottom);
  }
  const below = bottom - box.bottom - LIST_MARGIN;
  const aboveRoom = box.top - top - LIST_MARGIN;
  const above = below < tallest && aboveRoom > below;
  return {
    above,
    maxHeight: Math.max(LIST_MIN_HEIGHT, Math.min(tallest, above ? aboveRoom : below)),
  };
}

/**
 * A picker's list, in the field just after its box (as in WAI-ARIA's combo box pattern), so
 * it moves with the field as the page or a dialog scrolls, and scrolling never closes it.
 * React Aria's popover, portalled to the page, closed whenever the page scrolled; the box
 * kept the typed text, so it opened again at once with new rows, and a press that came as
 * the page scrolled (a trackpad still coasting, or the browser bringing the row into view)
 * landed on a row that was gone and chose nothing. Its side is chosen once, when it opens,
 * so rows never jump while someone points at one. A press in it that isn't on an option
 * (its scroll bar, its message) keeps focus in the box.
 */
function Popover<T>({
  state,
  triggerRef,
  popoverRef,
  children,
}: {
  state: ComboBoxState<T>;
  triggerRef: RefObject<HTMLInputElement | null>;
  popoverRef: RefObject<HTMLDivElement | null>;
  children: ReactNode;
}) {
  const [room, setRoom] = useState<{ above: boolean; maxHeight: number }>();
  useLayoutEffect(() => {
    if (triggerRef.current) setRoom(listRoom(triggerRef.current));
    // Not a control itself: a press anywhere in it but an option (whose own press keeps
    // focus) mustn't take focus from the box, which would close the list.
    const list = popoverRef.current;
    const keepFocus = (event: MouseEvent) => {
      event.preventDefault();
    };
    list?.addEventListener("mousedown", keepFocus);
    return () => list?.removeEventListener("mousedown", keepFocus);
  }, [triggerRef, popoverRef]);
  return (
    <div
      ref={popoverRef}
      className="popover"
      data-placement={room?.above ? "top" : "bottom"}
      style={room ? { maxHeight: room.maxHeight } : undefined}
    >
      <DismissButton
        onDismiss={() => {
          state.close();
        }}
      />
      {children}
      <DismissButton
        onDismiss={() => {
          state.close();
        }}
      />
    </div>
  );
}

function ListBox<T>({
  state,
  listBoxRef,
  ...props
}: AriaListBoxOptions<T> & {
  state: ComboBoxState<T>;
  listBoxRef: RefObject<HTMLUListElement | null>;
}) {
  const { listBoxProps } = useListBox(props, state, listBoxRef);
  return (
    <ul {...listBoxProps} ref={listBoxRef} className="listbox">
      {[...state.collection].map((item) =>
        item.type === "section" ? (
          <ListBoxSection key={item.key} section={item} state={state} />
        ) : (
          <Option key={item.key} item={item} state={state} />
        ),
      )}
    </ul>
  );
}

/** A part of a list, under its heading, as WAI-ARIA's listbox groups options. */
function ListBoxSection<T>({ section, state }: { section: Node<T>; state: ComboBoxState<T> }) {
  const { itemProps, headingProps, groupProps } = useListBoxSection({
    heading: section.rendered,
  });
  return (
    <li {...itemProps} className="listbox-section">
      <span {...headingProps} className="listbox-heading">
        {section.rendered}
      </span>
      <ul {...groupProps} className="listbox-group">
        {[...(state.collection.getChildren?.(section.key) ?? [])].map((item) => (
          <Option key={item.key} item={item} state={state} />
        ))}
      </ul>
    </li>
  );
}

function Option<T>({ item, state }: { item: Node<T>; state: ComboBoxState<T> }) {
  const ref = useRef<HTMLLIElement>(null);
  const { optionProps, isFocused, isSelected } = useOption({ key: item.key }, state, ref);
  return (
    <li
      {...optionProps}
      ref={ref}
      className="listbox-item"
      data-focused={isFocused || undefined}
      data-selected={isSelected || undefined}
    >
      {item.rendered}
    </li>
  );
}
