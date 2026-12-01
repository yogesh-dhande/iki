/**
 * A project's notebook (ADR 0335): its entries' documents as the editor holds them, and
 * what the pages read. An entry's body is an ordered list of blocks, each with an ID Iki
 * gives it that stays the same across revisions: dated sections, prose made of literal
 * text spans with a few marks, checklists, and captioned images and files, and the steps
 * of a protocol it started from, which it keeps as they were copied.
 *
 * The editor works on its own copy (`Block`), which can hold what Iki wouldn't take yet,
 * such as an image still uploading or a caption being written, and sends Iki the document
 * as it can be saved (`savable`): each block as it is, or as it was last saved while it's
 * incomplete. Nothing typed is ever dropped to make a save go through.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import { everyPage, iki } from "./api";
import type { Matches } from "./search-picker";
import { ENTITIES, isA, NOTEBOOK, type EntityType } from "./entities";

export { NOTEBOOK };

export const NOTEBOOK_ENTRY = "iki/core.NotebookEntry";
export const NOTEBOOK_FOLDER = "iki/core.NotebookFolder";
/** The fields the editor and the notebook's own panels show, not the record's Values. */
export const NOTEBOOK_FIELDS = new Set(["body", "folder", "part_of", "started_from"]);
/** As many blocks as an entry can have (its type's `max_items`). */
export const MAX_BLOCKS = 200;

export type ServerBlock = Schemas["NotebookDraftOut"]["body"][number];
export type Draft = Schemas["NotebookDraftOut"];
export type NotebookEdit = Schemas["NotebookEditOut"];
export type SavedEdit = Schemas["NotebookSavedEditOut"];
export type NotebookChild = Schemas["NotebookChildOut"];
export type NotebookFolder = Schemas["NotebookFolderOut"];
export type NotebookRow = Schemas["NotebookEntrySummaryOut"];
export type CheckpointKind = Schemas["NotebookCheckpointIn"]["kind"];

export type Mark = NonNullable<Schemas["ProseSpan"]["marks"]>[number];
export interface Span {
  text: string;
  marks?: Mark[] | null;
}

/** The marks in the order they're kept, and how each is named and typed. */
export const MARKS: readonly { mark: Mark; label: string; keys: string }[] = [
  { mark: "bold", label: "Bold", keys: "Mod+B" },
  { mark: "italic", label: "Italic", keys: "Mod+I" },
  { mark: "underline", label: "Underline", keys: "Mod+U" },
  { mark: "code", label: "Code", keys: "Mod+E" },
  { mark: "subscript", label: "Subscript", keys: "Mod+," },
  { mark: "superscript", label: "Superscript", keys: "Mod+." },
];
const MARK_ORDER = new Map(MARKS.map((m, i) => [m.mark, i]));

export interface Step {
  key: string;
  text: string;
  checked: boolean;
}

interface Keyed {
  /** The editor's own name for it: its block ID once Iki has given it one. */
  key: string;
  block_id?: string;
}

export type Block = Keyed &
  (
    | { kind: "section"; date: string; heading: string }
    | { kind: "prose"; prose: Span[]; method: boolean }
    | { kind: "checklist"; steps: Step[]; method: boolean }
    | { kind: "image"; image: string | null; caption: string }
    | { kind: "file"; file: string | null; caption: string }
    // A protocol’s step (ADR 0335), copied from the version the entry started from: kept
    // as it is, never written in the entry. Its outcome is recorded apart from the body.
    | { kind: "step"; instruction: string; required: boolean; source_block_id?: string }
    | { kind: "prompt"; prompt_label: string; prompt_hint?: string; prompt_answer?: string }
    | { kind: "table"; table: Schemas["NotebookResultTable"] }
  );
export type BlockKind = Block["kind"];
/** The kinds this editor inserts into a document. */
export type WrittenKind = Exclude<BlockKind, "step" | "prompt" | "table">;

let counter = 0;
/** A key for a block or step the editor made: never a block ID's shape. */
export function newKey(): string {
  counter += 1;
  return `new-${Date.now().toString(36)}-${String(counter)}`;
}

