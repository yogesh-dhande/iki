/**
 * Writing a notebook entry (ADR 0335): the editor's copy of its document, saved as the
 * person types and checkpointed when it matters.
 *
 * - **Autosave**: a moment after typing stops (and every few seconds while it doesn't), the
 *   whole document goes to Iki with the draft's edit number and the entry's revision. Iki
 *   appends it to the entry's edit history and returns blocks it changed while saving.
 *   The entry's revision doesn't change.
 * - **Someone else saved meanwhile** (409, or 412 with a newer edit): their save and this
 *   person's typing are merged block by block. Blocks both changed differently are put to
 *   the person, both versions shown; nothing typed is dropped.
 * - **The record changed but the draft didn't** (412 with the same edit, after a rename or
 *   a state change): the save is made again from the new revision. Nothing to settle.
 * - **It couldn't be saved** (offline, or Iki failed): it's tried again, waiting longer each
 *   time, and the page says so. What's typed is kept in this browser until it's saved, so
 *   closing the tab loses nothing: opening the entry again brings it back.
 * - **Iki refused it** (a block it won't take, or the entry can't change now): the page says
 *   why, and the next change the person makes is sent again, as is Try again. Pins are
 *   Iki's: the editor never sends a record block's, and takes the ones each save returns.
 * - **Checkpoint**: on demand, after five minutes without typing, and before submitting or
 *   signing, the saved draft becomes a numbered revision of the entry. Signing needs a
 *   signing checkpoint, which pins record blocks: Iki says when one is still needed, even
 *   with nothing new to save.
 * - **A reason for its changes** (ADR 0120, 0392): every save needs one once the entry's
 *   lock was lifted, as when review returns it, and while a signature given on its revision
 *   would lapse: Iki says so with the draft, and the person gives one before anything is
 *   saved. Under a regulated flow Iki decides at each save, so the page saves what's typed
 *   and asks only when Iki refuses, saying why and for which blocks. Nothing more is saved
 *   till the person says why; what's typed stays, and the same edit is sent with the reason.
 *   A reason goes with each save after, up to and including the next checkpoint, idle ones
 *   too; the next change that needs one asks afresh. After a lifted lock it goes on until
 *   the entry locks again.
 */

import { ifMatch, isStale, unwrap, type Problem } from "@ikisci/sdk";
import { useEffect, useState, useSyncExternalStore } from "react";

import { iki, problemOf } from "./api";
import {
  entryFlags,
  reasonCauses,
  valueReason,
  type ChangeReason,
  type ChangeReasons,
  type ReasonCause,
} from "./change-reasons";
import { registerDraft } from "./notebook-live";
import {
  blockKindLabel,
  fromServer,
  merge,
  type Correction,
  savable,
  sameSent,
  serialize,
  type Block,
  type CheckpointKind,
  type Conflict,
  type Draft,
  type NotebookEdit,
  type ServerBlock,
} from "./notebook";
import { rowOf, type UnitInfo } from "./notebook-working";

/** Waits, in milliseconds. Tests shorten them. */
export const draftTiming = {
  /** After the last keystroke, before saving. */
  quiet: 800,
  /** At most this long between saves while someone keeps typing. */
  most: 5000,
  /** Without typing, before the saved draft is checkpointed. */
  idle: 5 * 60_000,
  /** Before trying a failed save again, doubling to `retryMost`. */
  retry: 2000,
  retryMost: 30_000,
  /** Between keeping a copy of what's typed in this browser. */
  backup: 400,
};

export type SaveError =
  | { kind: "offline"; message: string; retryAt: number }
  /** Iki refused it: something in a block it won't take, or the entry was locked, archived
   * or the person can't edit it now. Sent again at the next change. */
  | { kind: "refused"; message: string }
  /** Iki asked for a reason, or refused the one given: nothing is saved until the person
   * gives one. `causes` is why, when Iki says. */
  | {
      kind: "reason";
      message: string;
      causes: ReasonCause[];
      /** The checkpoint it refused, when it wasn't a save: what's typed is saved. */
      checkpoint?: CheckpointKind;
    };

