/**
 * Plugins' rules in forms (ADR 0127): a type's `check` rules, evaluated with iki-wasm as
 * the server will evaluate them at the save, so a form says what a save would break as
 * it's typed. The server checks every rule again, and those this can't (one reading what
 * a reference refers to, or the database's `unique` and `no_overlap`), so its answer is
 * the last word.
 */

import { isApiError, type Schemas } from "@ikisci/sdk";
import { useEffect, useState } from "react";

import { expressionRenderer } from "./apps";
import type { EntityType, FieldDef } from "./entities";

export type Rule = Schemas["RuleOut"];

/** A rule the values break, and what to tell whoever's typing. */
export interface RuleBreak {
  rule: string;
  label: string;
  message: string;
  /** It holds the record for review, rather than refuse the save: a reason saves it. */
  hold: boolean;
  fields: string[];
}

type Outcome = { value: boolean } | { text: string } | { error: string; empty?: boolean };

/** How long typing pauses before the rules are checked, in milliseconds. */
export const SETTLE_MS = 250;

/** Whether a form can check a rule: a `check` reading only the record's own values. */
export function checkable(type: EntityType, rule: Rule): boolean {
  if (rule.kind !== "check" || !rule.check || !type.rule_variables) return false;
  const fields = new Map(type.fields.map((f) => [f.name, f]));
  return rule.reads.every((name) => {
    const f = fields.get(name);
    return f !== undefined && !refers(f);
  });
}

function refers(f: FieldDef): boolean {
  return f.type === "ref" || (f.type === "list" && f.items === "ref");
}

/** A value as a rule reads it: dates as midnight UTC, as the server gives them. Undefined
 * when the form can't say, such as a quantity typed in another unit: the server converts. */
function readable(f: FieldDef, value: unknown): unknown {
  if (value === null || value === undefined) return null;
  return item(f.type === "list" ? (f.items ?? "") : f.type, value);
}

function item(kind: string, value: unknown): unknown {
  if (kind === "date" && typeof value === "string") return `${value}T00:00:00Z`;
  if (kind === "quantity" && typeof value !== "number") return undefined;
  if (Array.isArray(value)) {
    const items = value.map((v) => item(kind, v));
    return items.includes(undefined) ? undefined : items;
  }
  return value;
}

function now(): { now: string; today: string } {
  const moment = new Date();
  const day = new Date(
    Date.UTC(moment.getUTCFullYear(), moment.getUTCMonth(), moment.getUTCDate()),
  );
  return {
    now: moment.toISOString().replace(/\.\d+Z$/, "Z"),
    today: day.toISOString().replace(/\.\d+Z$/, "Z"),
  };
}

/** The rules a record with these values breaks, of those the form can check. An edit
 * names what it ``changed``: only rules reading one of those are checked, as the server
 * checks them. */
export async function breaks(
  type: EntityType,
  values: Record<string, unknown>,
  changed: Set<string> | null = null,
): Promise<RuleBreak[]> {
  const fields = new Map(type.fields.map((f) => [f.name, f]));
  // Every field, as the server gives a record: null where it's empty, or not read here.
  const record: Record<string, unknown> = { id: "", hrid: "" };
  for (const f of type.fields) record[f.name] = null;
  const rules: Rule[] = [];
  for (const rule of type.rules ?? []) {
    if (!checkable(type, rule)) continue;
    if (changed && rule.reads.length && !rule.reads.some((n) => changed.has(n))) continue;
    let known = true;
    for (const name of rule.reads) {
      const f = fields.get(name);
      const value = f ? readable(f, values[name]) : undefined;
      if (value === undefined) known = false;
      else record[name] = value;
    }
    if (known) rules.push(rule);
  }
  if (!rules.length) return [];
  const expressions: { source: string; kind: "condition" | "message" }[] = [];
  const at: { rule: Rule; check: number; when: number | null; message: number }[] = [];
  for (const rule of rules) {
    const check = expressions.push({ source: rule.check ?? "", kind: "condition" }) - 1;
    const when = rule.when ? expressions.push({ source: rule.when, kind: "condition" }) - 1 : null;
    const message = expressions.push({ source: rule.message, kind: "message" }) - 1;
    at.push({ rule, check, when, message });
  }
  const request = JSON.stringify({
    variables: type.rule_variables,
    expressions,
    contexts: [{ record, ...now() }],
  });
  const results = (await expressionRenderer().rules(request)) as Outcome[][];
  const outcomes = results[0] ?? [];
  const found: RuleBreak[] = [];
  for (const { rule, check, when, message } of at) {
    if (when !== null) {
      const w = outcomes[when];
      // Doesn't apply, or can't be worked out here: the server says.
      if (!w || "error" in w || ("value" in w && !w.value)) continue;
    }
    const c = outcomes[check];
    if (!c || "error" in c || !("value" in c) || c.value) continue;
    const m = outcomes[message];
    found.push({
      rule: rule.name,
      label: rule.label,
      message: m && "text" in m ? m.text : `It breaks “${rule.label}”.`,
      hold: rule.review_required !== null && rule.review_required !== undefined,
      fields: rule.fields.length ? rule.fields : rule.reads,
    });
  }
  return found;
}