/** Today, where the person is: a new section's date. */
export function today(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${String(now.getFullYear())}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function emptyBlock(kind: WrittenKind, date: string = today()): Block {
  const key = newKey();
  switch (kind) {
    case "section":
      return { key, kind, date, heading: "" };
    case "prose":
      return { key, kind, prose: [], method: false };
    case "checklist":
      return { key, kind, steps: [{ key: newKey(), text: "", checked: false }], method: false };
    case "image":
      return { key, kind, image: null, caption: "" };
    case "file":
      return { key, kind, file: null, caption: "" };
  }
}

// --- Prose spans ---------------------------------------------------------------------

function sameMarks(
  a: readonly Mark[] | null | undefined,
  b: readonly Mark[] | null | undefined,
): boolean {
  const x = a ?? [];
  const y = b ?? [];
  return x.length === y.length && x.every((m, i) => m === y[i]);
}

function sortMarks(marks: Iterable<Mark>): Mark[] {
  return [...new Set(marks)].sort((a, b) => (MARK_ORDER.get(a) ?? 0) - (MARK_ORDER.get(b) ?? 0));
}

/** Spans as Iki keeps them: no empty text, marks in order, neighbours with the same marks
 * joined, and no null characters, which it refuses. */
export function normalize(spans: readonly Span[]): Span[] {
  const out: Span[] = [];
  for (const span of spans) {
    const text = span.text.replaceAll("\u0000", "");
    if (!text) continue;
    const marks = sortMarks(span.marks ?? []);
    const last = out[out.length - 1];
    if (last && sameMarks(last.marks, marks)) {
      last.text += text;
    } else {
      out.push(marks.length ? { text, marks } : { text });
    }
  }
  return out;
}

export function textOf(spans: readonly Span[]): string {
  return spans.map((s) => s.text).join("");
}

/** The spans between two offsets in their text. */
export function sliceSpans(spans: readonly Span[], start: number, end: number): Span[] {
  const out: Span[] = [];
  let at = 0;
  for (const span of spans) {
    const from = Math.max(start, at);
    const to = Math.min(end, at + span.text.length);
    if (from < to) out.push({ ...span, text: span.text.slice(from - at, to - at) });
    at += span.text.length;
  }
  return normalize(out);
}

/** The marks on the character before `offset` (or after it, at the start): what typing
 * there continues. */
export function marksAt(spans: readonly Span[], offset: number): Mark[] {
  let at = 0;
  for (const span of spans) {
    const end = at + span.text.length;
    if (offset > at && offset <= end) return span.marks ?? [];
    if (offset === 0 && at === 0) return span.marks ?? [];
    at = end;
  }
  return [];
}

/** Whether every character between the offsets has the mark. */
export function hasMark(spans: readonly Span[], start: number, end: number, mark: Mark): boolean {
  if (start === end) return marksAt(spans, start).includes(mark);
  const part = sliceSpans(spans, start, end);
  return part.length > 0 && part.every((s) => (s.marks ?? []).includes(mark));
}

/** Adds the mark to the text between the offsets, or takes it off if all of it has it.
 * Subscript and superscript exclude each other. */
export function toggleMark(spans: readonly Span[], start: number, end: number, mark: Mark): Span[] {
  if (start >= end) return normalize(spans);
  const removing = hasMark(spans, start, end, mark);
  const total = textOf(spans).length;
  const middle = sliceSpans(spans, start, end).map((s) => {
    const marks = new Set(s.marks ?? []);
    if (removing) {
      marks.delete(mark);
    } else {
      marks.add(mark);
      if (mark === "subscript") marks.delete("superscript");
      if (mark === "superscript") marks.delete("subscript");
    }
    return { text: s.text, marks: sortMarks(marks) };
  });
  return normalize([...sliceSpans(spans, 0, start), ...middle, ...sliceSpans(spans, end, total)]);
}

/** The spans with `text` in place of what's between the offsets, carrying `marks`. */
export function replaceText(
  spans: readonly Span[],
  start: number,
  end: number,
  text: string,
  marks: readonly Mark[] = marksAt(spans, start),
): Span[] {
  const total = textOf(spans).length;
  return normalize([
    ...sliceSpans(spans, 0, start),
    { text, marks: [...marks] },
    ...sliceSpans(spans, end, total),
  ]);
}

// --- Between the editor and Iki ------------------------------------------------------

/** The editor's blocks from Iki's: each block's ID is its key. */
export function fromServer(body: readonly ServerBlock[]): Block[] {
  return body.map((b): Block => {
    const key = b.block_id ?? newKey();
    const id = b.block_id ? { block_id: b.block_id } : {};
    switch (b.kind) {
      case "section":
        return { key, ...id, kind: "section", date: b.date, heading: b.heading };
      case "prose":
        return { key, ...id, kind: "prose", prose: normalize(b.prose), method: b.method === true };
      case "checklist":
        return {
          key,
          ...id,
          kind: "checklist",
          steps: b.steps.map((s) => ({ key: newKey(), text: s.text, checked: s.checked })),
          method: b.method === true,
        };
      case "image":
        return { key, ...id, kind: "image", image: b.image, caption: b.caption };
      case "file":
        return { key, ...id, kind: "file", file: b.file, caption: b.caption };
      case "prompt":
        return {
          key,
          ...id,
          kind: "prompt",
          prompt_label: b.prompt_label,
          ...(b.prompt_hint ? { prompt_hint: b.prompt_hint } : {}),
          ...(b.prompt_answer ? { prompt_answer: b.prompt_answer } : {}),
        };
      case "step":
        return {
          key,
          ...id,
          kind: "step",
          instruction: b.instruction,
          required: b.required,
          ...(b.source_block_id ? { source_block_id: b.source_block_id } : {}),
        };
      case "table":
        return { key, ...id, kind: "table", table: b.table };
    }
  });
}

/** What isn't ready to save in a block yet, in words: nothing if it can be saved. */
export function blockProblem(block: Block): string | null {
  switch (block.kind) {
    case "section":
      if (!/^\d{4}-\d{2}-\d{2}$/.test(block.date)) return "Choose the section’s date.";
      if (!block.heading.trim()) return "Give the section a heading.";
      if (block.heading.length > 200) return "Shorten the heading to 200 characters.";
      return null;
    case "prose": {
      const long = block.prose.some((s) => s.text.length > 10000);
      if (long) return "Split this text: a run of text can be at most 10,000 characters.";
      return null;
    }
    case "checklist": {
      const steps = block.steps.filter((s) => s.text.trim());
      if (!steps.length) return "Write at least one step.";
      if (steps.length > 100) return "A checklist can have at most 100 steps.";
      if (steps.some((s) => s.text.length > 1000)) {
        return "Shorten the step: a step can be at most 1,000 characters.";
      }
      return null;
    }
    case "image":
    case "file": {
      const id = block.kind === "image" ? block.image : block.file;
      if (!id) return block.kind === "image" ? "Upload the image." : "Upload the file.";
      if (!block.caption.trim()) return "Add a caption.";
      if (block.caption.length > 2000) return "Shorten the caption to 2,000 characters.";
      return null;
    }
    case "step":
    case "prompt":
    case "table":
      return null;
  }
}

/** The block as Iki takes it, whether or not it's complete. */
export function serialize(block: Block): ServerBlock {
  const id = block.block_id ? { block_id: block.block_id } : {};
  switch (block.kind) {
    case "section":
      return { ...id, kind: "section", date: block.date, heading: block.heading.trim() };
    case "prose":
      return {
        ...id,
        kind: "prose",
        prose: normalize(block.prose),
        ...(block.method ? { method: true } : {}),
      };
    case "checklist":
      return {
        ...id,
        kind: "checklist",
        steps: block.steps
          .filter((s) => s.text.trim())
          .map((s) => ({ text: s.text.replaceAll("\u0000", ""), checked: s.checked })),
        ...(block.method ? { method: true } : {}),
      };
    case "image":
      return { ...id, kind: "image", image: block.image ?? "", caption: block.caption.trim() };
    case "file":
      return { ...id, kind: "file", file: block.file ?? "", caption: block.caption.trim() };
    case "prompt":
      return {
        ...id,
        kind: "prompt",
        prompt_label: block.prompt_label,
        ...(block.prompt_hint !== undefined ? { prompt_hint: block.prompt_hint } : {}),
        ...(block.prompt_answer !== undefined ? { prompt_answer: block.prompt_answer } : {}),
      };
    case "step":
      // Sent back exactly as Iki gave it.
      return {
        ...id,
        kind: "step",
        instruction: block.instruction,
        required: block.required,
        ...(block.source_block_id ? { source_block_id: block.source_block_id } : {}),
      };
    case "table":
      return { ...id, kind: "table", table: block.table };
  }
}

/** What an autosave sends: each complete block as it is, each incomplete one as it was
 * last saved, or not at all if it never was. `keys` names each sent block's editor key,
 * in order, so the IDs Iki gives new blocks can be put on them. */
export function savable(
  blocks: readonly Block[],
  lastSaved: ReadonlyMap<string, ServerBlock>,
): { body: ServerBlock[]; keys: string[]; held: string[] } {
  const body: ServerBlock[] = [];
  const keys: string[] = [];
  const held: string[] = [];
  for (const block of blocks) {
    // A text block never typed in is a place to write, not yet part of the entry.
    if (block.kind === "prose" && !block.prose.length && !lastSaved.has(block.key)) continue;
    if (blockProblem(block) === null) {
      body.push(serialize(block));
      keys.push(block.key);
      continue;
    }
    held.push(block.key);
    const saved = lastSaved.get(block.key);
    if (saved) {
      body.push(saved);
      keys.push(block.key);
    }
  }
  return { body, keys, held };
}

function withoutId(block: ServerBlock): Partial<ServerBlock> {
  const copy: Partial<ServerBlock> = { ...block };
  delete copy.block_id;
  return copy;
}

/** Two blocks with the same content, whatever their IDs. */
export function sameContent(a: ServerBlock | undefined, b: ServerBlock | undefined): boolean {
  if (!a || !b) return a === b;
  return JSON.stringify(canonical(withoutId(a))) === JSON.stringify(canonical(withoutId(b)));
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value)
        .filter(([, v]) => v !== null && v !== undefined && v !== false)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([k, v]) => [k, canonical(v)]),
    );
  }
  return value;
}