export interface ConflictState {
  /** The other people's save the person is settling against. */
  theirs: Draft;
  /** The document both started from. */
  base: ServerBlock[];
  conflicts: Conflict[];
  /** Who saved the other changes, by name. */
  by: string[];
}

export interface DraftSnapshot {
  loaded: boolean;
  loadProblem: Problem | null;
  blocks: Block[];
  /** The draft as Iki has it, which this copy was last saved over. */
  revision: number;
  edit: number;
  /** Autosaves wait for a checkpoint. */
  pending: boolean;
  /** Signing waits for a signing checkpoint, even with nothing pending: Iki says so when a
   * record block, working table or file the signature covers isn't pinned yet. */
  signingCheckpoint: boolean;
  /** Typed and not yet in Iki. */
  dirty: boolean;
  saving: boolean;
  checkpointing: boolean;
  savedAt: number | null;
  /** Blocks not saved as they are, as they're incomplete (an image uploading, a caption to
   * write): their editor keys. */
  held: string[];
  error: SaveError | null;
  conflict: ConflictState | null;
  /** Something the person should know that happened to their document: changes merged in,
   * or text brought back from this browser. */
  notice: string | null;
  /** Set once the entry's lock was lifted: each save needs a reason. */
  correction: Correction | null;
  /** What Iki says the entry's changes need, as of the draft it last read or saved. */
  can: ChangeReasons;
  /** Why every save needs a reason now (ADR 0392), or null: its lock was lifted, or a change
   * lapses a pending signature. What else needs one, Iki says when it refuses (`error`). */
  reasonNeeded: ChangeReason | null;
  /** The person's reason for these changes, sent with each save; empty until they give one,
   * and after the checkpoint it went with. */
  reason: string;
  /** Changes are typed, kept in this browser until the person gives that reason. */
  awaitingReason: boolean;
  /** Iki refused to checkpoint what's saved, for something in it the person can put right,
   * such as a working table's value that its records no longer give: autosave carries on,
   * and the block shows where. */
  checkpointProblem: CheckpointProblem | null;
}

/** Why a checkpoint was refused, with each problem's place in the document as it was sent:
 * `keys` names the block at each index. */
export interface CheckpointProblem {
  message: string;
  errors: { pointer?: string | null; detail: string }[];
  keys: string[];
}

interface Backup {
  edit: number;
  revision: number;
  base: ServerBlock[];
  blocks: Block[];
  at: number;
}

function backupKey(entityId: string, userId: string): string {
  return `iki.notebook.${userId}.${entityId}`;
}

function readBackup(key: string): Backup | null {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as Backup) : null;
  } catch {
    return null;
  }
}

function writeBackup(key: string, backup: Backup | null): void {
  try {
    if (backup) window.localStorage.setItem(key, JSON.stringify(backup));
    else window.localStorage.removeItem(key);
  } catch {
    // Storage is full or blocked: the page still saves to Iki.
  }
}

function names(edits: readonly NotebookEdit[], after: number, me: string): string[] {
  const seen = new Set<string>();
  for (const edit of edits) {
    if (edit.sequence <= after) continue;
    const who = edit.agent
      ? `${edit.agent.name} for ${edit.user?.name ?? "someone"}`
      : edit.user?.name;
    if (who && edit.user?.id !== me) seen.add(who);
  }
  return [...seen];
}

const INITIAL: DraftSnapshot = {
  loaded: false,
  loadProblem: null,
  blocks: [],
  revision: 0,
  edit: 0,
  pending: false,
  signingCheckpoint: false,
  dirty: false,
  saving: false,
  checkpointing: false,
  savedAt: null,
  held: [],
  error: null,
  conflict: null,
  notice: null,
  correction: null,
  can: {},
  reasonNeeded: null,
  reason: "",
  awaitingReason: false,
  checkpointProblem: null,
};

/**
 * One entry's draft, as one person edits it. A store outside React, so saves and their
 * timers carry on between renders; the hook below reads it.
 */
