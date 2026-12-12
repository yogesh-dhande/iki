/**
 * A notebook entry's text (ADR 0335): spans of literal text with a few marks, written in a
 * contenteditable region the editor never fills with markup it was given. It builds the
 * region from the spans (text nodes inside <strong>, <em>, <u>, <code>, <sub> and <sup>),
 * lets the browser handle typing, and reads the region back into spans. Pasted and dropped
 * content goes in as plain text, so nothing from another page's markup gets in.
 */

import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import {
  mentionSpan,
  normalize,
  replaceText,
  textOf,
  toggleMark,
  type Mark,
  type Span,
} from "../notebook";
import { MentionChip } from "./notebook-mention";

const TAG: Record<Mark, string> = {
  bold: "strong",
  italic: "em",
  underline: "u",
  code: "code",
  subscript: "sub",
  superscript: "sup",
};
const MARK_OF: Record<string, Mark> = {
  STRONG: "bold",
  B: "bold",
  EM: "italic",
  I: "italic",
  U: "underline",
  CODE: "code",
  SUB: "subscript",
  SUP: "superscript",
};

/** How a mention reads in the text: its target's name and ID, or a plain reference to a
 * target the reader can't open. */
export interface MentionShown {
  name: string;
  hrid: string | null;
  open: boolean;
}

const UNKNOWN: MentionShown = { name: "@", hrid: null, open: false };

/** Fills a mention's element in the editable text: what it shows is never typed in. */
export function fillMention(el: HTMLElement, shown: MentionShown): void {
  const doc = el.ownerDocument;
  // Keep the press target in place if the draft's references arrive during a click.
  let name = el.firstElementChild;
  if (!name) {
    name = doc.createElement("span");
    name.className = "nb-mention-name";
    el.append(name);
  }
  if (name.textContent !== shown.name) name.textContent = shown.name;
  let hrid = name.nextElementSibling;
  if (shown.hrid && shown.hrid !== shown.name) {
    if (!hrid) {
      hrid = doc.createElement("span");
      hrid.className = "nb-mention-id";
      name.after(" ", hrid);
    }
    if (hrid.textContent !== shown.hrid) hrid.textContent = shown.hrid;
  } else if (hrid) {
    name.nextSibling?.remove();
    hrid.remove();
  }
  const open = shown.open ? "true" : "false";
  if (el.dataset["open"] !== open) el.dataset["open"] = open;
}

function mentionNode(id: string, shown: MentionShown, doc: Document): HTMLElement {
  const el = doc.createElement("span");
  el.className = "nb-mention";
  el.contentEditable = "false";
  el.dataset["mention"] = id;
  fillMention(el, shown);
  return el;
}

/** The spans as DOM nodes: text inside an element for each mark, outermost first, and
 * each mention as one element that's written around, never in. */
export function spanNodes(
  spans: readonly Span[],
  doc: Document = document,
  shown: (id: string) => MentionShown = () => UNKNOWN,
): Node[] {
  const nodes: Node[] = [];
  for (const span of spans) {
    if (span.mention) {
      nodes.push(mentionNode(span.mention, shown(span.mention), doc));
      continue;
    }
    let node: Node = doc.createTextNode(span.text);
    for (const mark of [...(span.marks ?? [])].reverse()) {
      const wrap = doc.createElement(TAG[mark]);
      wrap.appendChild(node);
      node = wrap;
    }
    nodes.push(node);
  }
  // pre-wrap shows a last line break only if something follows it.
  if (textOf(spans).endsWith("\n")) {
    const br = doc.createElement("br");
    br.dataset["trailing"] = "";
    nodes.push(br);
  }
  return nodes;
}

/** The spans a region holds, whatever the browser put in it while it was typed in. */
export function readSpans(root: Node): Span[] {
  const out: Span[] = [];
  const walk = (node: Node, marks: Mark[], first: boolean): void => {
    if (node.nodeType === Node.TEXT_NODE) {
      out.push({ text: node.textContent ?? "", marks });
      return;
    }
    if (!(node instanceof Element) && node.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) return;
    // A mention is one span, whatever it shows.
    const mention = node instanceof HTMLElement ? node.dataset["mention"] : undefined;
    if (mention) {
      out.push(mentionSpan(mention));
      return;
    }
    const tag = node instanceof Element ? node.tagName : "";
    if (tag === "BR") {
      if (!(node instanceof HTMLElement && "trailing" in node.dataset)) {
        out.push({ text: "\n", marks });
      }
      return;
    }
    // A block the browser made for a new line starts one, after whatever came before.
    if ((tag === "DIV" || tag === "P") && !first) out.push({ text: "\n", marks });
    const mark = MARK_OF[tag];
    const inner = mark ? [...marks, mark] : marks;
    node.childNodes.forEach((child, i) => {
      walk(child, inner, i === 0);
    });
  };
  root.childNodes.forEach((child, i) => {
    walk(child, [], i === 0);
  });
  return normalize(out);
}

