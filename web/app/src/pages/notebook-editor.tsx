/**
 * Writing a notebook entry (ADR 0335): its dated sections, text, checklists, images and
 * files, saved as they're typed and checkpointed as revisions.
 *
 * Keyboard first: typing "/" in an empty line, or Mod+/, offers the blocks to add; marks,
 * moving blocks, checklists and checkpoints have keys, listed under "Keyboard shortcuts".
 * Each section's date stands in the margin, as a bound notebook's page is dated, and stays
 * in view while its section is read.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  createContext,
  memo,
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import {
  Button as AriaButton,
  Dialog,
  Heading,
  Menu,
  MenuItem,
  MenuTrigger,
  Modal,
  ModalOverlay,
  Popover,
  Separator,
} from "react-aria-components";

import type { Pending } from "../change-reasons";
import { fileQuery } from "../files";
import {
  blockLabel,
  blockProblem,
  emptyBlock,
  firstLine,
  grouped,
  heldNames,
  isJustMade,
  MARKS,
  MAX_BLOCKS,
  mentionQuery,
  mentionSpan,
  mentionsOf,
  newKey,
  notSavedYet,
  openedJustMade,
  orderRows,
  placedDifferently,
  sectionDate,
  serialize,
  textOf,
  today,
  type Block,
  type Conflict,
  type WrittenKind,
  type Mark,
  type ServerBlock,
  type Span,
} from "../notebook";
import type { DraftController, DraftSnapshot } from "../notebook-draft";
import {
  hasReferences,
  mentionText,
  referencesOf,
  referencesQuery,
  ReferencesContext,
  targetLink,
  useReferences,
  type Choice,
  type Target,
} from "../notebook-references";
import type { ResultTable } from "../notebook-tables";
import type { EntityType } from "../entities";
import { Button, buttonClass, useLeaveGuard, useMessages, useNow } from "../ui";
import { discardDraftUpload, upload, uploadError, type Progress } from "../uploads";
import { UploadStatus } from "../file-upload";
import {
  BlockView,
  NotebookFigure,
  NotebookFileBlockContent,
  type NotebookFileContext,
  ProtocolStep,
  type Outcome,
} from "./notebook-document";
import { BlockDiscussion } from "./block-discussion";
import { EntryContext } from "./notebook-context";
import { CorrectionPanel } from "./notebook-correction";
import { NewTableDialog, ResultTableInput } from "./notebook-table";
import {
  MentionCardBody,
  MentionChip,
  MentionList,
  RecordBlockView,
  RecordPickerDialog,
  useMentionSearch,
} from "./notebook-mention";
import { ProseInput, type ProseHandle, type ProseKeys } from "./notebook-prose";
import { useSteady } from "../steady";
import {
  useWorkingCalculation,
  WorkingContext,
  WorkingTableInput,
  WorkingValuesInput,
} from "./notebook-working";
import { FileVersionsDialog } from "./notebook-file-block";
import { FilePicker } from "../file-picker";
import type { FileRow } from "../files";

/** The entry's project: what's in it comes first when mentioning. */
const ProjectContext = createContext("");
const NO_TYPES: readonly EntityType[] = [];

export const IMAGE_TYPES = ["image/png", "image/jpeg", "image/tiff", "image/webp", "image/gif"];

/** What the "/" menu and the Insert menu add: a block written here, a result table, which
 * asks for its type and columns first, or a record block, which asks which record. */
type Addable = WrittenKind | "table" | "entity";

/** The blocks people add, as the "/" menu and the Insert menu offer them. */
const KINDS: readonly { kind: Addable; label: string; hint: string; words: string }[] = [
  {
    kind: "section",
    label: "Dated section",
    hint: "A heading with today’s date",
    words: "section date day heading",
  },
  { kind: "prose", label: "Text", hint: "A paragraph", words: "text paragraph prose write" },
  {
    kind: "checklist",
    label: "Checklist",
    hint: "Steps to tick off",
    words: "checklist steps todo list tick",
  },
  {
    kind: "image",
    label: "Image",
    hint: "PNG, JPEG, TIFF, WebP or GIF, with a caption",
    words: "image picture photo figure gel blot",
  },
  {
    kind: "file",
    label: "File",
    hint: "Any file, with a caption",
    words: "file attachment upload data",
  },
  {
    kind: "working_table",
    label: "Working table",
    hint: "Calculations with units, such as a dilution series",
    words: "working table calculation dilution master mix formula spreadsheet planned actual",
  },
  {
    kind: "working_values",
    label: "Named values",
    hint: "Values the entry’s formulas name, such as reactions",
    words: "named values working constants variables formula",
  },
  {
    kind: "table",
    label: "Result table",
    hint: "Rows that become records of a type",
    words: "table results readings measurements rows capture",
  },
  {
    kind: "entity",
    label: "Record, run or file",
    hint: "Its key values and files, pinned at the signing checkpoint",
    words: "record run file sample reference embed evidence mention",
  },
];

function matching(query: string) {
  const q = query.trim().toLowerCase();
  return q ? KINDS.filter((k) => k.label.toLowerCase().includes(q) || k.words.includes(q)) : KINDS;
}

/** The shortcuts, as the dialog lists them. "Mod" is ⌘ on a Mac, Ctrl elsewhere. */
const SHORTCUTS: readonly { keys: string; does: string }[] = [
  { keys: "/", does: "In an empty line: add a section, text, checklist, image, file or table" },
  { keys: "@", does: "Mention a record, run or file by its name or ID" },
  { keys: "Alt+Enter", does: "Next to a mention: open it, show it as a block or remove it" },
  { keys: "Mod+/", does: "Add a block after this one" },
  { keys: "Enter", does: "New paragraph, or new step in a checklist" },
  { keys: "Shift+Enter", does: "Line break within the text" },
  ...MARKS.map((m) => ({ keys: m.keys, does: m.label })),
  { keys: "Mod+Enter", does: "In a checklist: tick or untick the step" },
  { keys: "Alt+Shift+↑ / ↓", does: "Move the block up or down" },
  { keys: "Mod+Shift+M", does: "Mark the text or checklist as method, or unmark it" },
  { keys: "Backspace", does: "In an empty block: remove it" },
  { keys: "Mod+S", does: "Checkpoint now" },
];

const MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

export function keysText(keys: string): string {
  return keys.replace(/Mod/g, MAC ? "⌘" : "Ctrl");
}

function isMod(event: { metaKey: boolean; ctrlKey: boolean }): boolean {
  return MAC ? event.metaKey : event.ctrlKey;
}

const MARK_KEYS: Record<string, Mark> = {
  b: "bold",
  i: "italic",
  u: "underline",
  e: "code",
  ",": "subscript",
  ".": "superscript",
};

interface Upload {
  name: string;
  progress: Progress;
  abort: AbortController;
  error?: string;
  /** What was chosen, shown at once while it uploads. */
  local?: string;
}

interface Slash {
  key: string;
  index: number;
}

/** Made once: `toLocaleTimeString` makes a formatter each call, and the status says three
 * times each time the entry draws, a click into a block among them. */
let savedAtTimes: Intl.DateTimeFormat | undefined;

function savedAtText(at: number): string {
  savedAtTimes ??= new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
  return `Saved at ${savedAtTimes.format(at)}.`;
}

/** Times as wide as any the status says it saved at (its digits are as wide as each other):
 * a two-digit hour, morning and afternoon. */
const SAVED_AT_ROOM = [
  new Date(2000, 0, 1, 10, 0).getTime(),
  new Date(2000, 0, 1, 22, 0).getTime(),
];

/** The status line: whether what's typed is in Iki, and the revision it'd checkpoint. */
export function saveStatus(
  draft: DraftSnapshot,
  now: number,
): { text: string; tone: "" | "warning" | "error" } {
  if (draft.conflict) return { text: "Not saved: choose which changes to keep", tone: "error" };
  if (draft.error?.kind === "refused") return { text: "Not saved", tone: "error" };
  if (draft.error?.kind === "reason") {
    if (!draft.dirty)
      return { text: "Not checkpointed: give a reason for your changes", tone: "warning" };
    return draft.error.causes.length
      ? { text: "Not saved: give a reason for your changes", tone: "warning" }
      : { text: "Not saved: check your reason", tone: "error" };
  }
  if (draft.error?.kind === "offline") {
    const seconds = Math.max(0, Math.ceil((draft.error.retryAt - now) / 1000));
    return {
      text: seconds
        ? `Couldn’t save. Trying again in ${String(seconds)} s`
        : "Couldn’t save. Trying again…",
      tone: "warning",
    };
  }
  if (draft.awaitingReason) {
    return { text: "Not saved: give a reason for your changes", tone: "warning" };
  }
  if (draft.saving || draft.dirty) return { text: "Saving…", tone: "" };
  const held = draft.held.length;
  const heldText = held
    ? ` ${String(held)} ${held === 1 ? "block isn’t" : "blocks aren’t"} ready to save yet.`
    : "";
  if (draft.savedAt) {
    return { text: `${savedAtText(draft.savedAt)}${heldText}`, tone: held ? "warning" : "" };
  }
  return {
    text: draft.pending ? `Saved.${heldText}` : `All saved.${heldText}`,
    tone: held ? "warning" : "",
  };
}

/**
 * What a checkpoint would make of what's written: autosaves are in the entry's history,
 * not a revision, till one is made. It keeps room for both things it says, so changing from
 * one to the other, as a save answers or a checkpoint is made, moves nothing below it. While
 * a save waits on something the person must do, the status says what, and this says nothing.
 * While a block can't be saved yet, it names it instead: a revision has only what's saved, so
 * signing and naming a reviewer wait on this page till it's put right.
 */
export function CheckpointNote({ draft }: { draft: DraftSnapshot }) {
  const stuck = Boolean(draft.error ?? draft.conflict) || draft.awaitingReason;
  const held = stuck ? [] : heldNames(draft.blocks, draft.held);
  const ahead = !stuck && !held.length && (draft.pending || draft.dirty || draft.saving);
  const current = !stuck && !held.length && !ahead;
  return (
    <p className="nb-pending nb-turns muted">
      {held.length ? (
        <span>
          {notSavedYet(held)} Only what’s saved goes in a revision, so signing and naming a reviewer
          wait till {held.length === 1 ? "it’s" : "they’re"} put right.
        </span>
      ) : null}
      <span className={ahead ? undefined : "nb-turn-off"} aria-hidden={ahead ? undefined : true}>
        Autosaved and in the entry’s history. Checkpoint to make it revision{" "}
        {String(draft.revision + 1)}: signing needs a revision, and search finds only what’s in one.
      </span>
      <span
        className={current ? undefined : "nb-turn-off"}
        aria-hidden={current ? undefined : true}
      >
        Everything written here is in revision {String(draft.revision)}.
      </span>
    </p>
  );
}