export class DraftController {
  private state: DraftSnapshot = INITIAL;
  /** The last change to the entry apart from its document: see `inTurn`. */
  private changes: Promise<unknown> = Promise.resolve();
  private readonly listeners = new Set<() => void>();
  /** The document as Iki has it at `edit`. */
  private base: ServerBlock[] = [];
  /** Each block as Iki has it, by `blockIdentity`: what a block held here is sent as. */
  private readonly lastSaved = new Map<string, ServerBlock>();
  private quietTimer: ReturnType<typeof setTimeout> | undefined;
  private mostTimer: ReturnType<typeof setTimeout> | undefined;
  private idleTimer: ReturnType<typeof setTimeout> | undefined;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  private backupTimer: ReturnType<typeof setTimeout> | undefined;
  private retries = 0;
  private again = false;
  private inFlight: Promise<boolean> | null = null;
  private disposed = false;
  private loading: Promise<void> | null = null;
  private generation = 0;
  private readonly storageKey: string;
  /** The units Iki lists, by code: what tells two units apart as of one kind. */
  private units: ReadonlyMap<string, UnitInfo> = new Map();

  constructor(
    readonly entityId: string,
    private readonly me: string,
    /** Told when the entry's revision changes, or whether autosaves wait for a
     * checkpoint, so the page reads the record again: what can be signed changes. Not
     * told of its own checkpoint, whose write refreshes those reads itself. */
    private readonly onChanged: () => void = () => undefined,
  ) {
    this.storageKey = backupKey(entityId, me);
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): DraftSnapshot => this.state;

  private set(next: Partial<DraftSnapshot>): void {
    this.state = { ...this.state, ...next };
    for (const listener of this.listeners) listener();
  }

  /** Begins, or begins again after `dispose` (as React does in development). */
  start(): number {
    this.disposed = false;
    this.generation += 1;
    if (!this.state.loaded && !this.loading) {
      this.loading = this.load().finally(() => {
        this.loading = null;
      });
    }
    return this.generation;
  }

  /** Saves what's typed, then stops, unless it was started again meanwhile. */
  stop(generation: number): void {
    void this.flush().finally(() => {
      if (generation === this.generation) this.dispose();
    });
  }

  dispose(): void {
    this.disposed = true;
    for (const timer of [
      this.quietTimer,
      this.mostTimer,
      this.idleTimer,
      this.retryTimer,
      this.backupTimer,
    ]) {
      clearTimeout(timer);
    }
    this.keepCopy();
  }

  /** Reads the draft, and brings back what this browser kept of unsaved typing. */
  async load(draft?: Draft): Promise<void> {
    let read = draft;
    if (!read) {
      try {
        read = await this.read();
      } catch (error) {
        this.set({ loadProblem: problemOf(error) });
        return;
      }
    }
    this.adopt(read);
    const blocks = fromServer(read.body);
    this.savedAs(read.body);
    this.set({ loaded: true, blocks, savedAt: null });
    const kept = readBackup(this.storageKey);
    if (!kept) return;
    if (kept.edit === read.edit) {
      if (
        sameSent(kept.blocks.map(serialize), read.body) &&
        !kept.blocks.some((b) => !b.block_id)
      ) {
        writeBackup(this.storageKey, null);
        return;
      }
      this.set({
        blocks: kept.blocks,
        dirty: true,
        notice: "Brought back what you wrote here before the page closed. It’s being saved now.",
      });
      // What Iki pinned is as Iki has it now, not as this browser kept it.
      this.takeDerived(read.body);
      this.schedule(0);
      return;
    }
    // Someone saved since: settle this browser's copy against theirs.
    this.base = kept.base;
    this.state = { ...this.state, blocks: kept.blocks, edit: kept.edit };
    await this.reconcile(read, "Brought back what you wrote here before the page closed.");
  }

  /** Keeps each block of `body` by its ID: a block held here is sent as Iki has it, rather
   * than left out, which would remove it from the entry. */
  private savedAs(body: readonly ServerBlock[]): void {
    for (const block of body) if (block.block_id) this.lastSaved.set(block.block_id, block);
  }

  private async read(): Promise<Draft> {
    return unwrap(
      await iki.GET("/api/v1/notebook-entries/{ref}/draft", {
        params: { path: { ref: this.entityId } },
      }),
    );
  }