export function sameBody(a: readonly ServerBlock[], b: readonly ServerBlock[]): boolean {
  return (
    a.length === b.length &&
    a.every((x, i) => x.block_id === b[i]?.block_id && sameContent(x, b[i]))
  );
}

// --- Reading blocks -------------------------------------------------------------------

const KIND_LABEL: Record<BlockKind, string> = {
  section: "Section",
  prose: "Text",
  checklist: "Checklist",
  image: "Image",
  file: "File",
  step: "Protocol step",
  prompt: "Prompt",
  table: "Result table",
};

function clip(text: string, length = 48): string {
  const one = text.replace(/\s+/g, " ").trim();
  return one.length > length ? `${one.slice(0, length - 1).trimEnd()}…` : one;
}

/** A block in a sentence, as history and conflicts name it: Section “Day 1”. */
export function blockLabel(block: ServerBlock): string {
  const kind = KIND_LABEL[block.kind];
  const text =
    block.kind === "section"
      ? block.heading
      : block.kind === "prose"
        ? textOf(block.prose)
        : block.kind === "checklist"
          ? (block.steps[0]?.text ?? "")
          : block.kind === "step"
            ? block.instruction
            : block.kind === "prompt"
              ? block.prompt_label
              : block.kind === "table"
                ? block.table.type
                : block.caption;
  const shown = clip(text);
  return shown ? `${kind} “${shown}”` : block.kind === "prose" ? "Empty text" : kind;
}