export function NotebookEditor({
  draft,
  controller,
  projectId,
  fileContext,
  title,
  actions,
  outcomes,
  types = NO_TYPES,
  stepActions,
  pending,
}: {
  draft: DraftSnapshot;
  controller: DraftController;
  projectId: string;
  fileContext?: NotebookFileContext | undefined;
  title: string;
  /** More in the bar: history, starting a new entry from this one. */
  actions?: ReactNode;
  /** Its protocol steps' outcomes, by block ID, where they're known. */
  outcomes?: ReadonlyMap<string, Outcome>;
  /** The installed types: what a result table can make records of. */
  types?: readonly EntityType[];
  /** Where a protocol step's outcome is recorded, by the step's block ID. */
  stepActions?: (blockId: string) => ReactNode;
  /** The signatures given on the entry's revision, which a change to it lapses. */
  pending?: readonly Pending[];
}) {
  const id = useId();
  const { say } = useMessages();
  const client = useQueryClient();
  const blocks = draft.blocks;
  const entry = useMemo(
    () => ({ entryId: controller.entityId, types, controller }),
    [types, controller],
  );
  const handles = useRef(new Map<string, ProseHandle>());
  const focusers = useRef(new Map<string, FocusBlock>());
  const [focusKey, setFocusKey] = useState<{ key: string; at: "start" | "end" } | null>(null);
  const [current, setCurrent] = useState<string | null>(null);
  const [slash, setSlash] = useState<Slash | null>(null);
  const [inserting, setInserting] = useState(false);
  const [uploads, setUploads] = useState<ReadonlyMap<string, Upload>>(new Map());
  const [shortcuts, setShortcuts] = useState(false);
  /** Adding a result table: where it goes, once its type and columns are chosen. */
  const [tabling, setTabling] = useState<{ after: string | null; replacing?: string } | null>(null);
  /** Adding a record block: where it goes, once its record is chosen. */
  const [recording, setRecording] = useState<{ after: string | null; replacing?: string } | null>(
    null,
  );
  /** Adding file blocks: where they go, once files are chosen or uploaded. */
  const [filing, setFiling] = useState<{ after: string | null; replacing?: string } | null>(null);
  /** Replacing a file block's file, by the block's key. */
  const [replacingFile, setReplacingFile] = useState<string | null>(null);
  /** A file block whose earlier files are shown, by its key. */
  const [versionsOf, setVersionsOf] = useState<string | null>(null);
  const [dropping, setDropping] = useState(false);
  const working = useWorkingCalculation(controller, blocks, projectId, draft.checkpointProblem);
  // What the document mentions and shows, as Iki resolved them for its saved draft, and what
  // was picked since, shown by name until a save resolves it.
  const [picked, setPicked] = useState<ReadonlyMap<string, Choice>>(new Map());
  const resolving = hasReferences(blocks);
  const found = useQuery({
    ...referencesQuery(controller.entityId, { draft: draft.edit }),
    enabled: draft.loaded && resolving,
  });
  const references = useMemo(
    () => ({
      ...referencesOf(found.data ?? [], picked, found.isFetching),
      onPick: (choice: Choice) => {
        setPicked((was) => new Map(was).set(choice.id, choice));
      },
    }),
    [found.data, found.isFetching, picked],
  );
  const chooser = useRef<HTMLInputElement>(null);
  const chosenKind = useRef<{ kind: "image" | "file"; after: string | null }>({
    kind: "image",
    after: null,
  });
  const now = useNow();
  const status = saveStatus(draft, now);
  // Said above the document as a save answers: drawn between presses, never under one, so
  // nothing a press began on moves before it's let go (steady.ts).
  const notice = useSteady(draft.notice);
  const refused = useSteady(draft.error?.kind === "refused" ? draft.error : null);
  const asking = useSteady(draft);
  /** The blocks whose changes need a reason, as Iki said when it refused to save them. */
  const unexplained = useMemo(
    () =>
      new Set(
        asking.error?.kind === "reason"
          ? asking.error.causes.flatMap((cause) => cause.block_ids)
          : [],
      ),
    [asking.error],
  );
  const [reasonAsked, setReasonAsked] = useState(0);
  const unsaved = draft.dirty || draft.saving || draft.conflict !== null || draft.error !== null;
  const guard = useLeaveGuard(unsaved);
  const full = blocks.length >= MAX_BLOCKS;

  // Leaving with typing not yet saved: save it, then go, without asking if that worked.
  useEffect(() => {
    if (!guard.asking) return;
    void controller.flush().then((saved) => {
      if (saved) guard.leave();
    });
  }, [guard.asking]); // eslint-disable-line react-hooks/exhaustive-deps -- once per ask

  useEffect(() => {
    if (!focusKey) return;
    const focus = focusers.current.get(focusKey.key);
    if (focus) {
      focus(focusKey.at);
      setFocusKey(null);
    }
  }, [focusKey, blocks]);

  // An entry the person just made opens where they write: its first place to type takes
  // focus, with the editor's bar at the top of the window, once the page has put focus on
  // its title. Later visits open as any page does, on the title.
  const card = useRef<HTMLElement>(null);
  const [arriving, setArriving] = useState(() => isJustMade(controller.entityId));
  useEffect(() => {
    if (!arriving || !draft.loaded) return;
    const first = blocks.find((b) => focusers.current.has(b.key));
    if (!first) return;
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        openedJustMade(controller.entityId);
        setArriving(false);
        focusers.current.get(first.key)?.("start");
        card.current?.scrollIntoView({ block: "start" });
      });
    });
    return () => {
      cancelAnimationFrame(frame);
    };
  }, [arriving, draft.loaded, blocks, controller.entityId]);

  const change = (next: Block[]) => {
    controller.change(next);
  };
  const update = (key: string, make: (b: Block) => Block) => {
    change(blocks.map((b) => (b.key === key ? make(b) : b)));
  };
  const insertAfter = (after: string | null, block: Block, focus = true) => {
    if (full) {
      say(
        `An entry can have at most ${String(MAX_BLOCKS)} blocks. Start a new entry, linked as part of this one, for more.`,
      );
      return;
    }
    const at = after === null ? blocks.length : blocks.findIndex((b) => b.key === after) + 1;
    const next = [...blocks];
    next.splice(at, 0, block);
    change(next);
    if (focus) setFocusKey({ key: block.key, at: "start" });
  };
  const remove = (key: string, focusPrevious = true) => {
    const at = blocks.findIndex((b) => b.key === key);
    // A protocol's steps stay; a table is removed from its own controls, before it's
    // submitted.
    if (blocks[at]?.kind === "step") return;
    const previous = blocks[at - 1];
    const removing = blocks[at];
    uploads.get(key)?.abort.abort();
    // An attachment no save has held yet: autosave won't see it go, so it's discarded
    // here, and ages out of Files (ADR 0342). One a save held, autosave discards itself.
    const attached =
      removing?.kind === "image"
        ? removing.image
        : removing?.kind === "file"
          ? removing.file
          : null;
    if (attached && !removing?.block_id) void discardDraftUpload(attached);
    change(blocks.filter((b) => b.key !== key));
    if (focusPrevious && previous) setFocusKey({ key: previous.key, at: "end" });
  };
  const move = (key: string, by: -1 | 1) => {
    const at = blocks.findIndex((b) => b.key === key);
    const to = at + by;
    if (at < 0 || to < 0 || to >= blocks.length) return;
    const next = [...blocks];
    const [moved] = next.splice(at, 1);
    if (!moved || moved.kind === "step" || moved.kind === "table") return;
    next.splice(to, 0, moved);
    change(next);
    setFocusKey({ key, at: "end" });
    const label = blockLabel(serialize(moved));
    say(`Moved ${label} ${by < 0 ? "up" : "down"}.`);
  };
  const toggleMethod = (key: string) => {
    const block = blocks.find((b) => b.key === key);
    if (!block || (block.kind !== "prose" && block.kind !== "checklist")) return;
    update(key, (b) =>
      b.kind === "prose" || b.kind === "checklist" ? { ...b, method: !b.method } : b,
    );
    say(
      block.method
        ? "No longer marked as method."
        : "Marked as method: it’s copied when a new entry starts from this one.",
    );
  };

  /** Adds a block of a kind after `after` (the end, for null); images and files ask for
   * the file first. */
  const add = (kind: Addable, after: string | null, replacing?: string) => {
    if (kind === "table") {
      setTabling(replacing ? { after, replacing } : { after });
      return;
    }
    if (kind === "entity") {
      setRecording(replacing ? { after, replacing } : { after });
      return;
    }
    if (kind === "file") {
      setFiling(replacing ? { after, replacing } : { after });
      return;
    }
    if (kind === "image") {
      chosenKind.current = {
        kind,
        after: replacing
          ? (blocks[blocks.findIndex((b) => b.key === replacing) - 1]?.key ?? null)
          : after,
      };
      if (replacing) remove(replacing, false);
      if (chooser.current) {
        chooser.current.accept = IMAGE_TYPES.join(",");
        chooser.current.value = "";
        chooser.current.click();
      }
      return;
    }
    const block = emptyBlock(kind, today());
    if (replacing) {
      change(blocks.map((b) => (b.key === replacing ? { ...block, key: b.key } : b)));
      setFocusKey({ key: replacing, at: "start" });
      return;
    }
    insertAfter(after, block);
  };

  /** Shows a mention as a record block after its text; a text that's only the mention
   * becomes the block. */
  const mentionToBlock = (key: string, recordId: string) => {
    const block: Block = { key: newKey(), kind: "entity", entity_id: recordId };
    const text = blocks.find((b) => b.key === key);
    const only =
      text?.kind === "prose" &&
      mentionsOf(text.prose).length === 1 &&
      !textOf(text.prose.filter((s) => !s.mention)).trim();
    if (only) {
      change(blocks.map((b) => (b.key === key ? { ...block, key: b.key } : b)));
    } else {
      insertAfter(key, block, false);
    }
    const name = picked.get(recordId)?.title ?? references.targets.get(recordId)?.title;
    say(`Shown as a block${name ? `: ${name}` : ""}. It’s pinned at the signing checkpoint.`);
  };

  /** Uploads files as image or file blocks after `after`, each with progress. */
  const addFiles = (
    files: readonly File[],
    after: string | null,
    kind?: "image" | "file",
    acquiredAt = "",
  ) => {
    let anchor = after;
    const next = [...blocks];
    const added: { block: Block; file: File }[] = [];
    for (const file of files) {
      if (next.length >= MAX_BLOCKS) break;
      const asImage = (kind ?? (IMAGE_TYPES.includes(file.type) ? "image" : "file")) === "image";
      const block: Block = asImage
        ? { key: newKey(), kind: "image", image: null, caption: captionOf(file.name) }
        : { key: newKey(), kind: "file", file: null, caption: captionOf(file.name) };
      const at = anchor === null ? next.length : next.findIndex((b) => b.key === anchor) + 1;
      next.splice(at, 0, block);
      anchor = block.key;
      added.push({ block, file });
    }
    change(next);
    for (const { block, file } of added) void send(block, file, acquiredAt);
  };

  /** Files already in the project, as file blocks after `after`. */
  const addChosen = (files: readonly FileRow[], after: string | null) => {
    let anchor = after;
    const next = [...blocks];
    for (const file of files) {
      if (next.length >= MAX_BLOCKS) break;
      const block: Block = {
        key: newKey(),
        kind: "file",
        file: file.id,
        caption: captionOf(file.name),
      };
      const at = anchor === null ? next.length : next.findIndex((b) => b.key === anchor) + 1;
      next.splice(at, 0, block);
      anchor = block.key;
    }
    change(next);
    say(
      files.length === 1
        ? `Added ${files[0]?.name ?? "the file"}. Its caption is its name until you change it.`
        : `Added ${String(files.length)} files.`,
    );
  };

  /** Puts another file in a file block: its caption stays, and its earlier file is kept
   * as one of the block's files. */
  const replaceWith = (key: string, file: { id: string; name: string }) => {
    const block = blocks.find((b) => b.key === key);
    if (block?.kind !== "file") return;
    // One no save ever held isn't one of its files: it's discarded, as a removed one is.
    if (block.file && !block.block_id) void discardDraftUpload(block.file);
    update(key, (b) => (b.kind === "file" ? { ...b, file: file.id } : b));
    say(`Replaced the file with ${file.name}. The earlier file is kept with the block.`);
  };

  const send = async (block: Block, file: File, acquiredAt = "", replacing = false) => {
    const abort = new AbortController();
    const local =
      block.kind === "image" && file.type !== "image/tiff" ? URL.createObjectURL(file) : undefined;
    const set = (patch: Partial<Upload>) => {
      setUploads((was) => {
        const now = new Map(was);
        const prior = now.get(block.key);
        now.set(block.key, {
          name: file.name,
          progress: { phase: "hashing", done: 0, total: file.size },
          abort,
          ...(local ? { local } : {}),
          ...prior,
          ...patch,
        });
        return now;
      });
    };
    set({});
    try {
      const uploaded = await upload(
        file,
        projectId,
        (progress) => {
          set({ progress });
        },
        abort.signal,
        block.kind === "image" ? IMAGE_TYPES : [],
        acquiredAt,
        { draft: true },
      );
      void client.query(fileQuery(uploaded.id)).catch(() => undefined);
      const latest = controller.getSnapshot().blocks;
      const was = latest.find((b) => b.key === block.key);
      if (replacing && was?.kind === "file" && was.file && !was.block_id) {
        void discardDraftUpload(was.file);
      }
      controller.change(
        latest.map((b) =>
          b.key !== block.key
            ? b
            : b.kind === "image"
              ? { ...b, image: uploaded.id }
              : b.kind === "file"
                ? { ...b, file: uploaded.id }
                : b,
        ),
      );
      setUploads((was) => {
        const now = new Map(was);
        now.delete(block.key);
        return now;
      });
      say(
        replacing
          ? `Replaced the file with ${file.name}. The earlier file is kept with the block.`
          : `Uploaded ${file.name}.`,
      );
    } catch (error) {
      if (abort.signal.aborted) return;
      set({ error: uploadError(error) });
    } finally {
      if (local) {
        setTimeout(() => {
          URL.revokeObjectURL(local);
        }, 60_000);
      }
    }
  };

  /** Keys every block takes. True if handled. */
  const blockKeys = (event: KeyboardEvent, key: string): boolean => {
    if (event.altKey && event.shiftKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
      move(key, event.key === "ArrowUp" ? -1 : 1);
      return true;
    }
    if (isMod(event) && event.key === "/") {
      setCurrent(key);
      setInserting(true);
      return true;
    }
    if (isMod(event) && event.shiftKey && event.key.toLowerCase() === "m") {
      toggleMethod(key);
      return true;
    }
    return false;
  };

  const proseKeys = (block: Extract<Block, { kind: "prose" }>, keys: ProseKeys): boolean => {
    const { event, start, end, length, spans } = keys;
    const text = textOf(spans);
    const menu = slash?.key === block.key ? matching(text.slice(1)) : [];
    if (slash?.key === block.key && menu.length) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        const by = event.key === "ArrowDown" ? 1 : -1;
        setSlash({ key: block.key, index: (slash.index + by + menu.length) % menu.length });
        return true;
      }
      if (event.key === "Enter" || event.key === "Tab") {
        const chosen = menu[slash.index] ?? menu[0];
        setSlash(null);
        if (chosen) add(chosen.kind, block.key, block.key);
        return true;
      }
      if (event.key === "Escape") {
        setSlash(null);
        return true;
      }
    }
    if (blockKeys(event, block.key)) return true;
    const mark = isMod(event) && !event.altKey ? MARK_KEYS[event.key.toLowerCase()] : undefined;
    if (mark) {
      handles.current.get(block.key)?.toggle(mark);
      return true;
    }
    if (event.key === "Enter" && !event.shiftKey && !isMod(event)) {
      // Split here: what follows the caret goes to a new text block after this one.
      const before = sliceText(spans, 0, start);
      const after = sliceText(spans, end, length);
      const at = blocks.findIndex((b) => b.key === block.key);
      // At the end, with the empty line the document keeps after it: go there.
      const following = blocks[at + 1];
      if (
        !after.length &&
        following?.kind === "prose" &&
        !following.prose.length &&
        at + 1 === blocks.length - 1
      ) {
        setFocusKey({ key: following.key, at: "start" });
        return true;
      }
      const next: Block = { key: newKey(), kind: "prose", prose: after, method: block.method };
      const updated = [...blocks];
      updated.splice(at, 1, { ...block, prose: before }, next);
      if (updated.length > MAX_BLOCKS) return true;
      change(updated);
      setFocusKey({ key: next.key, at: "start" });
      return true;
    }
    if (event.key === "Backspace" && start === 0 && end === 0) {
      const at = blocks.findIndex((b) => b.key === block.key);
      const previous = blocks[at - 1];
      if (!length) {
        if (previous || blocks.length > 1) remove(block.key);
        return Boolean(previous);
      }
      if (previous?.kind === "prose") {
        // Joined onto the text before it.
        const joinedAt = textOf(previous.prose).length;
        const merged = [...previous.prose, ...spans];
        change(
          blocks
            .filter((b) => b.key !== block.key)
            .map((b) => (b.key === previous.key ? { ...previous, prose: merged } : b)),
        );
        setTimeout(() => handles.current.get(previous.key)?.focus(joinedAt), 0);
        return true;
      }
      return false;
    }
    if (
      (event.key === "ArrowUp" && start === 0) ||
      (event.key === "ArrowLeft" && start === 0 && end === 0)
    ) {
      return focusNeighbour(block.key, -1);
    }
    if (
      (event.key === "ArrowDown" && end === length) ||
      (event.key === "ArrowRight" && start === length)
    ) {
      return focusNeighbour(block.key, 1);
    }
    return false;
  };

  const focusNeighbour = (key: string, by: -1 | 1): boolean => {
    const at = blocks.findIndex((b) => b.key === key);
    // Past a protocol's steps, which aren't written in.
    for (let i = at + by; i >= 0 && i < blocks.length; i += by) {
      const focus = focusers.current.get(blocks[i]?.key ?? "");
      if (focus) {
        focus(by < 0 ? "end" : "start");
        return true;
      }
    }
    return false;
  };

  const checkpoint = async () => {
    const was = draft.revision;
    const ok = await controller.checkpoint("checkpoint");
    const { revision, error } = controller.getSnapshot();
    if (!ok && error?.kind === "reason") say("Not checkpointed: give a reason for your changes.");
    if (ok)
      say(
        revision > was
          ? `Saved revision ${String(revision)}.`
          : `Nothing new since revision ${String(revision)}.`,
      );
  };

  // ⌘S / Ctrl+S anywhere on the entry's page checkpoints it, rather than saving the page
  // as a file, as in a document editor.
  // The block being written in: where the toolbar's marks and the Insert menu act.
  const docRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const doc = docRef.current;
    if (!doc) return;
    const focused = (event: FocusEvent) => {
      const block = (event.target as Element | null)?.closest<HTMLElement>("[data-block]");
      if (block?.dataset["block"]) setCurrent(block.dataset["block"]);
    };
    doc.addEventListener("focusin", focused);
    return () => {
      doc.removeEventListener("focusin", focused);
    };
  }, []);
  const checkpointRef = useRef(checkpoint);
  useEffect(() => {
    checkpointRef.current = checkpoint;
  });
  useEffect(() => {
    const keys = (event: globalThis.KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "s") {
        event.preventDefault();
        void checkpointRef.current();
      }
    };
    window.addEventListener("keydown", keys);
    return () => {
      window.removeEventListener("keydown", keys);
    };
  }, []);

  // The document always ends where the person can type. That isn't writing: nothing's
  // unsaved until they type there.
  const last = blocks[blocks.length - 1];
  const trailing = last?.kind !== "prose" || textOf(last.prose).length > 0;
  useEffect(() => {
    if (draft.loaded && trailing && !full && !draft.conflict) {
      controller.extend([...blocks, emptyBlock("prose")]);
    }
  }, [draft.loaded, trailing]); // eslint-disable-line react-hooks/exhaustive-deps -- when it's needed

  /** Goes to a block: where it's typed, or the block itself when nothing in it is. */
  const jumpTo = (key: string) => {
    const focus = focusers.current.get(key);
    if (focus) {
      focus("end");
      return;
    }
    const shown = [...(docRef.current?.querySelectorAll<HTMLElement>("[data-block]") ?? [])].find(
      (each) => each.dataset["block"] === key,
    );
    if (shown) {
      shown.tabIndex = -1;
      shown.focus();
    }
  };

  const groups = useMemo(() => grouped(blocks), [blocks]);
  const statusId = `${id}-status`;

  const blockActions: BlockActions = {
    registerProse: (key, handle) => {
      if (handle) handles.current.set(key, handle);
      else handles.current.delete(key);
    },
    registerFocus: (key, focus) => {
      if (focus) focusers.current.set(key, focus);
      else focusers.current.delete(key);
    },
    update,
    writeProse: (key, spans) => {
      setSlash(/^\/[\p{L} ]{0,20}$/u.test(textOf(spans)) ? { key, index: 0 } : null);
      update(key, (b) => (b.kind === "prose" ? { ...b, prose: spans } : b));
    },
    proseKeys,
    blockKeys,
    pickSlash: (key, kind) => {
      setSlash(null);
      add(kind, key, key);
    },
    insertAfter,
    remove,
    move,
    toggleMethod,
    addFiles,
    cancelUpload: (key) => {
      remove(key);
      say("Upload cancelled.");
    },
    mentionToBlock,
    replaceFile: setReplacingFile,
    showVersions: setVersionsOf,
    giveReason: () => {
      setReasonAsked((n) => n + 1);
    },
  };
  // Block event handlers need the latest document and editor state even when their
  // own block has stayed the same. Publish actions only after React commits them.
  const actionsRef = useRef(blockActions);
  useLayoutEffect(() => {
    actionsRef.current = blockActions;
  });

  return (
    <EntryContext.Provider value={entry}>
      <ProjectContext.Provider value={projectId}>
        <ReferencesContext.Provider value={references}>
          <WorkingContext.Provider value={working}>
            <section className="card notebook" aria-labelledby={`${id}-title`} ref={card}>
              <div className="nb-bar">
                <h2 className="section-title" id={`${id}-title`}>
                  <span className="visually-hidden">{title}:</span> Entry
                </h2>
                {/* Each as wide as the longest it says as saves come and go, so the bar's
                    buttons wrap the same way whatever it says now. */}
                <div className="nb-turns">
                  <p
                    className={`nb-status${status.tone ? ` nb-status-${status.tone}` : ""}`}
                    id={statusId}
                    role="status"
                  >
                    {status.text}
                  </p>
                  {SAVED_AT_ROOM.map((at) => (
                    <span key={at} className="nb-status nb-turn-off" aria-hidden="true">
                      {savedAtText(at)}
                    </span>
                  ))}
                </div>
                <div className="nb-turns">
                  <span className="nb-revision" title="The entry’s current revision">
                    {draft.pending
                      ? `Changes since revision ${String(draft.revision)}`
                      : `Revision ${String(draft.revision)}`}
                  </span>
                  <span className="nb-revision nb-turn-off" aria-hidden="true">
                    Changes since revision {String(draft.revision)}
                  </span>
                </div>
                <div className="nb-bar-actions">
                  <FormatButtons
                    onMark={(mark) => {
                      if (current) handles.current.get(current)?.toggle(mark);
                    }}
                    enabled={Boolean(
                      current && blocks.find((b) => b.key === current)?.kind === "prose",
                    )}
                  />
                  <MenuTrigger isOpen={inserting} onOpenChange={setInserting}>
                    <AriaButton className="button" isDisabled={full}>
                      Insert
                      <svg
                        className="icon"
                        viewBox="0 0 24 24"
                        aria-hidden="true"
                        focusable="false"
                      >
                        <path d="m6 9 6 6 6-6" />
                      </svg>
                    </AriaButton>
                    <Popover className="menu-popover" placement="bottom end">
                      <Menu
                        className="menu"
                        aria-label="Insert a block"
                        onAction={(key) => {
                          add(key as Addable, current);
                        }}
                      >
                        {KINDS.map((k) => (
                          <MenuItem
                            key={k.kind}
                            id={k.kind}
                            className="menu-item"
                            textValue={k.label}
                          >
                            <span className="nb-menu-label">{k.label}</span>
                            <span className="nb-menu-hint">{k.hint}</span>
                          </MenuItem>
                        ))}
                      </Menu>
                    </Popover>
                  </MenuTrigger>
                  <Button
                    busy={draft.checkpointing}
                    busyText="Checkpointing…"
                    disabled={!draft.pending && !draft.dirty}
                    label={
                      draft.pending || draft.dirty
                        ? "Checkpoint now"
                        : "Checkpoint now: nothing new to checkpoint"
                    }
                    onClick={() => void checkpoint()}
                  >
                    Checkpoint now
                  </Button>
                  <Button
                    variant="quiet"
                    label="Keyboard shortcuts"
                    onClick={() => {
                      setShortcuts(true);
                    }}
                  >
                    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                      <rect x="3" y="6" width="18" height="12" rx="2" />
                      <path d="M7 10h.01M11 10h.01M15 10h.01M7 14h10" />
                    </svg>
                  </Button>
                  {actions}
                </div>
              </div>
              <CorrectionPanel
                draft={asking}
                controller={controller}
                asked={reasonAsked}
                onJump={jumpTo}
                onDone={() => {
                  if (current) jumpTo(current);
                }}
                {...(pending ? { pending } : {})}
              />
              <CheckpointNote draft={draft} />
              {notice ? (
                <div className="alert alert-info nb-notice" role="status">
                  <p>{notice}</p>
                  <Button
                    variant="quiet"
                    onClick={() => {
                      controller.dismissNotice();
                    }}
                  >
                    Dismiss
                  </Button>
                </div>
              ) : null}
              {refused ? (
                <div className="alert alert-error" role="alert">
                  <p>
                    Your latest changes aren’t saved. {refused.message} They’re kept in this
                    browser: Iki tries again when you next change the entry, or choose Try again.
                  </p>
                  <Button
                    onClick={() => {
                      controller.retry();
                    }}
                  >
                    Try again
                  </Button>
                </div>
              ) : null}
              {draft.conflict ? (
                <ConflictPanel
                  conflicts={draft.conflict.conflicts}
                  by={draft.conflict.by}
                  blocks={draft.blocks}
                  onResolve={(choices) => {
                    controller.resolve(choices);
                  }}
                />
              ) : null}
              {/* Dropping files is a pointer's shortcut: Insert › File does it from the keyboard. */}
              {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions -- see above */}
              <div
                className={`nb-doc${dropping ? " nb-doc-dropping" : ""}`}
                aria-describedby={statusId}
                ref={docRef}
                onDragOver={(event) => {
                  if (!event.dataTransfer.types.includes("Files") || full) return;
                  event.preventDefault();
                  event.dataTransfer.dropEffect = "copy";
                  if (!dropping) setDropping(true);
                }}
                onDragLeave={(event) => {
                  if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                    setDropping(false);
                  }
                }}
                onDrop={(event) => {
                  setDropping(false);
                  // A text block takes files dropped in it itself, where they were dropped.
                  if (event.defaultPrevented) return;
                  const files = [...event.dataTransfer.files];
                  if (!files.length) return;
                  event.preventDefault();
                  const on = (event.target as Element | null)?.closest<HTMLElement>("[data-block]");
                  addFiles(files, on?.dataset["block"] ?? blocks[blocks.length - 1]?.key ?? null);
                }}
              >
                {groups.map((group) => (
                  <div className="nb-group" key={group.section?.key ?? "undated"}>
                    <div className="nb-margin">
                      {group.section ? (
                        <SectionDate block={group.section} actions={actionsRef} />
                      ) : null}
                    </div>
                    <div className="nb-blocks">
                      {group.blocks.map((block) => (
                        <EditableBlock
                          key={block.key}
                          block={block}
                          fileContext={fileContext}
                          outcome={block.block_id ? outcomes?.get(block.block_id) : undefined}
                          stepActions={
                            block.kind === "step" && block.block_id && stepActions
                              ? stepActions(block.block_id)
                              : undefined
                          }
                          upload={uploads.get(block.key)}
                          held={draft.held.includes(block.key)}
                          unexplained={Boolean(block.block_id && unexplained.has(block.block_id))}
                          first={blocks[0]?.key === block.key}
                          lastBlock={last?.key === block.key}
                          only={blocks.length === 1}
                          slash={slash?.key === block.key ? slash.index : null}
                          actions={actionsRef}
                        />
                      ))}
                    </div>
                  </div>
                ))}
              </div>
              <input
                ref={chooser}
                type="file"
                multiple
                hidden
                aria-hidden="true"
                tabIndex={-1}
                onChange={(event) => {
                  const files = [...(event.target.files ?? [])];
                  if (files.length)
                    addFiles(files, chosenKind.current.after, chosenKind.current.kind);
                }}
              />
              <ShortcutsDialog
                isOpen={shortcuts}
                onClose={() => {
                  setShortcuts(false);
                }}
              />
              {tabling ? (
                <NewTableDialog
                  on={{ entry: controller.entityId }}
                  types={types}
                  onClose={() => {
                    setTabling(null);
                  }}
                  onAdd={(table) => {
                    const block: Block = { key: newKey(), kind: "table", table };
                    if (tabling.replacing) {
                      const replacing = tabling.replacing;
                      change(
                        blocks.map((b) => (b.key === replacing ? { ...block, key: b.key } : b)),
                      );
                    } else {
                      insertAfter(tabling.after, block, false);
                    }
                    setTabling(null);
                    say(`Added a result table. Type its first row, then submit it.`);
                  }}
                />
              ) : null}
              <FilePicker
                isOpen={filing !== null}
                onClose={() => {
                  setFiling(null);
                }}
                projectId={projectId}
                label="this entry"
                takes={{ accepts: [] }}
                multiple
                room={MAX_BLOCKS - blocks.length}
                onChoose={(files) => {
                  if (!filing) return;
                  const after = filing.replacing
                    ? (blocks[blocks.findIndex((b) => b.key === filing.replacing) - 1]?.key ?? null)
                    : filing.after;
                  if (filing.replacing) remove(filing.replacing, false);
                  addChosen(files, after);
                  setFiling(null);
                }}
                onUpload={(files, acquiredAt) => {
                  if (!filing) return;
                  const after = filing.replacing
                    ? (blocks[blocks.findIndex((b) => b.key === filing.replacing) - 1]?.key ?? null)
                    : filing.after;
                  if (filing.replacing) remove(filing.replacing, false);
                  addFiles(files, after, "file", acquiredAt);
                  setFiling(null);
                }}
              />
              <FilePicker
                isOpen={replacingFile !== null}
                onClose={() => {
                  setReplacingFile(null);
                }}
                projectId={projectId}
                label="the file block"
                takes={{ accepts: [] }}
                chosen={(() => {
                  const b = blocks.find((each) => each.key === replacingFile);
                  return b?.kind === "file" && b.file ? [b.file] : [];
                })()}
                onChoose={([file]) => {
                  if (replacingFile && file) replaceWith(replacingFile, file);
                  setReplacingFile(null);
                }}
                onUpload={([file], acquiredAt) => {
                  const block = blocks.find((b) => b.key === replacingFile);
                  if (block && file) void send(block, file, acquiredAt, true);
                  setReplacingFile(null);
                }}
              />
              {versionsOf
                ? (() => {
                    const block = blocks.find((b) => b.key === versionsOf);
                    if (block?.kind !== "file" || !block.block_id || !block.file) return null;
                    return (
                      <FileVersionsDialog
                        entry={controller.entityId}
                        block={block.block_id}
                        current={block.file}
                        onClose={() => {
                          setVersionsOf(null);
                        }}
                        onRestore={(version) => {
                          replaceWith(block.key, {
                            id: version.file_id,
                            name: version.file?.name ?? "the earlier file",
                          });
                        }}
                      />
                    );
                  })()
                : null}
              {recording ? (
                <RecordPickerDialog
                  projectId={projectId}
                  onClose={() => {
                    setRecording(null);
                  }}
                  onAdd={(choice) => {
                    const block: Block = { key: newKey(), kind: "entity", entity_id: choice.id };
                    references.onPick(choice);
                    if (recording.replacing) {
                      const replacing = recording.replacing;
                      change(
                        blocks.map((b) => (b.key === replacing ? { ...block, key: b.key } : b)),
                      );
                    } else {
                      insertAfter(recording.after, block, false);
                    }
                    setRecording(null);
                    say(`Added ${choice.title}. It’s pinned at the signing checkpoint.`);
                  }}
                />
              ) : null}
            </section>
          </WorkingContext.Provider>
        </ReferencesContext.Provider>
      </ProjectContext.Provider>
    </EntryContext.Provider>
  );
}