  /** Takes Iki's copy of the draft's state. `refreshed` says the write that answered with
   * it refreshes every record read itself (refreshes.ts), as a checkpoint does: the page
   * isn't told, since reading the record again here too would cancel those reads and send
   * each twice. */
  private adopt(draft: Draft, { refreshed = false }: { refreshed?: boolean } = {}): void {
    const can = draft.can ?? {};
    const changed =
      !refreshed &&
      this.state.loaded &&
      (draft.revision !== this.state.revision ||
        draft.pending !== this.state.pending ||
        draft.needs_signing_checkpoint !== this.state.signingCheckpoint ||
        JSON.stringify(can) !== JSON.stringify(this.state.can));
    this.base = draft.body;
    const correction = draft.correction;
    // Whether a change to what's written needs one is Iki's to say, at each save.
    const reasonNeeded = valueReason(entryFlags(can, correction !== null), false);
    const relocked = this.state.correction !== null && correction === null;
    this.set({
      revision: draft.revision,
      edit: draft.edit,
      pending: draft.pending,
      signingCheckpoint: draft.needs_signing_checkpoint,
      correction,
      can,
      reasonNeeded,
      // The reason given carries on till the next checkpoint (see `checkpoint`), through a
      // reload too, as Iki keeps it with the autosaves. One given for this round of
      // corrections carries on till the entry locks again.
      reason: relocked
        ? ""
        : ([this.state.reason, correction?.reason, draft.pending_reason].find(Boolean) ?? ""),
    });
    if (changed) this.onChanged();
  }

  /** What Iki set itself on a save or checkpoint, put on the blocks as they're shown: a
   * record block's pins, and a working table's (cleared by an ordinary save, set by a
   * signing checkpoint, with the record revisions it read), and at a checkpoint its
   * differences too, which the preview keeps meanwhile. After a save (`unchanged` given),
   * only blocks unchanged since it was sent take it: one changed since waits for its own. */
  private takeDerived(body: readonly ServerBlock[], unchanged?: ReadonlySet<Block>): void {
    const from = new Map<string, ServerBlock>();
    for (const block of body) if (block.block_id) from.set(block.block_id, block);
    const shown = this.state.blocks;
    const blocks = shown.map((b): Block => {
      const iki = b.block_id ? from.get(b.block_id) : undefined;
      if (iki?.kind !== b.kind || unchanged?.has(b) === false) return b;
      if (b.kind === "entity" && iki.kind === "entity") {
        const pins = {
          ...(iki.entity_revision != null ? { entity_revision: iki.entity_revision } : {}),
          ...(iki.entry_revision != null ? { entry_revision: iki.entry_revision } : {}),
          ...(iki.run_snapshot != null ? { run_snapshot: iki.run_snapshot } : {}),
        };
        if (
          b.entity_revision === pins.entity_revision &&
          b.entry_revision === pins.entry_revision &&
          b.run_snapshot === pins.run_snapshot
        ) {
          return b;
        }
        const id = b.block_id ? { block_id: b.block_id } : {};
        return { key: b.key, ...id, kind: "entity", entity_id: b.entity_id, ...pins };
      }
      if (b.kind === "working_table" && iki.kind === "working_table") {
        const rows = new Map(iki.working_table.rows.map((r) => [r.id, r]));
        const worked = b.working_table.rows.map((r) => {
          const at = rows.get(r.id);
          return rowOf(r.id, r.cells, {
            pins: at?.pins,
            differences: unchanged ? r.differences : at?.differences,
          });
        });
        const same = worked.every((r, i) => {
          const was = b.working_table.rows[i];
          return (
            JSON.stringify([r.pins ?? null, r.differences ?? null]) ===
            JSON.stringify([was?.pins ?? null, was?.differences ?? null])
          );
        });
        if (same) return b;
        return { ...b, working_table: { ...b.working_table, rows: worked } };
      }
      return b;
    });
    if (blocks.some((b, i) => b !== shown[i])) this.set({ blocks });
  }

  /** Whether a save waits for the person's reason. */
  private waitsForReason(): boolean {
    return this.state.reasonNeeded !== null && !this.state.reason.trim();
  }