/** A date as a section shows it: 30 Nov 2026. */
export function sectionDate(value: string): string {
  const [y, m, d] = value.split("-").map(Number);
  if (!y || !m || !d) return value;
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

// --- Starting from a revision ----------------------------------------------------------

/** What starting a new entry from a revision copies, as Iki does (ADR 0335): each
 * section's heading, dated for the new entry, and the text and checklists marked as
 * method, unchecked. What it leaves behind, block by block. */
export function startedFrom(
  body: readonly ServerBlock[],
  date: string,
): { carried: ServerBlock[]; left: ServerBlock[] } {
  const carried: ServerBlock[] = [];
  const left: ServerBlock[] = [];
  for (const block of body) {
    if (block.kind === "section") {
      carried.push({ kind: "section", date, heading: block.heading });
    } else if (block.kind === "prose" && block.method === true) {
      carried.push({ kind: "prose", prose: block.prose, method: true });
    } else if (block.kind === "checklist" && block.method === true) {
      carried.push({
        kind: "checklist",
        steps: block.steps.map((s) => ({ text: s.text, checked: false })),
        method: true,
      });
    } else {
      left.push(block);
    }
  }
  return { carried, left };
}

// --- Comparing documents --------------------------------------------------------------

export interface Piece {
  op: "same" | "added" | "removed";
  text: string;
}

const MAX_CELLS = 4_000_000;

function tokens(text: string): string[] {
  return text.match(/\s+|[\p{L}\p{N}_]+|[^\s\p{L}\p{N}_]/gu) ?? [];
}

function joined(pieces: Piece[]): Piece[] {
  const out: Piece[] = [];
  for (const piece of pieces) {
    const last = out[out.length - 1];
    if (last?.op === piece.op) last.text += piece.text;
    else if (piece.text) out.push({ ...piece });
  }
  return out;
}

/** What changed between two texts, word by word: the longest run they share kept, the
 * rest removed and added. Very long texts that share little are compared whole. */
export function wordDiff(before: string, after: string): Piece[] {
  if (before === after) return before ? [{ op: "same", text: before }] : [];
  const a = tokens(before);
  const b = tokens(after);
  // What they start and end with alike is kept as it is, so long texts with a small
  // change compare quickly.
  let head = 0;
  while (head < a.length && head < b.length && a[head] === b[head]) head++;
  let tail = 0;
  while (
    tail < a.length - head &&
    tail < b.length - head &&
    a[a.length - 1 - tail] === b[b.length - 1 - tail]
  ) {
    tail++;
  }
  const x = a.slice(head, a.length - tail);
  const y = b.slice(head, b.length - tail);
  const pieces: Piece[] = [{ op: "same", text: a.slice(0, head).join("") }];
  if ((x.length + 1) * (y.length + 1) > MAX_CELLS) {
    pieces.push({ op: "removed", text: x.join("") }, { op: "added", text: y.join("") });
  } else {
    const n = x.length;
    const m = y.length;
    const width = m + 1;
    const table = new Uint32Array((n + 1) * width);
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        table[i * width + j] =
          x[i] === y[j]
            ? (table[(i + 1) * width + j + 1] ?? 0) + 1
            : Math.max(table[(i + 1) * width + j] ?? 0, table[i * width + j + 1] ?? 0);
      }
    }
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (x[i] === y[j]) {
        pieces.push({ op: "same", text: x[i] ?? "" });
        i++;
        j++;
      } else if ((table[(i + 1) * width + j] ?? 0) >= (table[i * width + j + 1] ?? 0)) {
        pieces.push({ op: "removed", text: x[i] ?? "" });
        i++;
      } else {
        pieces.push({ op: "added", text: y[j] ?? "" });
        j++;
      }
    }
    for (; i < n; i++) pieces.push({ op: "removed", text: x[i] ?? "" });
    for (; j < m; j++) pieces.push({ op: "added", text: y[j] ?? "" });
  }
  pieces.push({ op: "same", text: a.slice(a.length - tail).join("") });
  return joined(pieces);
}

