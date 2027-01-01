/**
 * A project's notebook (ADR 0335): its entries' documents as the editor holds them, and
 * what the pages read. An entry's body is an ordered list of blocks, each with an ID Iki
 * gives it that stays the same across revisions: dated sections, prose made of literal
 * text spans with a few marks, checklists, captioned images and files, working tables and
 * the values they name, and the steps of a protocol it started from, which it keeps as
 * they were copied.
 *
 * The editor works on its own copy (`Block`), which can hold what Iki wouldn't take yet,
 * such as an image still uploading or a caption being written, and sends Iki the document
 * as it can be saved (`savable`): each block as it is, or as it was last saved while it's
 * incomplete. Nothing typed is ever dropped to make a save go through.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import { everyPage, iki } from "./api";
import { exactFirst } from "./exact-first";
import type { Matches } from "./search-picker";
import { ENTITIES, isA, NOTEBOOK, type EntityType } from "./entities";
import {
  newValue,
  newWorkingTable,
  valuesFrom,
  valuesOf,
  withoutDerived,
  workingProblems,
  checkWorking,
  grammarInput,
  type NamedValue,
  type UnitInfo,
  type WorkingTable,
} from "./notebook-working";

export { NOTEBOOK };

export const NOTEBOOK_ENTRY = "iki/core.NotebookEntry";
/** The fields the editor and the notebook's own panels show, not the record's Values. */
export const NOTEBOOK_FIELDS = new Set([
  "body",
  "part_of",
  "started_from",
  "started_from_template",
  // What an addendum amends, and why: its page's amendment status says (ADR 0361).
  "amendment",
  // Its method and protocol run, which have sections of their own.
  "protocol_id",
  "protocol_revision",
  "no_established_method_reason",
  "protocol_version",
  "protocol_steps",
]);
/** As many blocks as an entry can have (its type's `max_items`). */
export const MAX_BLOCKS = 200;

export type ServerBlock = Schemas["NotebookDraftOut"]["body"][number];
export type Draft = Schemas["NotebookDraftOut"];
/** Why each save needs a reason: the entry's lock was lifted (ADR 0120). */
export type Correction = Schemas["NotebookCorrectionOut"];
export type NotebookEdit = Schemas["NotebookEditOut"];
export type SavedEdit = Schemas["NotebookSavedEditOut"];
export type NotebookChild = Schemas["NotebookChildOut"];
export type NotebookRow = Schemas["NotebookEntrySummaryOut"];
export type CheckpointKind = Schemas["NotebookCheckpointIn"]["kind"];

export type Mark = NonNullable<Schemas["ProseSpan"]["marks"]>[number];
export interface Span {
  text: string;
  marks?: Mark[] | null;
  /** A record, run or file mentioned with @: its ID. Its text is MENTION_TEXT, with no
   * marks, and each reader is shown the target as they can open it. */
  mention?: string | null;
}

/** What a mention's span holds as text: one character, where the target's name is shown. */
export const MENTION_TEXT = "@";

/** A span mentioning a record, run or file. */
export function mentionSpan(id: string): Span {
  return { text: MENTION_TEXT, mention: id };
}

/** The records, runs and files the spans mention, once each, in reading order. */
export function mentionsOf(spans: readonly Span[]): string[] {
  return [...new Set(spans.flatMap((s) => (s.mention ? [s.mention] : [])))];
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
    | Omit<Schemas["MentionBlock"], "block_id">
    | Omit<Schemas["EntityBlock"], "block_id">
    // A working table, and what's typed in its cells that isn't a number yet, by
    // `rowId:column`: held, as an incomplete caption is, until it's one.
    | { kind: "working_table"; working_table: WorkingTable; typed?: Record<string, string> }
    // Named values as typed: a value can be unnamed, or not a number, while it's written.
    | { kind: "working_values"; values: NamedValue[] }
  );