/** How far into the region's text a point in it is. */
function offsetAt(root: HTMLElement, node: Node, offset: number): number {
  const range = document.createRange();
  range.setStart(root, 0);
  range.setEnd(node, offset);
  return textOf(readSpans(range.cloneContents())).length;
}

/** The point in the region at an offset into its text. A mention counts as one character,
 * and a point is never inside one. */
function pointAt(root: HTMLElement, target: number): { node: Node; offset: number } {
  let at = 0;
  const before = (node: Node, after = 0) => {
    const parent = node.parentNode ?? root;
    return { node: parent, offset: Array.prototype.indexOf.call(parent.childNodes, node) + after };
  };
  const visit = (parent: Node): { node: Node; offset: number } | null => {
    for (const node of Array.from(parent.childNodes)) {
      if (node.nodeType === Node.TEXT_NODE) {
        const length = node.textContent?.length ?? 0;
        if (target <= at + length) return { node, offset: target - at };
        at += length;
      } else if (node instanceof HTMLElement && node.dataset["mention"]) {
        if (target === at) return before(node);
        at += 1;
        if (target === at) return before(node, 1);
      } else if (node instanceof HTMLElement && node.tagName === "BR") {
        if ("trailing" in node.dataset) continue;
        if (target === at) return before(node);
        at += 1;
      } else {
        const found = visit(node);
        if (found) return found;
      }
    }
    return null;
  };
  return visit(root) ?? { node: root, offset: root.childNodes.length };
}

export interface ProseHandle {
  /** Puts the caret at an offset into the text: the end with none. */
  focus: (at?: number | "end") => void;
  toggle: (mark: Mark) => void;
  /** The selection as offsets into the text, or null if it isn't in this region. */
  selection: () => { start: number; end: number } | null;
  /** Puts `spans` in place of the text between the offsets, with the caret after them. */
  replace: (start: number, end: number, spans: readonly Span[]) => void;
  /** The mention element at a text offset, if there's one there. */
  mentionAt: (offset: number) => HTMLElement | null;
  /** Where a mention element is, as an offset into the text. */
  mentionOffset: (el: HTMLElement) => number | null;
}

export interface ProseKeys {
  event: KeyboardEvent<HTMLDivElement>;
  start: number;
  end: number;
  length: number;
  spans: Span[];
}

interface ProseProps {
  spans: Span[];
  onChange: (spans: Span[]) => void;
  label: string;
  placeholder?: string;
  describedBy?: string | undefined;
  /** Keys the block handles before the region does: Enter, Backspace at the start, the
   * arrows at its ends. True if it handled it. */
  onKeys?: (keys: ProseKeys) => boolean;
  onFocus?: () => void;
  /** Files pasted or dropped in: images and attachments to add after this block. */
  onFiles?: (files: File[]) => void;
  /** The list it offers while "/" or "@" is typed, and the one picked. */
  controls?: string;
  active?: string;
  /** How each mention reads: the page's references, as this reader can open them. */
  mentionShown?: (id: string) => MentionShown;
}

/**
 * Text in an entry, editable. What it shows is built from `spans` when they change from
 * outside (a merge, a mark), never while the person types, so the caret stays put.
 */