function captionOf(name: string): string {
  return (
    name
      .replace(/\.[A-Za-z0-9]{1,6}$/, "")
      .replace(/[_-]+/g, " ")
      .trim() || name
  );
}

function sliceText(spans: readonly Span[], start: number, end: number): Span[] {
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

const SectionDate = memo(function SectionDate({
  block,
  actions,
}: {
  block: Extract<Block, { kind: "section" }>;
  actions: RefObject<BlockActions>;
}) {
  const id = useId();
  return (
    <div className="nb-stamp">
      <label htmlFor={id} className="visually-hidden">
        Date of section {block.heading || "without a heading"}
      </label>
      <input
        id={id}
        type="date"
        className="nb-stamp-input"
        value={block.date}
        required
        onChange={(event) => {
          const date = event.target.value;
          actions.current.update(block.key, (b) => (b.kind === "section" ? { ...b, date } : b));
        }}
      />
      <span className="nb-stamp-text" aria-hidden="true">
        {block.date ? sectionDate(block.date) : "No date"}
      </span>
    </div>
  );
});

function FormatButtons({ onMark, enabled }: { onMark: (mark: Mark) => void; enabled: boolean }) {
  const glyph: Record<Mark, ReactNode> = {
    bold: <b>B</b>,
    italic: <i>I</i>,
    underline: <u>U</u>,
    code: <code>{"{}"}</code>,
    subscript: (
      <>
        X<sub>2</sub>
      </>
    ),
    superscript: (
      <>
        X<sup>2</sup>
      </>
    ),
  };
  return (
    <div className="nb-format" role="toolbar" aria-label="Text formatting">
      {MARKS.map((m) => (
        <button
          key={m.mark}
          type="button"
          className="button button-quiet nb-format-button"
          title={`${m.label} (${keysText(m.keys)})`}
          aria-disabled={enabled ? undefined : "true"}
          // Keeps the selection in the text, where the mark goes.
          onMouseDown={(event) => {
            event.preventDefault();
          }}
          onClick={() => {
            if (enabled) onMark(m.mark);
          }}
        >
          {/* Named by its words, not its glyph: what's shown is only a picture of it. */}
          <span aria-hidden="true">{glyph[m.mark]}</span>
          <span className="visually-hidden">
            {m.label} ({keysText(m.keys)})
          </span>
        </button>
      ))}
    </div>
  );
}

type FocusBlock = (at?: "start" | "end") => void;
type ChangeBlock = (b: Block) => Block;

interface BlockActions {
  registerProse: (key: string, handle: ProseHandle | null) => void;
  registerFocus: (key: string, focus: FocusBlock | null) => void;
  update: (key: string, make: ChangeBlock) => void;
  writeProse: (key: string, spans: Span[]) => void;
  proseKeys: (block: Extract<Block, { kind: "prose" }>, keys: ProseKeys) => boolean;
  blockKeys: (event: KeyboardEvent, key: string) => boolean;
  pickSlash: (key: string, kind: Addable) => void;
  insertAfter: (key: string, block: Block) => void;
  remove: (key: string) => void;
  move: (key: string, by: -1 | 1) => void;
  toggleMethod: (key: string) => void;
  addFiles: (files: File[], key: string) => void;
  cancelUpload: (key: string) => void;
  mentionToBlock: (key: string, recordId: string) => void;
  replaceFile: (key: string) => void;
  showVersions: (key: string) => void;
  /** Goes to the Reason field, from a block whose change needs one. */
  giveReason: () => void;
}

interface BlockDetails {
  block: Block;
  fileContext?: NotebookFileContext | undefined;
  /** A protocol step's outcome, where it's known. */
  outcome?: Outcome | undefined;
  /** Where its outcome is recorded, for a protocol step. */
  stepActions?: ReactNode;
  upload: Upload | undefined;
  held: boolean;
  /** Iki refused to save a change to it without a reason. */
  unexplained: boolean;
  first: boolean;
  lastBlock: boolean;
  only: boolean;
  slash: number | null;
}

interface EditableProps extends BlockDetails {
  registerProse: (handle: ProseHandle | null) => void;
  registerFocus: (focus: FocusBlock | null) => void;
  onChange: (make: ChangeBlock) => void;
  onProseChange: (spans: Span[]) => void;
  onProseKeys: (keys: ProseKeys) => boolean;
  onBlockKeys: (event: KeyboardEvent) => boolean;
  onSlashPick: (kind: Addable) => void;
  onInsertAfter: (block: Block) => void;
  onRemove: () => void;
  onMove: (by: -1 | 1) => void;
  onToggleMethod: () => void;
  onFiles: (files: File[]) => void;
  onCancelUpload: () => void;
  /** Shows a mention in the text as a record block. */
  onMentionToBlock: (recordId: string) => void;
  /** A file block's: another file in its place, or the files it held before. */
  onReplaceFile: () => void;
  onFileVersions: () => void;
}

const EditableBlock = memo(function EditableBlock({
  actions,
  ...details
}: BlockDetails & { actions: RefObject<BlockActions> }) {
  const { block, held, upload } = details;
  const { key } = block;
  const props: EditableProps = {
    ...details,
    registerProse: (handle) => {
      actions.current.registerProse(key, handle);
    },
    registerFocus: (focus) => {
      actions.current.registerFocus(key, focus);
    },
    onChange: (make) => {
      actions.current.update(key, make);
    },
    onProseChange: (spans) => {
      actions.current.writeProse(key, spans);
    },
    onProseKeys: (keys) => block.kind === "prose" && actions.current.proseKeys(block, keys),
    onBlockKeys: (event) => actions.current.blockKeys(event, key),
    onSlashPick: (kind) => {
      actions.current.pickSlash(key, kind);
    },
    onInsertAfter: (made) => {
      actions.current.insertAfter(key, made);
    },
    onRemove: () => {
      actions.current.remove(key);
    },
    onMove: (by) => {
      actions.current.move(key, by);
    },
    onToggleMethod: () => {
      actions.current.toggleMethod(key);
    },
    onFiles: (files) => {
      actions.current.addFiles(files, key);
    },
    onCancelUpload: () => {
      actions.current.cancelUpload(key);
    },
    onMentionToBlock: (recordId) => {
      actions.current.mentionToBlock(key, recordId);
    },
    onReplaceFile: () => {
      actions.current.replaceFile(key);
    },
    onFileVersions: () => {
      actions.current.showVersions(key);
    },
  };
  const id = useId();
  const problem = blockProblem(block);
  const noteId = `${id}-note`;
  // A working block says what holds it back itself, beside where it's typed.
  const showProblem = held && problem && !upload;
  const { unexplained } = details;
  const reasonId = `${id}-reason`;
  const describedBy = [showProblem ? noteId : "", unexplained ? reasonId : ""]
    .filter(Boolean)
    .join(" ");
  const methodical = (block.kind === "prose" || block.kind === "checklist") && block.method;
  // These have no field of their own that takes the block's description.
  const whole =
    block.kind === "step" ||
    block.kind === "table" ||
    block.kind === "working_table" ||
    block.kind === "working_values";
  return (
    <div
      className="nb-block"
      role="group"
      aria-label={
        block.kind === "step"
          ? block.required
            ? "Protocol step"
            : "Protocol step, optional"
          : block.kind === "table"
            ? "Result table"
            : block.kind === "mention"
              ? "Mention"
              : (KINDS.find((k) => k.kind === block.kind)?.label ?? block.kind)
      }
      aria-describedby={unexplained && whole ? reasonId : undefined}
      data-kind={block.kind}
      data-method={methodical ? "" : undefined}
      data-unexplained={unexplained ? "" : undefined}
      data-block={block.key}
      id={block.block_id ? `block-${block.block_id}` : undefined}
    >
      {methodical ? (
        <span className="nb-method-tag" title="Copied when a new entry starts from this one">
          Method
        </span>
      ) : null}
      <div className="nb-block-body">
        <BlockInput {...props} describedBy={describedBy || undefined} />
      </div>
      {/* After what it acts on, in the grid's narrow column: the block's body has the rest. */}
      {block.kind === "step" || block.kind === "table" ? null : <BlockMenu {...props} />}
      <BlockDiscussion blockId={block.block_id} />
      {showProblem ? (
        <p className="nb-block-note" id={noteId}>
          {problem} Until then it’s not saved
          {block.block_id ? ", and the entry keeps it as it was last saved" : ""}.
        </p>
      ) : null}
      {unexplained ? (
        <div className="nb-block-note nb-block-reason">
          <span id={reasonId}>This change needs a reason.</span>
          <Button
            variant="quiet"
            onClick={() => {
              actions.current.giveReason();
            }}
          >
            Give a reason
          </Button>
        </div>
      ) : null}
    </div>
  );
});

function BlockMenu(props: EditableProps) {
  const { block } = props;
  const label =
    block.kind === "section"
      ? "section"
      : block.kind === "prose"
        ? "text"
        : block.kind === "working_table"
          ? "working table"
          : block.kind === "working_values"
            ? "named values"
            : block.kind;
  return (
    <MenuTrigger>
      <AriaButton
        className="button button-quiet button-icon nb-block-menu"
        aria-label={`Actions for this ${label}`}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <circle cx="9" cy="6" r="1.4" />
          <circle cx="15" cy="6" r="1.4" />
          <circle cx="9" cy="12" r="1.4" />
          <circle cx="15" cy="12" r="1.4" />
          <circle cx="9" cy="18" r="1.4" />
          <circle cx="15" cy="18" r="1.4" />
        </svg>
      </AriaButton>
      <Popover className="menu-popover" placement="bottom start">
        <Menu
          className="menu"
          aria-label={`Actions for this ${label}`}
          disabledKeys={[...(props.first ? ["up"] : []), ...(props.lastBlock ? ["down"] : [])]}
          onAction={(key) => {
            if (key === "up") props.onMove(-1);
            if (key === "down") props.onMove(1);
            if (key === "method") props.onToggleMethod();
            if (key === "replace") props.onReplaceFile();
            if (key === "versions") props.onFileVersions();
            if (key === "remove") props.onRemove();
          }}
        >
          <MenuItem id="up" className="menu-item" textValue="Move up">
            Move up <kbd className="nb-kbd">{keysText("Alt+Shift+↑")}</kbd>
          </MenuItem>
          <MenuItem id="down" className="menu-item" textValue="Move down">
            Move down <kbd className="nb-kbd">{keysText("Alt+Shift+↓")}</kbd>
          </MenuItem>
          {block.kind === "file" && block.file && !props.upload ? (
            <MenuItem id="replace" className="menu-item">
              Replace file…
            </MenuItem>
          ) : null}
          {block.kind === "file" && block.block_id ? (
            <MenuItem id="versions" className="menu-item">
              Earlier files…
            </MenuItem>
          ) : null}
          {block.kind === "prose" || block.kind === "checklist" ? (
            <MenuItem
              id="method"
              className="menu-item"
              textValue={block.method ? "Unmark as method" : "Mark as method"}
            >
              {block.method ? "Unmark as method" : "Mark as method"}
            </MenuItem>
          ) : null}
          <Separator className="menu-separator" />
          <MenuItem id="remove" className="menu-item menu-item-danger">
            Remove {label}
          </MenuItem>
        </Menu>
      </Popover>
    </MenuTrigger>
  );
}

function BlockInput(props: EditableProps & { describedBy: string | undefined }) {
  const { block } = props;
  switch (block.kind) {
    case "section":
      return <SectionInput {...props} block={block} />;
    case "prose":
      return <ProseBlock {...props} block={block} />;
    case "checklist":
      return <ChecklistInput {...props} block={block} />;
    case "image":
    case "file":
      return <AttachmentInput {...props} block={block} />;
    case "table":
      return (
        <ResultTableInput
          table={block.table}
          blockKey={block.key}
          blockId={block.block_id}
          onChange={(table: ResultTable) => {
            props.onChange((b) => (b.kind === "table" ? { ...b, table } : b));
          }}
          onRemove={props.onRemove}
        />
      );
    case "prompt":
      return <PromptInput {...props} block={block} />;
    case "working_table":
      return (
        <WorkingTableInput
          block={block}
          onChange={props.onChange}
          onRemove={props.onRemove}
          onBlockKeys={props.onBlockKeys}
          registerFocus={props.registerFocus}
        />
      );
    case "working_values":
      return (
        <WorkingValuesInput
          block={block}
          onChange={props.onChange}
          onRemove={props.onRemove}
          registerFocus={props.registerFocus}
        />
      );
    case "mention":
      return (
        <p className="nb-prose nb-prose-read">
          <MentionChip id={block.entity_id} />
        </p>
      );
    case "entity":
      return <RecordBlockView blockId={block.block_id} recordId={block.entity_id} editing />;
    case "step":
      return (
        <ProtocolStep
          blockId={block.block_id}
          instruction={block.instruction}
          required={block.required}
          outcome={props.outcome}
          actions={props.stepActions}
        />
      );
  }
}

function SectionInput(
  props: EditableProps & {
    block: Extract<Block, { kind: "section" }>;
    describedBy: string | undefined;
  },
) {
  const { block } = props;
  const ref = useRef<HTMLInputElement>(null);
  const { registerFocus } = props;
  useEffect(() => {
    registerFocus((at) => {
      const input = ref.current;
      if (!input) return;
      input.focus();
      const end = at === "start" ? 0 : input.value.length;
      input.setSelectionRange(end, end);
    });
    return () => {
      registerFocus(null);
    };
  }, [registerFocus]);
  return (
    <input
      ref={ref}
      className="nb-heading"
      type="text"
      value={block.heading}
      maxLength={200}
      placeholder="Section heading, such as Transfection"
      aria-label="Section heading"
      aria-describedby={props.describedBy}
      aria-invalid={props.held && !block.heading.trim() ? "true" : undefined}
      onChange={(event) => {
        const heading = event.target.value;
        props.onChange((b) => (b.kind === "section" ? { ...b, heading } : b));
      }}
      onKeyDown={(event) => {
        if (props.onBlockKeys(event)) {
          event.preventDefault();
          return;
        }
        if (event.key === "Enter") {
          event.preventDefault();
          props.onInsertAfter(emptyBlock("prose"));
        }
        if (event.key === "Backspace" && !block.heading && !props.first) {
          event.preventDefault();
          props.onRemove();
        }
      }}
    />
  );
}

/** A template's prompt: what to record, a hint, and the answer written here. */
function PromptInput(
  props: EditableProps & {
    block: Extract<Block, { kind: "prompt" }>;
    describedBy: string | undefined;
  },
) {
  const { block, registerFocus } = props;
  const id = useId();
  const input = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    registerFocus((at) => {
      const el = input.current;
      if (!el) return;
      el.focus();
      const to = at === "start" ? 0 : el.value.length;
      el.setSelectionRange(to, to);
    });
    return () => {
      registerFocus(null);
    };
  }, [registerFocus]);
  return (
    <div className="nb-prompt">
      <label className="nb-prompt-label" htmlFor={`${id}-answer`}>
        {block.prompt_label}
      </label>
      {block.prompt_hint ? (
        <p className="nb-prompt-hint muted" id={`${id}-hint`}>
          {block.prompt_hint}
        </p>
      ) : null}
      <Growing
        id={`${id}-answer`}
        className="nb-prompt-answer"
        value={block.prompt_answer ?? ""}
        maxLength={10000}
        placeholder="Write your answer"
        aria-describedby={
          [block.prompt_hint ? `${id}-hint` : "", props.describedBy ?? ""]
            .filter(Boolean)
            .join(" ") || undefined
        }
        inputRef={(el) => {
          input.current = el;
        }}
        onChange={(text) => {
          props.onChange((b) => (b.kind === "prompt" ? { ...b, prompt_answer: text } : b));
        }}
        onKeyDown={(event) => {
          if (props.onBlockKeys(event)) event.preventDefault();
        }}
      />
    </div>
  );
}