export type BlockKind = Block["kind"];
/** The kinds this editor inserts into a document. */
export type WrittenKind = Exclude<BlockKind, "step" | "prompt" | "table" | "mention" | "entity">;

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
    case "working_table":
      return { key, kind, working_table: newWorkingTable() };
    case "working_values":
      // A value to name, ready to type.
      return { key, kind, values: [newValue()] };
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
    // A mention stands alone, whatever's either side of it.
    if (span.mention) {
      out.push(mentionSpan(span.mention));
      continue;
    }
    const text = span.text.replaceAll("\u0000", "");
    if (!text) continue;
    const marks = sortMarks(span.marks ?? []);
    const last = out[out.length - 1];
    if (last && !last.mention && sameMarks(last.marks, marks)) {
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
  const part = sliceSpans(spans, start, end).filter((s) => !s.mention);
  return part.length > 0 && part.every((s) => (s.marks ?? []).includes(mark));
}

/** Adds the mark to the text between the offsets, or takes it off if all of it has it.
 * Subscript and superscript exclude each other. */
export function toggleMark(spans: readonly Span[], start: number, end: number, mark: Mark): Span[] {
  if (start >= end) return normalize(spans);
  const removing = hasMark(spans, start, end, mark);
  const total = textOf(spans).length;
  const middle = sliceSpans(spans, start, end).map((s) => {
    // A mention keeps its own look: marks are for text.
    if (s.mention) return s;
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
      case "working_table":
        return { key, ...id, kind: b.kind, working_table: b.working_table };
      case "working_values":
        return { key, ...id, kind: b.kind, values: valuesFrom(b.working_values) };
      case "mention":
        return { key, ...id, kind: "mention", entity_id: b.entity_id };
      case "entity":
        return {
          key,
          ...id,
          kind: "entity",
          entity_id: b.entity_id,
          ...(b.entity_revision != null ? { entity_revision: b.entity_revision } : {}),
          ...(b.entry_revision != null ? { entry_revision: b.entry_revision } : {}),
          ...(b.run_snapshot != null ? { run_snapshot: b.run_snapshot } : {}),
        };
    }
  });
}

/** What isn't ready to save in a block yet, in words: nothing if it can be saved. A
 * working block's problems can come from beside it (two named values of one name), so
 * they're found with the document's: `workingProblems`. */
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
    case "prompt":
      if ((block.prompt_answer ?? "").length > 10000) {
        return "Shorten the answer to 10,000 characters.";
      }
      return null;
    case "step":
    case "table":
    case "working_table":
    case "working_values":
    case "mention":
    case "entity":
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
        ...(block.prompt_answer?.trim()
          ? { prompt_answer: block.prompt_answer.replaceAll("\u0000", "") }
          : {}),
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
    case "working_table":
      // What Iki works out on each save (differences, and pins at a signature) isn't sent.
      return { ...id, kind: block.kind, working_table: withoutDerived(block.working_table) };
    case "working_values":
      return { ...id, kind: block.kind, working_values: valuesOf(block.values) };
    case "mention":
      return { ...id, kind: "mention", entity_id: block.entity_id };
    case "entity":
      // Its pins are Iki's to set, at a signing checkpoint: never sent back.
      return { ...id, kind: "entity", entity_id: block.entity_id };
  }
}

/** Which block this is, as Iki and the editor both know it: its ID once Iki gave it one,
 * its editor key till then. A block keeps the editor key it was made with after it's saved,
 * and a copy this browser kept keeps it too, so the two can differ: blocks are matched by
 * this, never by key alone. */
export function blockIdentity(block: { key: string; block_id?: string | null }): string {
  return block.block_id ?? block.key;
}

/** What an autosave sends: each complete block as it is, each incomplete one as it was
 * last saved, or not at all if it never was. `lastSaved` is by `blockIdentity`. `keys`
 * names each sent block's editor key, in order, so the IDs Iki gives new blocks can be put
 * on them. */