export const ProseInput = forwardRef<ProseHandle, ProseProps>(function ProseInput(
  {
    spans,
    onChange,
    label,
    placeholder,
    describedBy,
    onKeys,
    onFocus,
    onFiles,
    controls,
    active,
    mentionShown,
  },
  forwarded,
) {
  const ref = useRef<HTMLDivElement>(null);
  /** The spans the region shows, as last read or built. */
  const shown = useRef<Span[] | null>(null);
  /** Marks for what's typed next at a collapsed caret, after a mark key there. */
  const pending = useRef<Mark[] | null>(null);
  const composing = useRef(false);

  const mentionsShown = useRef(mentionShown);
  // Before the effect below builds from the spans, so new mentions read by name.
  useLayoutEffect(() => {
    mentionsShown.current = mentionShown;
  }, [mentionShown]);
  const nodesOf = (of: readonly Span[]) =>
    spanNodes(of, document, (id) => mentionsShown.current?.(id) ?? UNKNOWN);

  useLayoutEffect(() => {
    const root = ref.current;
    if (!root) return;
    if (shown.current && JSON.stringify(shown.current) === JSON.stringify(spans)) return;
    const selection = document.activeElement === root ? currentSelection(root) : null;
    root.replaceChildren(...nodesOf(spans));
    shown.current = spans;
    if (selection) place(root, selection.start, selection.end);
  }, [spans]);

  // Mentions read as their targets once Iki has said what they are: changed in place, so
  // what's typed and the caret stay as they are.
  useLayoutEffect(() => {
    const root = ref.current;
    if (!root || !mentionShown) return;
    root.querySelectorAll<HTMLElement>("[data-mention]").forEach((el) => {
      const id = el.dataset["mention"];
      if (id) fillMention(el, mentionShown(id));
    });
  }, [mentionShown]);

  const read = () => {
    const root = ref.current;
    if (!root) return;
    const next = readSpans(root);
    // An emptied region holds nothing, so its placeholder shows.
    if (!next.length && root.childNodes.length) root.replaceChildren();
    shown.current = next;
    onChange(next);
  };

  const apply = (next: Span[], start: number, end: number = start) => {
    const root = ref.current;
    if (!root) return;
    root.replaceChildren(...nodesOf(next));
    shown.current = next;
    place(root, start, end);
    onChange(next);
  };

  // Text typed at a collapsed caret after a mark key takes the marks chosen, until the caret
  // moves or the key is pressed again, as in a word processor. React's own onBeforeInput
  // isn't the browser's beforeinput (it has no inputType), so the region listens itself.
  const typed = useRef<(event: InputEvent) => void>(() => undefined);
  useEffect(() => {
    typed.current = (event) => {
      const root = ref.current;
      const marks = pending.current;
      if (!root || composing.current || event.inputType !== "insertText" || !marks) return;
      const selected = currentSelection(root);
      if (!selected) return;
      event.preventDefault();
      const text = event.data ?? "";
      apply(
        replaceText(shown.current ?? spans, selected.start, selected.end, text, marks),
        selected.start + text.length,
      );
    };
  });
  useEffect(() => {
    const root = ref.current;
    if (!root) return;
    const listener = (event: Event) => {
      if (event instanceof InputEvent) typed.current(event);
    };
    root.addEventListener("beforeinput", listener);
    return () => {
      root.removeEventListener("beforeinput", listener);
    };
  }, []);

  useImperativeHandle(forwarded, () => ({
    focus: (at = "end") => {
      const root = ref.current;
      if (!root) return;
      root.focus();
      const length = textOf(shown.current ?? spans).length;
      const offset = at === "end" ? length : Math.min(at, length);
      place(root, offset, offset);
    },
    toggle: (mark) => {
      const root = ref.current;
      if (!root) return;
      const current = shown.current ?? spans;
      const selected = currentSelection(root) ?? {
        start: textOf(current).length,
        end: textOf(current).length,
      };
      if (selected.start === selected.end) {
        const marks = new Set(pending.current ?? marksBefore(current, selected.start));
        if (!marks.delete(mark)) marks.add(mark);
        pending.current = [...marks];
        root.focus();
        return;
      }
      apply(toggleMark(current, selected.start, selected.end, mark), selected.start, selected.end);
    },
    selection: () => (ref.current ? currentSelection(ref.current) : null),
    replace: (start, end, put) => {
      const current = shown.current ?? spans;
      const total = textOf(current).length;
      const next = normalize([
        ...sliceAt(current, 0, start),
        ...put,
        ...sliceAt(current, end, total),
      ]);
      const at = start + textOf(put).length;
      ref.current?.focus();
      apply(next, at);
    },
    mentionOffset: (el) => {
      const root = ref.current;
      const parent = el.parentNode;
      if (!root || !parent || !root.contains(el)) return null;
      return offsetAt(root, parent, Array.prototype.indexOf.call(parent.childNodes, el));
    },
    mentionAt: (offset) => {
      const root = ref.current;
      if (!root) return null;
      for (const el of root.querySelectorAll<HTMLElement>("[data-mention]")) {
        const parent = el.parentNode;
        if (!parent) continue;
        const index = Array.prototype.indexOf.call(parent.childNodes, el);
        if (offsetAt(root, parent, index) === offset) return el;
      }
      return null;
    },
  }));

  return (
    <div
      ref={ref}
      className="nb-prose"
      role="textbox"
      aria-multiline="true"
      aria-label={label}
      aria-describedby={describedBy}
      aria-controls={controls}
      aria-activedescendant={active}
      aria-autocomplete={controls ? "list" : undefined}
      data-placeholder={placeholder}
      contentEditable
      suppressContentEditableWarning
      spellCheck
      tabIndex={0}
      onFocus={onFocus}
      onCompositionStart={() => {
        composing.current = true;
      }}
      onCompositionEnd={() => {
        composing.current = false;
        read();
      }}
      onInput={() => {
        if (!composing.current) read();
      }}
      onMouseDown={() => {
        pending.current = null;
      }}
      onBlur={() => {
        pending.current = null;
      }}
      onKeyDown={(event) => {
        const root = ref.current;
        if (!root || composing.current) return;
        const selected = currentSelection(root) ?? { start: 0, end: 0 };
        const current = shown.current ?? spans;
        if (event.key.startsWith("Arrow") || event.key === "Home" || event.key === "End") {
          pending.current = null;
        }
        if (onKeys?.({ event, ...selected, length: textOf(current).length, spans: current })) {
          event.preventDefault();
          return;
        }
        if (event.key === "Enter" && event.shiftKey) {
          event.preventDefault();
          apply(replaceText(current, selected.start, selected.end, "\n"), selected.start + 1);
        }
      }}
      onPaste={(event) => {
        const files = [...event.clipboardData.files];
        if (files.length && onFiles) {
          event.preventDefault();
          onFiles(files);
          return;
        }
        const text = event.clipboardData.getData("text/plain");
        event.preventDefault();
        if (!text) return;
        insertPlain(text);
      }}
      onDrop={(event) => {
        const files = [...event.dataTransfer.files];
        if (files.length && onFiles) {
          event.preventDefault();
          onFiles(files);
          return;
        }
        const text = event.dataTransfer.getData("text/plain");
        if (!text) return;
        event.preventDefault();
        insertPlain(text);
      }}
    />
  );

  function insertPlain(text: string) {
    const root = ref.current;
    if (!root) return;
    const clean = text.replace(/\r\n?/g, "\n").replaceAll("\u0000", "");
    const current = shown.current ?? spans;
    const selected = currentSelection(root) ?? {
      start: textOf(current).length,
      end: textOf(current).length,
    };
    apply(replaceText(current, selected.start, selected.end, clean), selected.start + clean.length);
  }
});

