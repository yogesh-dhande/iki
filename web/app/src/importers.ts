/**
 * Importers (ADR 0052): the actions that read a file and register records of a type, found
 * from what each declares, so a new record's form can run one in place, and each record it
 * makes keeps its origin (the file, the record in it, its checksum), as a run of the action
 * from Runs would. Nothing here knows any plugin: an importer of a type is an action that
 * - takes no records as inputs, so the file is all it reads;
 * - has exactly one required file param, and every other param optional or with a default;
 * - creates records of the type, or of one of its subtypes.
 * An action whose first declared creation is the type (a DNA sequence import, for DNA
 * sequences) is the type's own importer; one that makes the type only beside others (the
 * same import, for the primers a SnapGene file holds) is offered only where the type has
 * none of its own.
 */

import type { Project } from "./api";
import type { Entity, EntityType, FieldDef } from "./entities";
import { emptyDraft, isBlank, toDraft, type Draft } from "./entity-values";
import type { Action, Run } from "./runs";

export type Param = Action["params"][number];
export type Effect = Run["effects"][number];

/** Whether records of `made` are records of one of `wanted`: the same type, or a subtype. */
export function makes(types: EntityType[], made: string, wanted: readonly string[]): boolean {
  return wanted.some(
    (w) => w === made || (types.find((t) => t.name === w)?.subtypes.includes(made) ?? false),
  );
}

/** The file an importer reads: its one required file param, if it has exactly one and
 * nothing else it needs is left without a value. */
export function fileParam(action: Action): Param | undefined {
  const files = action.params.filter((p) => p.type === "file" && p.required);
  if (files.length !== 1) return undefined;
  const needed = action.params.filter(
    (p) => p.required && p.type !== "file" && (p.default === null || p.default === undefined),
  );
  return needed.length ? undefined : files[0];
}

/** The actions that import records of one of `wanted` from a file: its own importers, or,
 * where it has none, those that make it beside others. By label. */
export function importersOf(
  actions: readonly Action[],
  types: EntityType[],
  wanted: readonly string[],
): Action[] {
  const found = actions.filter(
    (a) =>
      a.inputs.length === 0 &&
      fileParam(a) !== undefined &&
      a.creates.some((c) => makes(types, c.type, wanted)),
  );
  const own = found.filter((a) => {
    const first = a.creates[0];
    return first !== undefined && makes(types, first.type, wanted);
  });
  return (own.length ? own : found).sort((a, b) =>
    (a.label || a.name).localeCompare(b.label || b.name),
  );
}

/** Why the person can't run `action` in `project`, as the new-run page says it; null when
 * they can. */
export function cantRun(action: Action, project: Project): string | null {
  if (project.archived) return `${project.name} is archived, so nothing new can run in it.`;
  if (!action.available) {
    return action.unavailable_reason ?? "It can’t run on this deployment.";
  }
  if (!project.can.run.includes(action.tier)) {
    return `It needs the ${action.needs} role in ${project.name}.`;
  }
  return null;
}

/** What a run created or found already of `wanted`, as its answer lists them: what it
 * updated isn't what it imported. */
export function imported(run: Run, types: EntityType[], wanted: readonly string[]): Effect[] {
  return run.effects.filter((e) => e.kind !== "updated" && makes(types, e.type, wanted));
}

/** Whether two fields hold the same kind of value: the same type, unit, choices and
 * targets, so one's value is the other's as it is. */
function sameShape(a: FieldDef, b: FieldDef): boolean {
  const key = (f: FieldDef) =>
    JSON.stringify([f.type, f.items, f.unit, [...f.values].sort(), [...f.to].sort()]);
  return key(a) === key(b);
}

/**
 * A new record's drafts once `picked` (a record of another type, such as an imported DNA
 * sequence) is chosen for its `field`: that field names it, and each of its other fields
 * that's still blank, and that `picked` has a value for under the same name and of the
 * same kind (a plasmid's name and description, from its sequence's), takes that value.
 * Returns the drafts and the labels of the fields it filled.
 */
export function filledFrom(
  type: EntityType,
  fields: readonly FieldDef[],
  drafts: Record<string, Draft>,
  field: FieldDef,
  picked: Entity,
  pickedType: EntityType | undefined,
): { drafts: Record<string, Draft>; filled: string[] } {
  const next: Record<string, Draft> = {
    ...drafts,
    [field.name]: { id: picked.id, hrid: picked.hrid, title: picked.title },
  };
  const filled: string[] = [];
  for (const f of fields) {
    if (f.name === field.name || type.identity.includes(f.name)) continue;
    if (!isBlank(f, drafts[f.name] ?? emptyDraft(f))) continue;
    const theirs = pickedType?.fields.find((t) => t.name === f.name);
    const value = picked.values[f.name];
    if (!theirs || !sameShape(f, theirs) || value === null || value === undefined) continue;
    const draft = toDraft(f, value, picked, picked.values);
    if (isBlank(f, draft)) continue;
    next[f.name] = draft;
    filled.push(f.label);
  }
  return { drafts: next, filled };
}