export async function savable(
  blocks: readonly Block[],
  lastSaved: ReadonlyMap<string, ServerBlock>,
  units?: ReadonlyMap<string, UnitInfo>,
): Promise<{ body: ServerBlock[]; keys: string[]; held: string[] }> {
  const body: ServerBlock[] = [];
  const keys: string[] = [];
  const held: string[] = [];
  const working = workingProblems(blocks, await checkWorking(grammarInput(blocks)), units);
  for (const block of blocks) {
    // A text block never typed in is a place to write, not yet part of the entry.
    const saved = lastSaved.get(blockIdentity(block));
    if (block.kind === "prose" && !block.prose.length && !saved) continue;
    if (blockProblem(block) === null && !working.has(block.key)) {
      body.push(serialize(block));
      keys.push(block.key);
      continue;
    }
    held.push(block.key);
    if (saved) {
      body.push(asSent(saved));
      keys.push(block.key);
    }
  }
  return { body, keys, held };
}

function withoutId(block: ServerBlock): Partial<ServerBlock> {
  const copy: Partial<ServerBlock> =
    block.kind === "working_table"
      ? { ...block, working_table: withoutDerived(block.working_table) }
      : { ...block };
  delete copy.block_id;
  return copy;
}

/** A block as the editor sends it: without what Iki sets itself on a save or a signing
 * checkpoint, such as a record block's pins, as `serialize` leaves them out. */
export function asSent(block: ServerBlock): ServerBlock {
  if (block.kind === "entity") {
    const id = block.block_id ? { block_id: block.block_id } : {};
    return { ...id, kind: "entity", entity_id: block.entity_id };
  }
  if (block.kind === "working_table") {
    return { ...block, working_table: withoutDerived(block.working_table) };
  }
  return block;
}

/** Whether the editor's document is the one Iki has, as far as the editor sends it: what
 * Iki pinned or worked out itself doesn't count as a difference. */
export function sameSent(mine: readonly ServerBlock[], iki: readonly ServerBlock[]): boolean {
  return sameBody(mine.map(asSent), iki.map(asSent));
}

/** Two blocks with the same content, whatever their IDs, and whatever Iki worked out on a
 * working table's save. */
export function sameContent(a: ServerBlock | undefined, b: ServerBlock | undefined): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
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
  mention: "Record mention",
  entity: "Record",
  working_table: "Working table",
  working_values: "Named working values",
};

/** A block's kind as people read it: Section, Text, Result table. */
export function blockKindLabel(kind: string): string {
  return (KIND_LABEL as Record<string, string | undefined>)[kind] ?? "Block";
}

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
                : "caption" in block
                  ? block.caption
                  : "";
  const shown = clip(text);
  return shown ? `${kind} “${shown}”` : block.kind === "prose" ? "Empty text" : kind;
}

/** The blocks held here, not saved as they are (see `savable`), as a page names them: by
 * what each is and says, numbered where two in the document would read the same. */
export function heldNames(blocks: readonly Block[], held: readonly string[]): string[] {
  if (!held.length) return [];
  const labels = blocks.map((block) => blockLabel(serialize(block)));
  const total = new Map<string, number>();
  for (const label of labels) total.set(label, (total.get(label) ?? 0) + 1);
  const seen = new Map<string, number>();
  const named = new Map<string, string>();
  blocks.forEach((block, i) => {
    const label = labels[i] ?? "";
    const n = (seen.get(label) ?? 0) + 1;
    seen.set(label, n);
    named.set(block.key, (total.get(label) ?? 0) > 1 ? `${label} ${String(n)}` : label);
  });
  return held.flatMap((key) => named.get(key) ?? []);
}

const AND = new Intl.ListFormat("en", { type: "conjunction" });

/** Blocks held here, said in a sentence: “Working table isn’t saved yet.” */
export function notSavedYet(names: readonly string[]): string {
  return `${AND.format(names)} ${names.length === 1 ? "isn’t" : "aren’t"} saved yet.`;
}