export type BlockChange = "same" | "added" | "removed" | "edited" | "moved" | "edited-moved";

export interface DiffRow {
  change: BlockChange;
  before?: ServerBlock;
  after?: ServerBlock;
}

/** Two documents, block by block, as the later one reads: each block added, edited,
 * moved or the same, and each removed one where it was. Blocks are matched by their IDs,
 * as Iki's edit history matches them. */
export function diffBodies(
  before: readonly ServerBlock[],
  after: readonly ServerBlock[],
): DiffRow[] {
  const old = new Map(before.filter((b) => b.block_id).map((b) => [b.block_id ?? "", b]));
  const kept = new Set(after.map((b) => b.block_id).filter((id) => id && old.has(id)));
  const oldOrder = before.flatMap((b) => (b.block_id && kept.has(b.block_id) ? [b.block_id] : []));
  const newOrder = after.flatMap((b) => (b.block_id && kept.has(b.block_id) ? [b.block_id] : []));
  // Moved: kept blocks that aren't in the longest run in the same order in both.
  const stayed = longestCommon(oldOrder, newOrder);
  const rows: DiffRow[] = [];
  const removedBefore = new Map<string | undefined, ServerBlock[]>();
  let previousKept: string | undefined;
  for (const block of before) {
    if (block.block_id && kept.has(block.block_id)) {
      previousKept = block.block_id;
    } else {
      const list = removedBefore.get(previousKept) ?? [];
      list.push(block);
      removedBefore.set(previousKept, list);
    }
  }
  const flush = (anchor: string | undefined) => {
    for (const block of removedBefore.get(anchor) ?? [])
      rows.push({ change: "removed", before: block });
    removedBefore.delete(anchor);
  };
  flush(undefined);
  for (const block of after) {
    const was = block.block_id ? old.get(block.block_id) : undefined;
    if (!was || !block.block_id || !kept.has(block.block_id)) {
      rows.push({ change: "added", after: block });
      continue;
    }
    const edited = !sameContent(was, block);
    const moved = !stayed.has(block.block_id);
    rows.push({
      change: edited && moved ? "edited-moved" : edited ? "edited" : moved ? "moved" : "same",
      before: was,
      after: block,
    });
    flush(block.block_id);
  }
  for (const anchor of [...removedBefore.keys()]) flush(anchor);
  return rows;
}