function sliceAt(spans: readonly Span[], start: number, end: number): Span[] {
  const out: Span[] = [];
  let at = 0;
  for (const span of spans) {
    const from = Math.max(start, at);
    const to = Math.min(end, at + span.text.length);
    if (from < to) out.push({ ...span, text: span.text.slice(from - at, to - at) });
    at += span.text.length;
  }
  return out;
}

function marksBefore(spans: readonly Span[], offset: number): Mark[] {
  let at = 0;
  for (const span of spans) {
    at += span.text.length;
    if (offset <= at && offset > at - span.text.length) return span.marks ?? [];
  }
  return [];
}

function currentSelection(root: HTMLElement): { start: number; end: number } | null {
  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0) return null;
  const range = selection.getRangeAt(0);
  if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return null;
  return {
    start: offsetAt(root, range.startContainer, range.startOffset),
    end: offsetAt(root, range.endContainer, range.endOffset),
  };
}

function place(root: HTMLElement, start: number, end: number): void {
  const selection = window.getSelection();
  if (!selection) return;
  const range = document.createRange();
  const from = pointAt(root, start);
  const to = pointAt(root, end);
  range.setStart(from.node, from.offset);
  range.setEnd(to.node, to.offset);
  selection.removeAllRanges();
  selection.addRange(range);
}

/** Text in an entry, as it reads: the same elements, not editable. */
export function ProseText({ spans }: { spans: readonly Span[] }) {
  if (!spans.length) return null;
  return (
    <p className="nb-prose nb-prose-read">
      {spans.map((span, i) => {
        if (span.mention) return <MentionChip key={i} id={span.mention} />;
        let node: ReactNode = span.text;
        for (const mark of [...(span.marks ?? [])].reverse()) {
          const Tag = TAG[mark] as "strong";
          node = <Tag>{node}</Tag>;
        }
        return <span key={i}>{node}</span>;
      })}
      {textOf(spans).endsWith("\n") ? <br /> : null}
    </p>
  );
}