/** How a section's date is written, made once: an entry draws one for each of its
 * sections, and making a formatter costs more than using one (ADR 0381). */
let sectionDates: Intl.DateTimeFormat | undefined;

/** A date as a section shows it: 30 Nov 2026. */
export function sectionDate(value: string): string {
  const [y, m, d] = value.split("-").map(Number);
  if (!y || !m || !d) return value;
  sectionDates ??= new Intl.DateTimeFormat(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
  return sectionDates.format(new Date(Date.UTC(y, m - 1, d)));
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

/**
 * Two editions of a template, made comparable: a new edition is drafted with fresh block
 * IDs, so its blocks are matched to the earlier edition's by what they say. Blocks alike in
 * the same order are the same block; between them, a block of the same kind in the same
 * place is the same block, edited; the rest were added or removed. Each matched pair is
 * given the same ID, which is all `diffBodies` needs.
 */
export function alignEditions(
  before: readonly ServerBlock[],
  after: readonly ServerBlock[],
): { before: ServerBlock[]; after: ServerBlock[] } {
  const key = (block: ServerBlock) => JSON.stringify({ ...block, block_id: null });
  const a = before.map(key);
  const b = after.map(key);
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
  const ids: (string | null)[] = after.map(() => null);
  // Pairs blocks of a kind, in order, in a stretch between two alike.
  const pairGap = (from: [number, number], to: [number, number]) => {
    let j = from[1];
    for (let i = from[0]; i < to[0]; i++) {
      const kind = before[i]?.kind;
      while (j < to[1] && after[j]?.kind !== kind) j++;
      if (j >= to[1]) break;
      ids[j] = `e${String(i)}`;
      j++;
    }
  };
  let i = 0;
  let j = 0;
  let gap: [number, number] = [0, 0];
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      pairGap(gap, [i, j]);
      ids[j] = `e${String(i)}`;
      i++;
      j++;
      gap = [i, j];
    } else if ((table[(i + 1) * width + j] ?? 0) >= (table[i * width + j + 1] ?? 0)) {
      i++;
    } else {
      j++;
    }
  }
  pairGap(gap, [n, m]);
  return {
    before: before.map((block, k) => ({ ...block, block_id: `e${String(k)}` })),
    after: after.map((block, k) => ({ ...block, block_id: ids[k] ?? `n${String(k)}` })),
  };
}

// --- Two people's changes -------------------------------------------------------------

export interface Conflict {
  /** The block ID for a content conflict, or a key for the document's order. */
  key: string;
  /** As it was when this editor last saved. */
  base: ServerBlock | undefined;
  /** This person's version, or undefined if they removed it. */
  mine: Block | undefined;
  /** The other person's, or undefined if they removed it. */
  theirs: ServerBlock | undefined;
  /** For the document's order: the order of the blocks both people kept that each choice
   * gives. Moves that don't compete are in both. */
  order?: { mine: string[]; theirs: string[] };
}

export interface Merged {
  blocks: Block[];
  conflicts: Conflict[];
  /** The blocks that came in from the other person's save. */
  taken: ServerBlock[];
}

// Block IDs are assigned by Iki and cannot use this key.
export const ORDER_CONFLICT = "$order";

interface Moves {
  /** The moved blocks using the same tie break as notebook history. */
  moved: Set<string>;
  /** Every block that could have moved when there is more than one shortest edit. */
  possible: Set<string>;
}