  /** The person's reason for their changes to the entry: saves what's typed with it, or
   * makes the checkpoint that waited for it, and goes with each save after. */
  giveReason(reason: string): void {
    const trimmed = reason.trim();
    if (!trimmed) return;
    const refused = this.state.error?.kind === "reason" ? this.state.error.checkpoint : undefined;
    this.set({
      reason: trimmed,
      awaitingReason: false,
      error: this.state.error?.kind === "reason" ? null : this.state.error,
    });
    if (this.state.dirty) this.schedule(0);
    // Signing and submitting are the person's to begin again.
    else if (refused === "idle" || refused === "checkpoint") void this.checkpoint(refused);
  }

  /** The person put back what needed a reason: saves again without one, for Iki to say
   * whether what's left needs one. */
  putBack(): void {
    if (this.state.error?.kind !== "reason") return;
    this.set({ error: null, dirty: true });
    this.schedule(0);
  }

  /** The person changed the document: a save Iki refused is tried again with it, as the
   * change may be what puts it right. A refused reason still waits for a new one. */
  change(blocks: Block[]): void {
    if (this.disposed) return;
    const refused = this.state.error?.kind === "refused";
    this.set({
      blocks,
      dirty: true,
      notice: this.state.notice,
      checkpointProblem: null,
      ...(refused ? { error: null } : {}),
    });
    clearTimeout(this.idleTimer);
    this.queueBackup();
    if (this.state.conflict || this.stopped()) return;
    this.schedule(draftTiming.quiet);
  }

  /** Blocks that add nothing to save, such as the empty paragraph a document ends with so
   * there's somewhere to type: shown, without saying there's writing to save. */
  extend(blocks: Block[]): void {
    if (this.disposed) return;
    this.set({ blocks });
  }

  /** The units a working table's columns can take, once read: a table with units of two
   * kinds where it compares them is held rather than sent. */
  useUnits(units: ReadonlyMap<string, UnitInfo>): void {
    this.units = units;
  }

  dismissNotice(): void {
    this.set({ notice: null });
  }

  private queueBackup(): void {
    if (this.backupTimer !== undefined) return;
    this.backupTimer = setTimeout(() => {
      this.backupTimer = undefined;
      this.keepCopy();
    }, draftTiming.backup);
  }

  private keepCopy(): void {
    if (!this.state.loaded) return;
    if (!this.state.dirty && !this.state.held.length) {
      writeBackup(this.storageKey, null);
      return;
    }
    writeBackup(this.storageKey, {
      edit: this.state.edit,
      revision: this.state.revision,
      base: this.base,
      blocks: this.state.blocks,
      at: Date.now(),
    });
  }

  private schedule(delay: number): void {
    clearTimeout(this.quietTimer);
    this.quietTimer = setTimeout(() => void this.save(), delay);
    this.mostTimer ??= setTimeout(() => {
      this.mostTimer = undefined;
      void this.save();
    }, draftTiming.most);
  }

  /** Saves what's typed now, if anything is, and waits for it: true once it's in Iki. */
  async flush(): Promise<boolean> {
    if (this.inFlight) await this.inFlight;
    if (this.state.dirty) return this.save();
    return !this.state.conflict && this.state.error === null;
  }

  private save(): Promise<boolean> {
    clearTimeout(this.quietTimer);
    clearTimeout(this.mostTimer);
    this.mostTimer = undefined;
    if (this.inFlight) {
      this.again = true;
      return this.inFlight;
    }
    if (this.disposed || this.state.conflict || this.stopped()) {
      return Promise.resolve(false);
    }
    this.inFlight = this.send().finally(() => {
      this.inFlight = null;
      if (this.again && !this.disposed) {
        this.again = false;
        if (this.state.dirty) void this.save();
      }
    });
    return this.inFlight;
  }

  /** Iki refused a save, so none is sent on its own until something changes: the person's
   * writing (see `change`), Try again, or their reason. */
  private stopped(): boolean {
    const kind = this.state.error?.kind;
    return kind === "refused" || kind === "reason";
  }