function longestCommon(
  a: readonly (string | undefined)[],
  b: readonly (string | undefined)[],
): Set<string> {
  const n = a.length;
  const m = b.length;
  const width = m + 1;
  const table = new Uint32Array((n + 1) * width);
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      table[i * width + j] =
        a[i] === b[j]
          ? (table[(i + 1) * width + j + 1] ?? 0) + 1
          : Math.max(table[(i + 1) * width + j] ?? 0, table[i * width + j + 1] ?? 0);
    }
  }
  const out = new Set<string>();
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      const id = a[i];
      if (id) out.add(id);
      i++;
      j++;
    } else if ((table[(i + 1) * width + j] ?? 0) >= (table[i * width + j + 1] ?? 0)) {
      i++;
    } else {
      j++;
    }
  }
  return out;
}

// --- Two people's changes -------------------------------------------------------------

export interface Conflict {
  /** The editor's key for the block: its block ID. */
  key: string;
  /** As it was when this editor last saved. */
  base: ServerBlock | undefined;
  /** This person's version, or undefined if they removed it. */
  mine: Block | undefined;
  /** The other person's, or undefined if they removed it. */
  theirs: ServerBlock | undefined;
}

export interface Merged {
  blocks: Block[];
  conflicts: Conflict[];
  /** The blocks that came in from the other person's save. */
  taken: ServerBlock[];
}

/**
 * This person's document and another's save, from the document they both started from
 * (`base`), block by block: a block only one of them changed takes that change, a block
 * both changed the same way is kept, and one they changed differently is a conflict for
 * the person to settle. The other's order is kept, with this person's new blocks after
 * the block they followed.
 */
export function merge(
  base: readonly ServerBlock[],
  mine: readonly Block[],
  theirs: readonly ServerBlock[],
  resolved: ReadonlyMap<string, "mine" | "theirs"> = new Map(),
): Merged {
  const baseById = new Map(base.map((b) => [b.block_id ?? "", b]));
  const mineById = new Map(mine.filter((b) => b.block_id).map((b) => [b.block_id ?? "", b]));
  const theirsById = new Map(theirs.map((b) => [b.block_id ?? "", b]));
  const conflicts: Conflict[] = [];
  const taken: ServerBlock[] = [];
  const result: Block[] = [];
  const placed = new Set<string>();
  const choose = (id: string): Block | undefined => {
    const was = baseById.get(id);
    const my = mineById.get(id);
    const their = theirsById.get(id);
    const myChanged = !sameContent(was, my ? serialize(my) : undefined);
    const theirChanged = !sameContent(was, their);
    const take = (block: ServerBlock | undefined): Block | undefined => {
      if (!block) return undefined;
      taken.push(block);
      const [converted] = fromServer([block]);
      return converted;
    };
    if (!theirChanged) return my;
    if (!myChanged) return take(their);
    if (sameContent(my ? serialize(my) : undefined, their)) return my;
    const choice = resolved.get(id);
    if (choice === "mine") return my;
    if (choice === "theirs") return take(their);
    conflicts.push({ key: id, base: was, mine: my, theirs: their });
    return my ?? take(their);
  };
  for (const block of theirs) {
    const id = block.block_id ?? "";
    placed.add(id);
    const chosen = choose(id);
    if (chosen) result.push(chosen);
  }
  // Blocks they removed, or never had: this person's, where they were.
  for (const [index, block] of mine.entries()) {
    const id = block.block_id;
    if (id && placed.has(id)) continue;
    if (id) {
      placed.add(id);
      const chosen = baseById.has(id) ? choose(id) : block;
      if (!chosen) continue;
    }
    // After the nearest block before it that's in the result.
    let at = 0;
    for (let i = index - 1; i >= 0; i--) {
      const before = mine[i];
      const found = before ? result.findIndex((b) => b.key === before.key) : -1;
      if (found >= 0) {
        at = found + 1;
        break;
      }
    }
    result.splice(at, 0, block);
  }
  return { blocks: result, conflicts, taken };
}