function movedBlocks(base: readonly string[], side: readonly string[]): Moves {
  const position = new Map(base.map((id, index) => [id, index]));
  const sideIds = new Set(side);
  const before = base.filter((id) => sideIds.has(id));
  const after = side.filter((id) => position.has(id));
  if (before.every((id, index) => id === after[index])) {
    return { moved: new Set(), possible: new Set() };
  }
  const stayed = longestCommon(before, after);
  const moved = new Set(after.filter((id) => !stayed.has(id)));

  // In side order, an increasing sequence of base positions can stay in place.
  // For each block, find the longest such sequences ending and starting there.
  const blocks = after.map((id) => ({ id, position: position.get(id) ?? -1, left: 1, right: 1 }));
  for (const [index, block] of blocks.entries()) {
    for (const earlier of blocks.slice(0, index)) {
      if (earlier.position < block.position) block.left = Math.max(block.left, earlier.left + 1);
    }
  }
  for (const [index, block] of [...blocks.entries()].reverse()) {
    for (const later of blocks.slice(index + 1)) {
      if (block.position < later.position) block.right = Math.max(block.right, later.right + 1);
    }
  }

  // A block stayed for certain only if it is the sole candidate at its rank
  // among all longest sequences. Either block in an adjacent swap could move.
  const candidates = new Map<number, number>();
  const possible = new Set<string>();
  for (const block of blocks) {
    if (block.left + block.right - 1 === stayed.size) {
      candidates.set(block.left, (candidates.get(block.left) ?? 0) + 1);
    } else {
      possible.add(block.id);
    }
  }
  for (const block of blocks) {
    if ((candidates.get(block.left) ?? 0) > 1) possible.add(block.id);
  }
  return { moved, possible };
}

/** Each changed pair takes precedence over its base order. Two independent moves can
 * also change the order between the moved blocks as they settle around their anchors. */
function mergeOrder(
  base: readonly string[],
  mine: readonly string[],
  theirs: readonly string[],
  myMoves: Moves,
  theirMoves: Moves,
  preferred: "mine" | "theirs" | undefined,
): string[] | undefined {
  const myPosition = new Map(mine.map((id, index) => [id, index]));
  const theirPosition = new Map(theirs.map((id, index) => [id, index]));
  const moves = (id: string, mine: ReadonlySet<string>, theirs: ReadonlySet<string>) => {
    if (mine.has(id)) return theirs.has(id) ? "both" : "mine";
    return theirs.has(id) ? "theirs" : "neither";
  };
  interface Node {
    id: string;
    mine: number;
    theirs: number;
    moves: ReturnType<typeof moves>;
    possible: ReturnType<typeof moves>;
    before: Node[];
    after: Node[];
    incoming: number;
  }
  const nodes = base.map((id): Node => ({
    id,
    mine: myPosition.get(id) ?? -1,
    theirs: theirPosition.get(id) ?? -1,
    moves: moves(id, myMoves.moved, theirMoves.moved),
    possible: moves(id, myMoves.possible, theirMoves.possible),
    before: [],
    after: [],
    incoming: 0,
  }));

  const precedes = (before: Node, after: Node) => {
    before.after.push(after);
    after.before.push(before);
    after.incoming++;
  };
  for (const [index, a] of nodes.entries()) {
    for (const b of nodes.slice(index + 1)) {
      const myOrder = a.mine < b.mine;
      const theirOrder = a.theirs < b.theirs;
      // A shared move has incompatible destinations if it crosses an anchor on
      // one side only, or if two blocks both people moved disagree on their order.
      const sharedMove =
        (a.possible === "both" && (b.possible === "neither" || b.possible === "both")) ||
        (b.possible === "both" && a.possible === "neither");
      if (sharedMove && myOrder !== theirOrder) {
        precedes(a, b);
        precedes(b, a);
        continue;
      }

      const independent =
        (a.moves === "mine" && b.moves === "theirs") ||
        (a.moves === "theirs" && b.moves === "mine");
      if (independent && myOrder && theirOrder) continue;

      // In the base a precedes b, so a reversal on either side supplies the edge.
      if (myOrder && theirOrder) precedes(a, b);
      else precedes(b, a);
    }
  }

  const ordered: string[] = [];
  const emit = (node: Node) => {
    ordered.push(node.id);
    node.incoming = -1;
    for (const successor of node.after) {
      if (successor.incoming >= 0) successor.incoming--;
    }
  };
  while (ordered.length < nodes.length) {
    const next = nodes.find((node) => node.incoming === 0);
    if (next) {
      emit(next);
      continue;
    }
    let last = nodes.find((node) => node.incoming > 0);
    if (!preferred || !last) return undefined;

    // The last block finished on the forward walk belongs to a cycle with no
    // outside predecessors left. Walk backwards from it to find that group.
    // The chosen side supplies the order within the group.
    const seen = new Set<Node>();
    const walk = (node: Node, direction: "before" | "after") => {
      if (node.incoming < 0 || seen.has(node)) return;
      seen.add(node);
      for (const neighbor of node[direction]) walk(neighbor, direction);
      last = node;
    };
    for (const node of nodes) walk(node, "after");
    seen.clear();
    walk(last, "before");
    for (const node of [...seen].sort((a, b) => a[preferred] - b[preferred])) {
      emit(node);
    }
  }
  return ordered;
}