/** The rules the values break, checked once typing settles. Empty while there's nothing
 * to check, or if the module can't load: the server checks at the save. */
export function useRuleBreaks(
  type: EntityType,
  values: Record<string, unknown>,
  changed: Set<string> | null = null,
): RuleBreak[] {
  const [found, setFound] = useState<RuleBreak[]>([]);
  const key = JSON.stringify([values, changed ? [...changed].sort() : null]);
  const has = (type.rules ?? []).some((r) => checkable(type, r));
  useEffect(() => {
    if (!has) return;
    let current = true;
    const timer = setTimeout(() => {
      breaks(type, values, changed).then(
        (result) => {
          if (current) setFound(result);
        },
        () => {
          if (current) setFound([]);
        },
      );
    }, SETTLE_MS);
    return () => {
      current = false;
      clearTimeout(timer);
    };
    // `key` stands for values and changed, which are new objects each render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, has, type]);
  return has ? found : [];
}

/** The fields a rule that a record with them all empty breaks (`needs_a_value`) reads and
 * points at, such as a sample's record and run, of which it's given one: none is marked
 * optional, though each may be left empty when another is given. */
export function neededFields(type: EntityType): Set<string> {
  const out = new Set<string>();
  for (const rule of type.rules ?? []) {
    if (!rule.needs_a_value) continue;
    for (const name of rule.fields) if (rule.reads.includes(name)) out.add(name);
  }
  return out;
}

/**
 * What a form says, before anything is typed, of the rules a record with their fields all
 * empty breaks: each rule's message, once, under the first of its fields the form shows.
 * A rule the form checks as it's typed says what it breaks then, so only those it can't
 * check are said here, and only those whose message reads no values. An edit says them
 * only while their fields are all empty.
 */
export function neededNotes(
  type: EntityType,
  shown: readonly string[],
  blank: (name: string) => boolean,
  editing: boolean,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const rule of type.rules ?? []) {
    if (!rule.needs_a_value || checkable(type, rule) || rule.message.includes("{{")) continue;
    const named = shown.filter((name) => rule.fields.includes(name));
    const first = named[0];
    if (first === undefined || (editing && !named.every(blank))) continue;
    out[first] = out[first] ? `${out[first]} ${rule.message}` : rule.message;
  }
  return out;
}

/** Each field's first rule message, by `values/<name>` as the API points. */
export function breakErrors(found: RuleBreak[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const b of found) {
    for (const name of b.fields) {
      out[`values/${name}`] ??= b.message;
    }
  }
  return out;
}

/** The rules Iki said hold values the form couldn't check (`hold_reason_required`), such as
 * one reading what a reference names, as the form says the rules it checks. */
export function heldBy(type: EntityType, error: unknown): RuleBreak[] {
  if (!isApiError(error, "hold_reason_required")) return [];
  const labels = new Map((type.rules ?? []).map((r) => [r.name, r.label]));
  return error.problem.errors
    .filter((e) => e.hold && e.rule)
    .map((e) => {
      const rule = e.rule ?? "";
      const field = e.pointer?.match(/^#\/values\/([^/]+)/)?.[1];
      return {
        rule,
        label: labels.get(rule) ?? "",
        message: e.detail,
        hold: true,
        fields: field ? [field] : [],
      };
    });
}

/**
 * What a form says a save breaks: the rules it checks as it's typed, and those Iki held the
 * values it was last sent for. Iki's answer stands for exactly the values it was given: a
 * reason typed for them is sent only with them, so a change asks Iki again (ADR 0127).
 * `sent` is what a save would send now; `answered` takes a save's error, with what it sent.
 */
export function useHeldBreaks(
  type: EntityType,
  found: RuleBreak[],
  sent: unknown,
): {
  found: RuleBreak[];
  /** Some of `found` are Iki's, for the values as they are. */
  fromIki: boolean;
  answered: (error: unknown, sent: unknown) => void;
} {
  const [held, setHeld] = useState<{ sent: string; breaks: RuleBreak[] } | null>(null);
  const now = JSON.stringify(sent);
  const extra = held?.sent === now ? held.breaks : [];
  const seen = new Set(found.map((b) => b.rule));
  return {
    found: [...found, ...extra.filter((b) => !seen.has(b.rule))],
    fromIki: extra.length > 0,
    answered: (error, values) => {
      const breaks = heldBy(type, error);
      if (breaks.length) setHeld({ sent: JSON.stringify(values), breaks });
    },
  };
}