function ProseBlock(
  props: EditableProps & {
    block: Extract<Block, { kind: "prose" }>;
    describedBy: string | undefined;
  },
) {
  const { block, registerProse, registerFocus } = props;
  const handle = useRef<ProseHandle | null>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const listId = useId();
  const mentionListId = useId();
  const refs = useReferences();
  const shown = useCallback((id: string) => mentionText(id, refs), [refs]);
  const projectId = useContext(ProjectContext);
  const { say } = useMessages();
  useEffect(() => {
    registerFocus((at) => handle.current?.focus(at === "start" ? 0 : "end"));
    return () => {
      registerFocus(null);
    };
  }, [registerFocus]);
  const text = textOf(block.prose);
  const options = props.slash !== null ? matching(text.slice(1)) : [];

  // "@" and what's typed after it, while the caret's there: what it finds to mention.
  const [mention, setMention] = useState<{ start: number; query: string; index: number } | null>(
    null,
  );
  /** Where an "@" was, whose list Escape closed: it stays closed until it's typed again. */
  const dismissed = useRef<number | null>(null);
  const search = useMentionSearch(mention ? mention.query : null, projectId);
  const latestSpans = useRef(block.prose);
  useEffect(() => {
    latestSpans.current = block.prose;
  }, [block.prose]);
  const look = (spans: readonly Span[] = latestSpans.current) => {
    const selected = handle.current?.selection();
    const caret = selected?.start === selected?.end ? selected?.start : undefined;
    const found = caret === undefined ? null : mentionQuery(spans, caret);
    if (found?.start !== dismissed.current) dismissed.current = null;
    // Another text, another list: its first is chosen again.
    setMention((was) => {
      if (!found || found.start === dismissed.current) return null;
      if (was?.start === found.start && was.query === found.query) return was;
      return { ...found, index: 0 };
    });
  };
  // The caret moving away from the "@", by keys or the pointer, closes its list.
  useEffect(() => {
    if (!mention) return;
    const moved = () => {
      look();
    };
    document.addEventListener("selectionchange", moved);
    return () => {
      document.removeEventListener("selectionchange", moved);
    };
  }, [mention !== null]); // eslint-disable-line react-hooks/exhaustive-deps -- while it's open

  /** The text Enter was pressed on before its answer came: what's chosen once it does. */
  const waiting = useRef<string | null>(null);
  const insert = (choice: Choice) => {
    const at = mention;
    const selected = handle.current?.selection();
    if (!at || !selected) return;
    refs.onPick?.(choice);
    setMention(null);
    dismissed.current = null;
    // A space after it, as in a message, so typing goes on after the name.
    handle.current?.replace(at.start, selected.end, [mentionSpan(choice.id), { text: " " }]);
    say(`Mentioned ${choice.title}${choice.hrid ? ` (${choice.hrid})` : ""}.`);
  };

  const mentionKeys = (keys: ProseKeys): boolean => {
    const { event } = keys;
    if (!mention) {
      // Alt+Enter next to a mention opens what can be done with it.
      if (event.key === "Enter" && event.altKey) {
        const el =
          handle.current?.mentionAt(keys.start - 1) ?? handle.current?.mentionAt(keys.start);
        if (el?.dataset["mention"]) {
          setActions({ id: el.dataset["mention"], el });
          return true;
        }
      }
      return false;
    }
    const count = search.choices.length;
    // What's listed may be the last text's while this one's is searched for: nothing is
    // chosen from it by keys. Enter waits, and takes the first of this text's answer.
    if (!search.settled) {
      if (event.key === "Enter" || event.key === "Tab") {
        waiting.current = mention.query;
        return true;
      }
      if (event.key === "ArrowDown" || event.key === "ArrowUp") return true;
    }
    if ((event.key === "ArrowDown" || event.key === "ArrowUp") && count) {
      const by = event.key === "ArrowDown" ? 1 : -1;
      setMention({ ...mention, index: (mention.index + by + count) % count });
      return true;
    }
    if ((event.key === "Enter" || event.key === "Tab") && count) {
      const chosen = search.choices[mention.index] ?? search.choices[0];
      if (chosen) insert(chosen);
      return true;
    }
    // Nothing listed because the search ran out of time: Enter searches again.
    if (event.key === "Enter" && search.ranOut) {
      search.retry();
      return true;
    }
    if (event.key === "Escape") {
      dismissed.current = mention.start;
      setMention(null);
      return true;
    }
    return false;
  };

  // Enter was pressed while this text was searched for: once its answer comes, its first,
  // or nothing if none matches. Typing on, or closing the list, forgets it.
  useEffect(() => {
    if (waiting.current === null) return;
    if (mention?.query !== waiting.current) {
      waiting.current = null;
      return;
    }
    if (!search.settled) return;
    waiting.current = null;
    const chosen = search.choices[mention.index] ?? search.choices[0];
    if (chosen) insert(chosen);
  });

  // A mention's card on hover, and what can be done with one when it's pressed.
  const [hovered, setHovered] = useState<{ id: string; top: number; left: number } | null>(null);
  const [actions, setActions] = useState<{ id: string; el: HTMLElement } | null>(null);
  const actionsAt = useMemo(() => ({ current: actions?.el ?? null }), [actions]);
  const chipOf = (target: EventTarget | null): HTMLElement | null =>
    target instanceof Element ? target.closest<HTMLElement>("[data-mention]") : null;

  const listOpen = Boolean(mention) && (search.choices.length > 0 || search.empty !== null);
  const active =
    mention && search.choices.length
      ? {
          controls: mentionListId,
          ...(search.settled ? { active: `${mentionListId}-${String(mention.index)}` } : {}),
        }
      : options.length
        ? { controls: listId, active: `${listId}-${String(props.slash ?? 0)}` }
        : {};
  const hoveredTarget = hovered ? refs.targets.get(hovered.id) : undefined;
  const acting = actions ? refs.targets.get(actions.id) : undefined;
  return (
    // A mention in the text isn't focusable on its own: by keys, Alt+Enter beside it does
    // what pressing it does, and the editor's shortcuts list says so.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions, jsx-a11y/click-events-have-key-events -- see above
    <div
      className="nb-prose-wrap"
      ref={wrap}
      onPointerOver={(event) => {
        const chip = chipOf(event.target);
        const id = chip?.dataset["mention"];
        // Measured only over a mention: reading where a block is lays out the whole entry
        // first, which a long one takes a while to do, and the pointer crosses every block.
        if (!chip || !id) return;
        const box = wrap.current?.getBoundingClientRect();
        if (!box) return;
        const at = chip.getBoundingClientRect();
        setHovered({ id, top: at.bottom - box.top + 4, left: at.left - box.left });
      }}
      onPointerOut={(event) => {
        if (chipOf(event.target) && !chipOf(event.relatedTarget)) setHovered(null);
      }}
      onClick={(event) => {
        const chip = chipOf(event.target);
        const id = chip?.dataset["mention"];
        if (chip && id) {
          setHovered(null);
          setActions({ id, el: chip });
        }
      }}
    >
      <ProseInput
        ref={(h) => {
          handle.current = h;
          registerProse(h);
        }}
        spans={block.prose}
        label={block.method ? "Text, marked as method" : "Text"}
        placeholder={
          props.only || props.lastBlock
            ? "Write here, type @ to mention a record, or / to add a section, checklist, image or file"
            : "Write here"
        }
        describedBy={props.describedBy}
        onChange={(spans) => {
          props.onProseChange(spans);
          look(spans);
        }}
        onKeys={(keys) => mentionKeys(keys) || props.onProseKeys(keys)}
        onFiles={props.onFiles}
        mentionShown={shown}
        {...active}
      />
      {listOpen ? (
        <MentionList
          id={mentionListId}
          search={search}
          index={mention?.index ?? 0}
          onPick={insert}
        />
      ) : null}
      {options.length && !listOpen ? (
        <div className="nb-slash menu" id={listId} role="listbox" aria-label="Add a block">
          {options.map((option, i) => (
            <div
              key={option.kind}
              id={`${listId}-${String(i)}`}
              role="option"
              tabIndex={-1}
              aria-selected={i === props.slash}
              className="menu-item"
              data-focused={i === props.slash ? "true" : undefined}
              onMouseDown={(event) => {
                event.preventDefault();
                props.onSlashPick(option.kind);
              }}
            >
              <span className="nb-menu-label">{option.label}</span>
              <span className="nb-menu-hint">{option.hint}</span>
            </div>
          ))}
        </div>
      ) : null}
      {hovered && hoveredTarget && !actions ? (
        <span
          className="nb-mention-card"
          aria-hidden="true"
          style={{ top: hovered.top, left: hovered.left }}
        >
          <MentionCardBody target={hoveredTarget} />
        </span>
      ) : null}
      <Popover
        className="menu-popover nb-mention-actions"
        triggerRef={actionsAt}
        isOpen={actions !== null}
        onOpenChange={(open) => {
          if (!open) setActions(null);
        }}
        placement="bottom start"
      >
        <Dialog className="nb-mention-dialog" aria-label="Mention">
          {actions ? (
            <MentionActions
              target={acting}
              onClose={() => {
                setActions(null);
              }}
              onBlock={() => {
                const id = actions.id;
                setActions(null);
                props.onMentionToBlock(id);
              }}
              onRemove={() => {
                const el = actions.el;
                setActions(null);
                const at = handle.current?.mentionOffset(el);
                if (at != null) handle.current?.replace(at, at + 1, []);
                say("Mention removed.");
              }}
            />
          ) : null}
        </Dialog>
      </Popover>
    </div>
  );
}