/** Merge each block's content and the order of the blocks from the common base. */
export function merge(
  base: readonly ServerBlock[],
  mine: readonly Block[],
  theirs: readonly ServerBlock[],
  resolved: ReadonlyMap<string, "mine" | "theirs"> = new Map(),
): Merged {
  const baseById = new Map(base.flatMap((b) => (b.block_id ? ([[b.block_id, b]] as const) : [])));
  // Matched by ID, and given back with the editor's keys, so a block saved here keeps its key.
  const mineById = new Map(mine.map((b) => [blockIdentity(b), b]));
  const keyOf = (id: string) => mineById.get(id)?.key ?? id;
  const idOfKey = new Map(mine.map((b) => [b.key, blockIdentity(b)]));
  const choices = new Map([...resolved].map(([key, side]) => [idOfKey.get(key) ?? key, side]));
  const theirsById = new Map(theirs.map((b) => [b.block_id ?? newKey(), b]));
  const baseOrder = [...baseById.keys()];
  const myOrder = [...mineById.keys()];
  const theirOrder = [...theirsById.keys()];
  const myMoves = movedBlocks(baseOrder, myOrder);
  const theirMoves = movedBlocks(baseOrder, theirOrder);
  const conflicts: Conflict[] = [];
  const taken: ServerBlock[] = [];
  const choose = (id: string): Block | undefined => {
    const was = baseById.get(id);
    const my = mineById.get(id);
    const their = theirsById.get(id);
    const myVersion = my ? serialize(my) : undefined;
    const myChanged = !sameContent(was, myVersion) || (!their && myMoves.possible.has(id));
    const theirChanged = !sameContent(was, their) || (!my && theirMoves.possible.has(id));
    const take = (block: ServerBlock | undefined): Block | undefined => {
      if (!block) return undefined;
      taken.push(block);
      const [converted] = fromServer([block]);
      return converted && { ...converted, key: keyOf(id) };
    };
    if (!theirChanged) return my;
    if (!myChanged) return take(their);
    if (sameContent(myVersion, their)) return my;
    const choice = choices.get(id);
    if (choice === "mine") return my;
    if (choice === "theirs") return take(their);
    conflicts.push({ key: keyOf(id), base: was, mine: my, theirs: their });
    // The editor remerges this preview on resolution. Keep our version, including
    // a local deletion, so it is still available when that choice is applied.
    return my;
  };

  const chosen = new Map<string, Block>();
  for (const id of new Set([...theirOrder, ...myOrder])) {
    const block = choose(id);
    if (block) chosen.set(id, block);
  }
  const shared = baseOrder.filter((id) => mineById.has(id) && theirsById.has(id));
  const sharedIds = new Set(shared);
  const mineShared = myOrder.filter((id) => sharedIds.has(id));
  const theirsShared = theirOrder.filter((id) => sharedIds.has(id));
  const order = mergeOrder(
    shared,
    mineShared,
    theirsShared,
    myMoves,
    theirMoves,
    choices.get(ORDER_CONFLICT),
  );

  if (!order) {
    const id =
      mineShared.find((key) => myMoves.possible.has(key) && theirMoves.possible.has(key)) ??
      mineShared.find((key) => myMoves.possible.has(key));
    // What the person is shown is what choosing gives: each side settles only the blocks
    // that compete, so a move either person made elsewhere is in both.
    const settled = (side: "mine" | "theirs") =>
      mergeOrder(shared, mineShared, theirsShared, myMoves, theirMoves, side) ??
      (side === "mine" ? mineShared : theirsShared);
    const keys = (order: string[]) => order.map(keyOf);
    conflicts.push({
      key: ORDER_CONFLICT,
      base: id ? baseById.get(id) : undefined,
      mine: id ? mineById.get(id) : undefined,
      theirs: id ? theirsById.get(id) : undefined,
      order: { mine: keys(settled("mine")), theirs: keys(settled("theirs")) },
    });
  }

  // While a choice is pending, keep the local order for the editor's next merge.
  const visibleOrder = conflicts.length || !order ? mineShared : order;
  const theirInserts = new Map<string | undefined, Block[]>();
  let anchor: string | undefined;
  for (const id of theirOrder) {
    if (sharedIds.has(id)) {
      anchor = id;
    } else {
      const block = chosen.get(id);
      if (!block) continue;
      const group = theirInserts.get(anchor) ?? [];
      group.push(block);
      theirInserts.set(anchor, group);
    }
  }
  const result = [...(theirInserts.get(undefined) ?? [])];
  for (const id of visibleOrder) {
    const block = chosen.get(id);
    if (block) result.push(block);
    result.push(...(theirInserts.get(id) ?? []));
  }
  // Our inserts go after their nearest retained predecessor, including an insert
  // already present in the preview. For the same anchor, our inserts come first.
  let at = 0;
  for (const id of myOrder) {
    const placed = result.findIndex((block) => blockIdentity(block) === id);
    if (placed >= 0) {
      at = placed + 1;
    } else {
      const block = chosen.get(id);
      if (block) {
        result.splice(at, 0, block);
        at++;
      }
    }
  }
  return { blocks: result, conflicts, taken };
}