// --- Queries ---------------------------------------------------------------------------

export function isNotebookType(type: EntityType | undefined): boolean {
  return isA(type, NOTEBOOK_ENTRY);
}

/** The notebook entry types installed: the plain entry first, then its subtypes. */
export function entryTypes(types: readonly EntityType[]): EntityType[] {
  return types
    .filter((t) => isA(t, NOTEBOOK_ENTRY) && !t.abstract)
    .sort((a, b) =>
      a.name === NOTEBOOK_ENTRY
        ? -1
        : b.name === NOTEBOOK_ENTRY
          ? 1
          : a.label.localeCompare(b.label),
    );
}

export function draftQuery(id: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "draft", id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/draft", {
          params: { path: { ref: id } },
          signal,
        }),
      ),
    // The editor holds its own copy once it has read it: a refetch mustn't move it.
    staleTime: Infinity,
  });
}

export function editsQuery(id: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "edits", id],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-entries/{ref}/edits", {
            params: { path: { ref: id }, query: page },
            signal,
          }),
        ),
      ),
  });
}

export function savedEditQuery(id: string, sequence: number) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "edits", id, sequence],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/edits/{sequence}", {
          params: { path: { ref: id, sequence } },
          signal,
        }),
      ),
    staleTime: Infinity,
  });
}

export function childrenQuery(id: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "children", id],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-entries/{ref}/children", {
            params: { path: { ref: id }, query: page },
            signal,
          }),
        ),
      ),
  });
}

export function foldersQuery(projectId: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "folders", projectId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/projects/{project_id}/notebook/folders", {
            params: { path: { project_id: projectId }, query: page },
            signal,
          }),
        ),
      ),
  });
}

export interface EntryFilter {
  /** A folder's ID, "root" for the entries in none, or "" for any. */
  folder: string;
  q: string;
  archived: boolean;
}

export function entriesQuery(projectId: string, filter: EntryFilter, limit = 50) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "entries", projectId, filter, limit],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/notebook/entries", {
          params: {
            path: { project_id: projectId },
            query: {
              limit,
              ...(filter.folder === "root"
                ? { root: true }
                : filter.folder
                  ? { folder: filter.folder }
                  : {}),
              ...(filter.q.trim() ? { q: filter.q.trim() } : {}),
              ...(filter.archived ? { archived: true } : {}),
            },
          },
          signal,
        }),
      ),
  });
}

// --- Folders ----------------------------------------------------------------------------

export interface FolderNode {
  folder: NotebookFolder;
  depth: number;
  children: FolderNode[];
}

/** The folders as a tree, each level by name. A folder whose parent isn't listed (it was
 * archived) is at the root. */
export function folderTree(folders: readonly NotebookFolder[]): FolderNode[] {
  const ids = new Set(folders.map((f) => f.id));
  const byParent = new Map<string, NotebookFolder[]>();
  for (const folder of folders) {
    const parent = folder.parent && ids.has(folder.parent) ? folder.parent : "";
    byParent.set(parent, [...(byParent.get(parent) ?? []), folder]);
  }
  const build = (parent: string, depth: number, seen: Set<string>): FolderNode[] =>
    (byParent.get(parent) ?? [])
      .filter((f) => !seen.has(f.id))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }))
      .map((folder) => ({
        folder,
        depth,
        children: build(folder.id, depth + 1, new Set([...seen, folder.id])),
      }));
  return build("", 0, new Set());
}

/** The tree in the order it's shown, each folder with its depth. */
export function flatTree(nodes: readonly FolderNode[]): FolderNode[] {
  return nodes.flatMap((n) => [n, ...flatTree(n.children)]);
}

/** A folder and every folder in it: where it can't be moved into. */
export function withinFolder(folders: readonly NotebookFolder[], id: string): Set<string> {
  const out = new Set([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const f of folders) {
      if (f.parent && out.has(f.parent) && !out.has(f.id)) {
        out.add(f.id);
        grew = true;
      }
    }
  }
  return out;
}

/** A folder's path from the notebook's root: ["Assays", "ELISA"]. */
export function folderPath(
  folders: readonly NotebookFolder[],
  id: string | null,
): NotebookFolder[] {
  const byId = new Map(folders.map((f) => [f.id, f]));
  const path: NotebookFolder[] = [];
  const seen = new Set<string>();
  for (
    let at = id ? byId.get(id) : undefined;
    at && !seen.has(at.id);
    at = at.parent ? byId.get(at.parent) : undefined
  ) {
    seen.add(at.id);
    path.unshift(at);
  }
  return path;
}