/** What can be done with a mention in the text being written: open it, show it as a record
 * block after the text, or take it out. */
function MentionActions({
  target,
  onClose,
  onBlock,
  onRemove,
}: {
  target: Target | null | undefined;
  onClose: () => void;
  onBlock: () => void;
  onRemove: () => void;
}) {
  return (
    <div className="nb-mention-menu">
      {target ? (
        <p className="nb-mention-card-static">
          <MentionCardBody target={target} />
        </p>
      ) : (
        <p className="muted">
          {target === null ? "A record you can’t open." : "Its name shows once the entry’s saved."}
        </p>
      )}
      <div className="nb-mention-menu-actions">
        {target ? (
          <Link {...targetLink(target)} className={buttonClass("quiet")} onClick={onClose}>
            Open <span className="visually-hidden">{target.title}</span>
          </Link>
        ) : null}
        {target !== null ? <Button onClick={onBlock}>Show as a block</Button> : null}
        <Button variant="quiet" onClick={onRemove}>
          Remove mention
        </Button>
      </div>
    </div>
  );
}

/** A textarea that grows with what's in it. */
function Growing({
  value,
  onChange,
  inputRef,
  ...rest
}: Omit<React.TextareaHTMLAttributes<HTMLTextAreaElement>, "onChange" | "value"> & {
  value: string;
  onChange: (value: string) => void;
  inputRef?: (el: HTMLTextAreaElement | null) => void;
}) {
  const ref = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${String(el.scrollHeight)}px`;
  }, [value]);
  return (
    <textarea
      {...rest}
      ref={(el) => {
        ref.current = el;
        inputRef?.(el);
      }}
      rows={1}
      value={value}
      onChange={(event) => {
        onChange(event.target.value.replaceAll("\u0000", ""));
      }}
    />
  );
}

function ChecklistInput(
  props: EditableProps & {
    block: Extract<Block, { kind: "checklist" }>;
    describedBy: string | undefined;
  },
) {
  const { block, registerFocus } = props;
  const inputs = useRef(new Map<string, HTMLTextAreaElement>());
  const [focusStep, setFocusStep] = useState<{ key: string; at: "start" | "end" } | null>(null);
  useEffect(() => {
    registerFocus((at) => {
      const step = at === "start" ? block.steps[0] : block.steps[block.steps.length - 1];
      if (step) setFocusStep({ key: step.key, at: at ?? "end" });
    });
    return () => {
      registerFocus(null);
    };
  }, [registerFocus, block.steps]);
  useEffect(() => {
    if (!focusStep) return;
    const el = inputs.current.get(focusStep.key);
    if (!el) return;
    el.focus();
    const at = focusStep.at === "start" ? 0 : el.value.length;
    el.setSelectionRange(at, at);
    setFocusStep(null);
  }, [focusStep, block.steps]);
  const setSteps = (steps: typeof block.steps) => {
    props.onChange((b) => (b.kind === "checklist" ? { ...b, steps } : b));
  };
  return (
    <ul
      className="nb-checklist"
      aria-label={block.method ? "Checklist, marked as method" : "Checklist"}
      aria-describedby={props.describedBy}
    >
      {block.steps.map((step, i) => (
        <li key={step.key} className="nb-step">
          <input
            type="checkbox"
            checked={step.checked}
            aria-label={`Done: ${step.text || `step ${String(i + 1)}`}`}
            onChange={(event) => {
              const checked = event.target.checked;
              setSteps(block.steps.map((s) => (s.key === step.key ? { ...s, checked } : s)));
            }}
          />
          <Growing
            className="nb-step-text"
            value={step.text}
            maxLength={1000}
            aria-label={`Step ${String(i + 1)}`}
            placeholder={i === 0 ? "A step, such as Thaw the cells" : "Next step"}
            inputRef={(el) => {
              if (el) inputs.current.set(step.key, el);
              else inputs.current.delete(step.key);
            }}
            onChange={(text) => {
              setSteps(block.steps.map((s) => (s.key === step.key ? { ...s, text } : s)));
            }}
            onKeyDown={(event) => {
              if (props.onBlockKeys(event)) {
                event.preventDefault();
                return;
              }
              const el = event.currentTarget;
              const atStart = el.selectionStart === 0 && el.selectionEnd === 0;
              const atEnd = el.selectionStart === el.value.length;
              if (event.key === "Enter" && isMod(event)) {
                event.preventDefault();
                setSteps(
                  block.steps.map((s) => (s.key === step.key ? { ...s, checked: !s.checked } : s)),
                );
                return;
              }
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                if (!step.text.trim() && i === block.steps.length - 1 && block.steps.length > 1) {
                  // An empty last step: leave the checklist for a new paragraph.
                  setSteps(block.steps.slice(0, -1));
                  props.onInsertAfter(emptyBlock("prose"));
                  return;
                }
                if (block.steps.length >= 100) return;
                const made = {
                  key: newKey(),
                  text: el.value.slice(el.selectionEnd),
                  checked: false,
                };
                const kept = { ...step, text: el.value.slice(0, el.selectionStart) };
                const steps = [...block.steps];
                steps.splice(i, 1, kept, made);
                setSteps(steps);
                setFocusStep({ key: made.key, at: "start" });
                return;
              }
              if (event.key === "Backspace" && atStart) {
                event.preventDefault();
                if (block.steps.length === 1 && !step.text) {
                  props.onRemove();
                  return;
                }
                const previous = block.steps[i - 1];
                if (!previous) return;
                const joined = { ...previous, text: previous.text + step.text };
                setSteps(
                  block.steps
                    .filter((s) => s.key !== step.key)
                    .map((s) => (s.key === previous.key ? joined : s)),
                );
                setFocusStep({ key: previous.key, at: "end" });
                return;
              }
              if (event.key === "ArrowUp" && atStart) {
                const previous = block.steps[i - 1];
                if (previous) {
                  event.preventDefault();
                  setFocusStep({ key: previous.key, at: "end" });
                }
              }
              if (event.key === "ArrowDown" && atEnd) {
                const next = block.steps[i + 1];
                if (next) {
                  event.preventDefault();
                  setFocusStep({ key: next.key, at: "start" });
                }
              }
            }}
          />
        </li>
      ))}
    </ul>
  );
}

function AttachmentInput(
  props: EditableProps & {
    block: Extract<Block, { kind: "image" | "file" }>;
    describedBy: string | undefined;
  },
) {
  const { block, upload, registerFocus } = props;
  const caption = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    registerFocus((at) => {
      const el = caption.current;
      if (!el) return;
      el.focus();
      const to = at === "start" ? 0 : el.value.length;
      el.setSelectionRange(to, to);
    });
    return () => {
      registerFocus(null);
    };
  }, [registerFocus]);
  const id = block.kind === "image" ? block.image : block.file;
  return (
    <figure className={`nb-figure nb-figure-${block.kind}`}>
      {upload ? (
        <div className="nb-upload" role="status">
          {upload.local ? <img className="nb-image" src={upload.local} alt="" /> : null}
          <p>{upload.error ?? <UploadStatus name={upload.name} progress={upload.progress} />}</p>
          {!upload.error &&
          upload.progress.phase !== "scanning" &&
          upload.progress.phase !== "checking" ? (
            <progress
              max={1}
              value={upload.progress.total ? upload.progress.done / upload.progress.total : 1}
              aria-label={`Uploading ${upload.name}`}
            />
          ) : null}
          <Button variant="quiet" onClick={props.onCancelUpload}>
            {upload.error ? "Remove" : "Cancel upload"}
          </Button>
        </div>
      ) : id ? (
        block.kind === "image" ? (
          <NotebookFigure id={id} caption={block.caption} />
        ) : (
          <NotebookFileBlockContent id={id} block={block.block_id} context={props.fileContext} />
        )
      ) : null}
      <figcaption>
        <Growing
          className="nb-caption"
          value={block.caption}
          maxLength={2000}
          aria-label={block.kind === "image" ? "Image caption" : "File caption"}
          aria-describedby={props.describedBy}
          placeholder={
            block.kind === "image"
              ? "Caption: what the image shows"
              : "Caption: what the file holds"
          }
          inputRef={(el) => {
            caption.current = el;
          }}
          onChange={(text) => {
            props.onChange((b) =>
              b.kind === "image" || b.kind === "file" ? { ...b, caption: text } : b,
            );
          }}
          onKeyDown={(event) => {
            if (props.onBlockKeys(event)) {
              event.preventDefault();
              return;
            }
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              props.onInsertAfter(emptyBlock("prose"));
            }
          }}
        />
      </figcaption>
    </figure>
  );
}

/** Blocks both people changed, or blocks both moved into different orders: each one's
 * version, and which to keep. */
function ConflictPanel({
  conflicts,
  by,
  blocks,
  onResolve,
}: {
  conflicts: Conflict[];
  by: string[];
  /** The document as it is here, which names the blocks in an order. */
  blocks: readonly Block[];
  onResolve: (choices: ReadonlyMap<string, "mine" | "theirs">) => void;
}) {
  const id = useId();
  const [choices, setChoices] = useState<Map<string, "mine" | "theirs">>(new Map());
  const who = by.length ? by.join(" and ") : "Someone";
  const theirs = by.length === 1 ? `${by[0] ?? ""}’s` : undefined;
  const all = conflicts.every((c) => choices.has(c.key));
  const changed = conflicts.filter((c) => !c.order).length;
  const moved = conflicts.some((c) => c.order);
  const blocksText = changed === 1 ? "block" : `${String(changed)} blocks`;
  const choose = (key: string, side: "mine" | "theirs") => {
    setChoices((was) => new Map(was).set(key, side));
  };
  return (
    <section className="alert alert-warning nb-conflict" aria-labelledby={`${id}-title`}>
      <h3 className="section-title" id={`${id}-title`}>
        {!changed
          ? `${withYou(by)} ${by.length > 1 ? "all" : "both"} moved blocks into different orders`
          : moved
            ? `${who} changed the same ${blocksText} as you, and moved blocks into a different order`
            : `${who} changed the same ${blocksText} as you`}
      </h3>
      <p>
        Everything else from both of you is in the entry.{" "}
        {!changed
          ? "Choose which order to keep."
          : moved
            ? `Choose which version of ${changed === 1 ? "the block" : "each block"} to keep, and which order.`
            : `For ${changed === 1 ? "this block" : "each block"}, choose which version to keep.`}{" "}
        Saving waits until you do; what you type meanwhile is kept.
      </p>
      <ol className="nb-conflicts">
        {conflicts.map((conflict, i) => {
          const name = `${id}-${conflict.key}`;
          if (conflict.order) {
            return (
              <li key={conflict.key}>
                <OrderChoice
                  number={i + 1}
                  order={conflict.order}
                  blocks={blocks}
                  theirs={theirs ?? "their"}
                  chosen={choices.get(conflict.key)}
                  onChoose={(side) => {
                    choose(conflict.key, side);
                  }}
                  name={name}
                />
              </li>
            );
          }
          const mine = conflict.mine ? serialize(conflict.mine) : undefined;
          return (
            <li key={conflict.key}>
              <fieldset>
                <legend>
                  {String(i + 1)}.{" "}
                  {blockLabel(
                    conflict.base ?? mine ?? conflict.theirs ?? { kind: "prose", prose: [] },
                  )}
                </legend>
                <div className="nb-conflict-sides">
                  <Side
                    keep="Keep yours"
                    block={mine}
                    chosen={choices.get(conflict.key) === "mine"}
                    onChoose={() => {
                      choose(conflict.key, "mine");
                    }}
                    name={name}
                  />
                  <Side
                    keep={`Keep ${theirs ?? "theirs"}`}
                    block={conflict.theirs}
                    chosen={choices.get(conflict.key) === "theirs"}
                    onChoose={() => {
                      choose(conflict.key, "theirs");
                    }}
                    name={name}
                  />
                </div>
              </fieldset>
            </li>
          );
        })}
      </ol>
      <div className="actions">
        <Button
          variant="primary"
          disabled={!all}
          onClick={() => {
            onResolve(choices);
          }}
        >
          {!changed ? "Keep this order" : moved ? "Keep these choices" : "Keep these versions"}
        </Button>
      </div>
    </section>
  );
}

/** "You and Ana Ruiz", or "You, Ana Ruiz and Ben Okafor". */
function withYou(by: readonly string[]): string {
  if (!by.length) return "You and someone else";
  const others = by.slice(0, -1);
  return `You${others.map((name) => `, ${name}`).join("")} and ${by.at(-1) ?? ""}`;
}

/** The two orders side by side, as each choice leaves the document. */
function OrderChoice({
  number,
  order,
  blocks,
  theirs,
  chosen,
  onChoose,
  name,
}: {
  number: number;
  order: { mine: string[]; theirs: string[] };
  blocks: readonly Block[];
  /** Whose the other order is, as in "Ana Ruiz’s order". */
  theirs: string;
  chosen: "mine" | "theirs" | undefined;
  onChoose: (side: "mine" | "theirs") => void;
  name: string;
}) {
  const id = useId();
  const byKey = new Map(blocks.map((b) => [b.key, b]));
  const moved = placedDifferently(order.mine, order.theirs);
  return (
    <fieldset aria-describedby={`${id}-note`}>
      <legend>{String(number)}. Order of the blocks</legend>
      <p className="nb-order-note muted" id={`${id}-note`}>
        Highlighted blocks are in a different place in each order.
      </p>
      <div className="nb-conflict-sides">
        {(["mine", "theirs"] as const).map((side) => {
          const head = `${id}-${side}-head`;
          const list = `${id}-${side}-list`;
          return (
            <label key={side} className={`nb-side${chosen === side ? " nb-side-chosen" : ""}`}>
              <span className="nb-side-head">
                <input
                  type="radio"
                  name={name}
                  checked={chosen === side}
                  onChange={() => {
                    onChoose(side);
                  }}
                  aria-labelledby={head}
                  aria-describedby={list}
                />
                <span id={head}>Keep {side === "mine" ? "your" : theirs} order</span>
              </span>
              <span className="nb-order" role="list" id={list}>
                {orderRows(order[side], moved).map((row, i) =>
                  "same" in row ? (
                    <span className="nb-order-same muted" role="listitem" key={`same-${String(i)}`}>
                      {String(row.same)} blocks in the same place
                    </span>
                  ) : (
                    <OrderItem key={row.id} block={byKey.get(row.id)} moved={row.moved} />
                  ),
                )}
              </span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

function OrderItem({ block, moved }: { block: Block | undefined; moved: boolean }) {
  const shown = block ? serialize(block) : undefined;
  return (
    <span className={`nb-order-item${moved ? " nb-order-moved" : ""}`} role="listitem">
      {shown?.kind === "section" ? (
        <span className="nb-order-section">
          <strong>{shown.heading.trim() || "Section"}</strong>{" "}
          <span className="muted">{sectionDate(shown.date)}</span>
        </span>
      ) : (
        <span className="nb-order-line">{shown ? firstLine(shown) : "A block you removed"}</span>
      )}
      {moved ? <span className="visually-hidden">, in a different place</span> : null}
    </span>
  );
}

function Side({
  keep,
  block,
  chosen,
  onChoose,
  name,
}: {
  keep: string;
  block: ServerBlock | undefined;
  chosen: boolean;
  onChoose: () => void;
  name: string;
}) {
  return (
    <label className={`nb-side${chosen ? " nb-side-chosen" : ""}`}>
      <span className="nb-side-head">
        <input type="radio" name={name} checked={chosen} onChange={onChoose} />
        {keep}
      </span>
      <span className="nb-side-body">
        {block ? <BlockView block={block} /> : <em className="muted">Removed</em>}
      </span>
    </label>
  );
}

function ShortcutsDialog({ isOpen, onClose }: { isOpen: boolean; onClose: () => void }) {
  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen={isOpen}
      isDismissable
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            Keyboard shortcuts
          </Heading>
          <table className="nb-shortcuts">
            <caption className="visually-hidden">Keys in a notebook entry</caption>
            <thead>
              <tr>
                <th scope="col">Keys</th>
                <th scope="col">What they do</th>
              </tr>
            </thead>
            <tbody>
              {SHORTCUTS.map((s) => (
                <tr key={s.keys}>
                  <td>
                    <kbd className="nb-kbd">{keysText(s.keys)}</kbd>
                  </td>
                  <td>{s.does}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="actions">
            <Button variant="primary" onClick={onClose}>
              Close
            </Button>
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