// --- Showing an order conflict ---------------------------------------------------------

/** A block in a list of the document's order: its first line, or what kind it is and
 * what it's called. Sections show their heading and date apart. */
export function firstLine(block: ServerBlock): string {
  if (block.kind !== "prose") return blockLabel(block);
  const line = textOf(block.prose)
    .split("\n")
    .find((text) => text.trim());
  return line ? clip(line, 64) : "Empty text";
}

/** The blocks two orders of the same blocks put in a different place: those outside every
 * longest run of blocks both keep in the same order. Either block of a swap counts. */
export function placedDifferently(a: readonly string[], b: readonly string[]): Set<string> {
  const moves = movedBlocks(a, b);
  return new Set([...moves.moved, ...moves.possible]);
}

export type OrderRow = { id: string; moved: boolean } | { same: number };

/** An order for the person to compare: each block placed differently with the block either
 * side of it, and each longer stretch in the same place as a count. */
export function orderRows(order: readonly string[], moved: ReadonlySet<string>): OrderRow[] {
  const near = (index: number) =>
    [index - 1, index, index + 1].some((i) => {
      const id = order[i];
      return id !== undefined && moved.has(id);
    });
  const rows: OrderRow[] = [];
  let hidden: string[] = [];
  const flush = () => {
    if (hidden.length > 1) rows.push({ same: hidden.length });
    else rows.push(...hidden.map((id) => ({ id, moved: false })));
    hidden = [];
  };
  for (const [index, id] of order.entries()) {
    if (near(index)) {
      flush();
      rows.push({ id, moved: moved.has(id) });
    } else {
      hidden.push(id);
    }
  }
  flush();
  return rows;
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

// --- Just made -------------------------------------------------------------------------------

/** Entries made in this tab whose editor hasn't opened since, by ID: whoever made one did
 * it to write in it, so its editor opens focused and in view, once. */
const justMade = new Set<string>();

/** Says an entry was just made here, as its page is opened for it. */
export function markJustMade(id: string): void {
  justMade.add(id);
}

/** Whether the entry was just made here and its editor hasn't opened on it yet. */
export function isJustMade(id: string): boolean {
  return justMade.has(id);
}

/** Its editor has opened on it: later visits open as any other page does. */
export function openedJustMade(id: string): void {
  justMade.delete(id);
}

/** For tests. */
export function resetJustMade(): void {
  justMade.clear();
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

export interface EntryFilter {
  q: string;
  archived: boolean;
  /** Only notes or only experiments; both without. */
  kind?: "note" | "experiment" | undefined;
}

/** An entry's latest revisions, newest first: the ones to start from or compare. */
export type StepOutcome = Schemas["ProtocolStepOut"];
export type ProtocolRun = Schemas["ProtocolRunOut"];

export function templateEditionQuery(project: string, edition: Schemas["NotebookOriginPin"]) {
  return queryOptions({
    queryKey: [
      ...ENTITIES,
      "template-edition",
      project,
      edition.entity_id,
      edition.entity_revision,
    ],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-templates/{ref}/revisions/{number}", {
          params: {
            path: { ref: edition.entity_id, number: edition.entity_revision },
            query: { project },
          },
          signal,
        }),
      ),
  });
}