  private async send(): Promise<boolean> {
    const sentBlocks = this.state.blocks;
    let ready: Awaited<ReturnType<typeof savable>>;
    try {
      ready = await savable(sentBlocks, this.lastSaved, this.units);
    } catch (error) {
      return this.failed(error);
    }
    if (this.disposed || this.state.conflict || this.stopped()) return false;
    if (this.state.blocks !== sentBlocks) {
      this.again = true;
      return false;
    }
    const { body, keys, held } = ready;
    if (sameSent(body, this.base)) {
      this.set({ dirty: false, held, error: null, awaitingReason: false });
      this.keepCopy();
      return true;
    }
    if (this.waitsForReason()) {
      // Kept in this browser until the person says why; the page asks.
      this.set({ held, awaitingReason: true });
      this.keepCopy();
      return false;
    }
    this.set({ saving: true, held });
    try {
      const receipt = unwrap(
        await iki.PUT("/api/v1/notebook-entries/{ref}/draft", {
          params: {
            query: { changes_only: true },
            path: { ref: this.entityId },
            header: ifMatch(this.state.revision),
          },
          body: { edit: this.state.edit, body, reason: this.state.reason },
        }),
      );
      const savedBody = "body" in receipt ? receipt.body : body.slice(0, receipt.block_count);
      if ("changes" in receipt) {
        for (const { index, block } of receipt.changes) savedBody[index] = block;
      }
      this.retries = 0;
      // The IDs Iki gave new blocks go on them, wherever they are in the document now.
      const ids = new Map<string, string>();
      keys.forEach((key, i) => {
        const block = savedBody[i];
        if (block?.block_id) ids.set(key, block.block_id);
      });
      this.savedAs(savedBody);
      const blocks = this.state.blocks.map((b) => {
        const id = ids.get(b.key);
        return id && b.block_id !== id ? { ...b, block_id: id } : b;
      });
      this.adopt({ ...receipt, body: savedBody });
      const sentWithIds = body.map((block, i) => {
        const id = savedBody[i]?.block_id;
        return id && id !== block.block_id ? { ...block, block_id: id } : block;
      });
      const still = this.state.blocks !== sentBlocks || !sameSent(sentWithIds, savedBody);
      this.set({ blocks, saving: false, dirty: still, savedAt: Date.now(), error: null });
      // An ordinary save leaves record blocks unpinned: the editor's copy says so too, rather
      // than keeping pins Iki no longer has.
      this.takeDerived(savedBody, new Set(sentBlocks));
      this.keepCopy();
      if (still) this.schedule(draftTiming.quiet);
      else this.idleLater();
      return !still;
    } catch (error) {
      this.set({ saving: false });
      return this.failed(error, keys);
    }
  }

  /** `keys` names the editor's block at each index of the body sent, so a refusal can say
   * which block it was. */
  private async failed(error: unknown, keys: readonly string[] = []): Promise<boolean> {
    const problem = problemOf(error);
    if (isStale(error) || problem.code === "stale_notebook_draft") {
      let current: Draft;
      try {
        current = await this.read();
      } catch (again) {
        return this.failed(again, keys);
      }
      if (current.edit === this.state.edit) {
        // Only the record moved on (renamed, say): save again from its new revision, as
        // part of this save (whoever waits for it waits for that).
        this.adopt(current);
        return this.send();
      }
      await this.reconcile(current);
      return false;
    }
    if (problem.status === 0 || problem.status >= 500 || problem.status === 429) {
      const wait = Math.min(draftTiming.retry * 2 ** this.retries, draftTiming.retryMost);
      this.retries += 1;
      this.set({
        error: {
          kind: "offline",
          message:
            problem.status === 0
              ? "Couldn’t reach Iki. Your changes are kept in this browser."
              : "Iki couldn’t save just now. Your changes are kept in this browser.",
          retryAt: Date.now() + wait,
        },
      });
      clearTimeout(this.retryTimer);
      this.retryTimer = setTimeout(() => void this.save(), wait);
      return false;
    }
    // Locked, archived, no longer theirs to edit, a block Iki won't take, or the reason.
    this.refused(problem, keys);
    return false;
  }

  private refused(
    problem: Problem,
    keys: readonly string[] = [],
    checkpoint?: CheckpointKind,
  ): void {
    const why = problem.errors?.find((e) => e.pointer === "#/reason");
    if (why) {
      // What's typed changes what the regulated flow protects, the lock was lifted or someone
      // signed since this page read the entry, or the reason won't do. What's typed and the
      // reason stay, for the person to fix; the draft is read again, for whose signature or
      // what lifted the lock.
      this.set({
        error: {
          kind: "reason",
          message: why.detail,
          causes: reasonCauses(problem),
          ...(checkpoint ? { checkpoint } : {}),
        },
      });
      this.keepCopy();
      void this.reread();
      return;
    }
    this.set({
      error: { kind: "refused", message: refusalText(problem, keys, this.state.blocks) },
    });
  }