/** An entry's latest revisions, newest first: the ones to start from or compare. */
export type StepOutcome = Schemas["ProtocolStepOut"];
export type ProtocolRun = Schemas["ProtocolRunOut"];

/** The protocol version an entry started from and each step's outcome (ADR 0335): kept
 * under ENTITIES, as recording an outcome makes a revision of the entry. */
export function protocolRunQuery(id: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "protocol-run", id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/protocol-run", {
          params: { path: { ref: id } },
          signal,
        }),
      ),
  });
}

/** Each protocol outcome is linked to the corresponding run block by Iki. */
export function stepOutcomes(
  body: readonly (Block | ServerBlock)[],
  outcomes: readonly StepOutcome[],
): Map<string, StepOutcome> {
  const rows = new Map(outcomes.map((row) => [row.entry_block_id, row]));
  const paired = new Map<string, StepOutcome>();
  for (const block of body) {
    if (block.kind !== "step" || !block.block_id) continue;
    const row = rows.get(block.block_id);
    if (row) paired.set(block.block_id, row);
  }
  return paired;
}

export function recentRevisionsQuery(ref: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "revisions", ref.toUpperCase(), "recent"],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/revisions", {
          params: { path: { ref }, query: { limit: 100 } },
          signal,
        }),
      ),
  });
}

/** A project's entries, most recently edited first, a page at a time. */
export function entryPagesQuery(projectId: string, filter: EntryFilter) {
  return infiniteQueryOptions({
    queryKey: [...NOTEBOOK, "entries", projectId, filter, "pages"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/notebook/entries", {
          params: {
            path: { project_id: projectId },
            query: {
              limit: 50,
              ...(filter.folder === "root"
                ? { root: true }
                : filter.folder
                  ? { folder: filter.folder }
                  : {}),
              ...(filter.q.trim() ? { q: filter.q.trim() } : {}),
              ...(filter.archived ? { archived: true } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** An entry picked in a dialog: one of a project's, found by its ID or title. */
export interface PickedEntry {
  id: string;
  row: NotebookRow;
}

/** A project's entries that `typed` finds, for a picker, less those `keep` turns down. */
export function entryPickerQuery(
  projectId: string,
  typed: string,
  keep: (row: NotebookRow) => boolean = () => true,
) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "entries", projectId, "picker", typed.trim()],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/notebook/entries", {
          params: {
            path: { project_id: projectId },
            query: { limit: 20, ...(typed.trim() ? { q: typed.trim() } : {}) },
          },
          signal,
        }),
      ),
    select: (page): Matches<PickedEntry> => ({
      items: page.items.filter(keep).map((row) => ({ id: row.id, row })),
      more: Boolean(page.next_cursor),
    }),
  });
}

export interface Group<B> {
  section: (B & { kind: "section" }) | null;
  blocks: B[];
}

/** The blocks in runs, each starting at a dated section: the margin shows its date. */
export function grouped<B extends { kind: string; key?: string }>(
  blocks: readonly B[],
): Group<B>[] {
  const groups: Group<B>[] = [];
  for (const block of blocks) {
    if (block.kind === "section" || !groups.length) {
      groups.push({
        section: block.kind === "section" ? (block as B & { kind: "section" }) : null,
        blocks: [],
      });
    }
    groups[groups.length - 1]?.blocks.push(block);
  }
  return groups;
}

// --- History ----------------------------------------------------------------------------

export interface Checkpointed {
  checkpoint: NotebookEdit | null;
  autosaves: NotebookEdit[];
}

/** The edits, newest first, as the history reads them: the draft's autosaves not in a
 * revision yet, then each checkpoint with the autosaves it made a revision of (those
 * between it and the checkpoint before). */
export function timelineOf(edits: readonly NotebookEdit[]): Checkpointed[] {
  const out: Checkpointed[] = [];
  let open: Checkpointed = { checkpoint: null, autosaves: [] };
  for (const edit of edits) {
    if (edit.revision === null) {
      open.autosaves.push(edit);
      continue;
    }
    if (open.checkpoint || open.autosaves.length) out.push(open);
    open = { checkpoint: edit, autosaves: [] };
  }
  if (open.checkpoint || open.autosaves.length) out.push(open);
  return out;
}