/** The protocol version an entry started from and each step's outcome (ADR 0335): kept
 * under ENTITIES, as recording an outcome makes a revision of the entry. */
/** The protocol an entry was run from and its steps' outcomes: now, or at `revision`. */
export function protocolRunQuery(id: string, revision?: number) {
  return queryOptions({
    queryKey: [...ENTITIES, "protocol-run", id, ...(revision === undefined ? [] : [revision])],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/protocol-run", {
          params: { path: { ref: id }, query: revision === undefined ? {} : { revision } },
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
              ...(filter.q.trim() ? { q: filter.q.trim() } : {}),
              ...(filter.archived ? { archived: true } : {}),
              ...(filter.kind ? { entry_kind: filter.kind } : {}),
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
      items: exactFirst(
        page.items.filter(keep),
        typed,
        (row) => row.hrid,
        (row) => row.title,
      ).map((row) => ({ id: row.id, row })),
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

// --- Mentioning with @ ------------------------------------------------------------------

/** How far back from the caret "@" is looked for: a name or an ID, not a sentence. */
const MENTION_REACH = 40;

/**
 * What's typed after an "@" the caret is in, to mention a record, run or file: the "@"
 * starts a word (it follows the start, a space or an opening bracket or quote, so an email
 * address doesn't start one), and what follows it is on its line and short. Null if the
 * caret isn't in one. A mention already made never starts another.
 */
export function mentionQuery(
  spans: readonly Span[],
  caret: number,
): { start: number; query: string } | null {
  let text = "";
  const made = new Set<number>();
  for (const span of spans) {
    if (span.mention) made.add(text.length);
    text += span.text;
  }
  for (let at = caret - 1; at >= 0 && caret - at <= MENTION_REACH + 1; at--) {
    const char = text[at];
    if (made.has(at) || char === "\n") return null;
    if (char !== "@") continue;
    const before = at > 0 ? (text[at - 1] ?? "") : "";
    if (before && !/[\s([{"'“‘]/u.test(before)) return null;
    const query = text.slice(at + 1, caret);
    if (/^\s/u.test(query) || /\s{2}/u.test(query)) return null;
    return { start: at, query };
  }
  return null;
}