  /** Someone else saved: merge their save with what's typed here. */
  private async reconcile(theirs: Draft, said?: string): Promise<void> {
    const base = this.base;
    let by: string[] = [];
    try {
      const page = unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/edits", {
          params: { path: { ref: this.entityId }, query: { limit: 50 } },
        }),
      );
      by = names(page.items, this.state.edit, this.me);
    } catch {
      // Who it was is a courtesy: the merge doesn't need it.
    }
    const merged = merge(base, this.state.blocks, theirs.body);
    this.savedAs(theirs.body);
    this.adopt(theirs);
    const who = by.length ? by.join(" and ") : "Someone";
    if (merged.conflicts.length) {
      this.set({
        conflict: { theirs, base, conflicts: merged.conflicts, by },
        blocks: merged.blocks,
        dirty: true,
        notice: said ?? null,
      });
      this.keepCopy();
      return;
    }
    const changed = merged.taken.length;
    this.set({
      blocks: merged.blocks,
      dirty: true,
      conflict: null,
      notice:
        (said ? `${said} ` : "") +
        (changed
          ? `${who} changed ${String(changed)} ${changed === 1 ? "block" : "blocks"} while you were writing. Their changes and yours are both in the entry now.`
          : `${who} saved this entry while you were writing. Your changes are kept.`),
    });
    this.schedule(0);
  }

  /** The person chose, for each block both changed, whose version to keep. */
  resolve(choices: ReadonlyMap<string, "mine" | "theirs">): void {
    const conflict = this.state.conflict;
    if (!conflict) return;
    const merged = merge(conflict.base, this.state.blocks, conflict.theirs.body, choices);
    if (merged.conflicts.length) {
      this.set({ conflict: { ...conflict, conflicts: merged.conflicts } });
      return;
    }
    this.set({ blocks: merged.blocks, conflict: null, dirty: true, notice: null });
    this.schedule(0);
  }

  /** Runs a change to the entry apart from its document, such as a protocol step's outcome,
   * after any other still running: each is sent over the revision the one before made, once
   * the draft has been read again, rather than one Iki would refuse as stale. */
  inTurn<T>(change: () => Promise<T>): Promise<T> {
    const next = this.changes.catch(() => undefined).then(change);
    this.changes = next;
    return next;
  }

  /** The entry changed apart from its document, as when a protocol step's outcome is
   * recorded or a value is set: reads its draft again, so the next save is made over the
   * revision that made. Someone else's writing since is merged as any is. */
  async refresh(): Promise<void> {
    if (this.inFlight) await this.inFlight;
    let current: Draft;
    try {
      current = await this.read();
    } catch {
      // The next save finds out, as any stale save does.
      return;
    }
    if (current.edit === this.state.edit) this.adopt(current);
    else await this.reconcile(current);
  }

  /** Reads what the entry needs again, after Iki refused a save for its reason: the draft
   * itself is settled at the next save, as any is. */
  private async reread(): Promise<void> {
    try {
      const current = await this.read();
      if (current.edit === this.state.edit && !this.disposed) this.adopt(current);
    } catch {
      // What the page says already stands.
    }
  }

  /** Tries again after Iki refused a save, once whatever stopped it has changed. A refused
   * reason isn't tried again: `giveReason` sends the next. */
  retry(): void {
    if (this.state.error?.kind === "reason") return;
    this.retries = 0;
    this.set({ error: null });
    void this.save();
  }

  private idleLater(): void {
    clearTimeout(this.idleTimer);
    if (!this.state.pending) return;
    this.idleTimer = setTimeout(() => {
      if (!this.state.dirty && this.state.pending && !this.state.conflict)
        void this.checkpoint("idle");
    }, draftTiming.idle);
  }

  /** Saves what's typed, then makes the saved draft a numbered revision. True once it is. */
  async checkpoint(kind: CheckpointKind = "checkpoint"): Promise<boolean> {
    if (this.state.checkpointing) return false;
    this.set({ checkpointing: true });
    try {
      if (!(await this.flush())) return false;
      // With nothing pending, a signing checkpoint still pins what Iki says needs it.
      const pins = (kind === "sign" || kind === "submit") && this.state.signingCheckpoint;
      if (!this.state.pending && !pins) return true;
      const keysById = new Map(this.state.blocks.map((block) => [block.block_id, block.key]));
      const keys = this.base.map((block) => keysById.get(block.block_id ?? undefined) ?? "");
      for (let tries = 0; tries < 3; tries++) {
        try {
          const saved = unwrap(
            await iki.POST("/api/v1/notebook-entries/{ref}/checkpoints", {
              params: {
                path: { ref: this.entityId },
                header: ifMatch(this.state.revision),
              },
              body: { edit: this.state.edit, kind, reason: this.state.reason },
            }),
          );
          this.adopt(saved, { refreshed: true });
          this.takeDerived(saved.body);
          // The reason went with this checkpoint: the next change that needs one asks afresh.
          this.set({
            checkpointProblem: null,
            ...(this.state.correction ? {} : { reason: "" }),
          });
          clearTimeout(this.idleTimer);
          return true;
        } catch (error) {
          const problem = problemOf(error);
          if (!isStale(error) && problem.code !== "stale_notebook_draft") {
            if (inWorkingBlocks(problem)) {
              // Something to put right in a block, not a stop to saving: say where.
              this.set({
                checkpointProblem: {
                  message: problem.detail,
                  errors: problem.errors ?? [],
                  keys,
                },
              });
              return false;
            }
            this.refused(problem, keys, kind);
            return false;
          }
          const current = await this.read();
          if (current.edit !== this.state.edit) {
            await this.reconcile(current);
            return false;
          }
          this.adopt(current);
        }
      }
      return false;
    } finally {
      this.set({ checkpointing: false });
    }
  }
}

/** Why Iki refused a save, in words for the person writing: which block, if it was one,
 * and what's wrong with it. Iki's API can describe a value by the schema it doesn't fit,
 * in words meant for whoever wrote a client, not for the person: those aren't shown. */
export function refusalText(
  problem: Problem,
  keys: readonly string[],
  blocks: readonly Block[],
): string {
  const first = problem.errors?.[0];
  const detail = first?.detail ?? problem.detail;
  const technical = /schema|required property|is not of type|additional properties/i.test(detail);
  const at = /^#\/(?:values\/)?body\/(\d+)(?:\/|$)/.exec(first?.pointer ?? "");
  const key = at ? keys[Number(at[1])] : undefined;
  const block = key ? blocks.find((b) => b.key === key) : undefined;
  if (!block) return technical ? "Something in this entry isn’t complete yet." : detail;
  const label = blockKindLabel(block.kind);
  return technical
    ? `Something in a ${label} block isn’t complete yet.`
    : `${label} block: ${detail}`;
}

/** Whether a refused checkpoint's problems are all in working tables and named values. */
function inWorkingBlocks(problem: Problem): boolean {
  const errors = problem.errors ?? [];
  return (
    problem.status === 422 &&
    errors.length > 0 &&
    errors.every((e) => /\/body\/\d+\/working_(table|values)\//.test(e.pointer ?? ""))
  );
}

/** The draft of an entry, as this person edits it. */
export function useDraft(
  entityId: string,
  me: string,
  onChanged?: () => void,
): { draft: DraftSnapshot; controller: DraftController } {
  const [controller] = useState(() => new DraftController(entityId, me, onChanged));
  useEffect(() => {
    const generation = controller.start();
    const hide = () => {
      if (document.visibilityState === "hidden") void controller.flush();
    };
    document.addEventListener("visibilitychange", hide);
    return () => {
      document.removeEventListener("visibilitychange", hide);
      controller.stop(generation);
    };
  }, [controller]);
  useEffect(() => registerDraft(entityId, controller), [entityId, controller]);
  const draft = useSyncExternalStore(controller.subscribe, controller.getSnapshot);
  return { draft, controller };
}
