/**
 * What an entity search's address and words say (ADR 0037, ADR 0122): its conditions as the
 * API takes them, read from the page's address or the search box's words. Kept apart from the
 * grid's filters (`filters.ts`), with their inputs, as the app reads addresses before it loads
 * the grid's code.
 */

/** A condition, as the API and the address hold it. */
export interface Filter {
  field: string;
  op: string;
  value: unknown;
}

/** Whoever searches (ADR 0117, ADR 0122). */
export const ME = "{{ me }}";

export const MAX_FILTERS = 20;

/** What rules caught (ADR 0135), as fields to filter on: needs review, and breaks. The API
 * also takes `review_required` for the first, but on a type with a field of that name it
 * means the field (ADR 0389), so the app asks by `held`, which always means rule reviews. */
export const HELD_FIELD = "held";

/** The words for a rule review: `needs:review`, and `needs:review:<rule>` for one rule. */
const NEEDS_REVIEW = "review";
export const BREAKS_FIELD = "breaks";

/** What the search box's words say of people (ADR 0122), as conditions: `assigned:me`,
 * `assigned:none`, `assigned:@ana@example.com`, `needs:reassigning`, and a field naming
 * people, such as `reviewer:me` or `reviewer:@ana@example.com`; of lineage (ADR 0123):
 * `downstream:TUB-000001` (what was derived from it) and `upstream:RES-000004` (what it
 * was derived from); and of what rules caught (ADR 0135): `needs:review` and `is:breaking`,
 * by any rule, and `needs:review:purity_in_specification` and `breaks:expires_after_made`,
 * by one. `is:held` and `held:<rule>`, the earlier words for a rule review, still work.
 * The rest is text. */
export function searchWords(q: string): { text: string; conditions: Filter[] } {
  const conditions: Filter[] = [];
  const rest: string[] = [];
  // A list of rows' fields (ADR 0137), `components.part:PRT-000001`: one row with every
  // value the words give for that list.
  const rows = new Map<string, Record<string, string>>();
  for (const word of q.split(/\s+/).filter(Boolean)) {
    const inRow = /^([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*):(.+)$/i.exec(word);
    if (inRow?.[1] && inRow[2] && inRow[3]) {
      const list = inRow[1].toLowerCase();
      const row = rows.get(list) ?? {};
      if (!rows.has(list)) {
        rows.set(list, row);
        conditions.push({ field: list, op: "has", value: row });
      }
      row[inRow[2].toLowerCase()] = inRow[3];
      continue;
    }
    const match = /^([a-z_][a-z0-9_]*):(.+)$/i.exec(word);
    const name = match?.[1]?.toLowerCase();
    const said = match?.[2] ?? "";
    if ((name === "downstream" || name === "upstream") && said) {
      conditions.push({ field: name, op: "of", value: said });
    } else if (name === "is" && said.toLowerCase() === "held") {
      conditions.push({ field: HELD_FIELD, op: "is_set", value: true });
    } else if (name === "is" && said.toLowerCase() === "breaking") {
      conditions.push({ field: BREAKS_FIELD, op: "is_set", value: true });
    } else if ((name === HELD_FIELD || name === BREAKS_FIELD) && said) {
      // A rule by its name, as its type lists it: an extension's has its plugin before it.
      conditions.push({ field: name, op: "eq", value: said });
    } else if (name === "needs" && said.toLowerCase() === NEEDS_REVIEW) {
      conditions.push({ field: HELD_FIELD, op: "is_set", value: true });
    } else if (name === "needs" && said.toLowerCase().startsWith(`${NEEDS_REVIEW}:`)) {
      const rule = said.slice(NEEDS_REVIEW.length + 1);
      if (rule) conditions.push({ field: HELD_FIELD, op: "eq", value: rule });
      else rest.push(word);
    } else if (name === "needs" && said.toLowerCase() === "reassigning") {
      conditions.push({ field: "needs_reassigning", op: "eq", value: true });
    } else if (name === "assigned" && said.toLowerCase() === "none") {
      conditions.push({ field: "assigned", op: "is_set", value: false });
    } else if (name && (said.toLowerCase() === "me" || said.toLowerCase() === "@me")) {
      conditions.push({ field: name, op: "eq", value: ME });
    } else if (name && said.startsWith("@") && said.length > 1) {
      conditions.push({ field: name, op: "eq", value: said.slice(1) });
    } else {
      rest.push(word);
    }
  }
  return { text: rest.join(" "), conditions };
}

/** The words `searchWords` reads as these conditions, or null if some have none: each word
 * read again gives the same condition, so the words say just what the conditions do. */
export function wordsOf(conditions: unknown[]): string[] | null {
  const words: string[] = [];
  for (const c of conditions) {
    if (typeof c !== "object" || c === null || !("field" in c) || !("op" in c)) return null;
    const { field, op, value } = c as Filter;
    if (op === "of") words.push(`${field}:${String(value)}`);
    else if (op === "is_set" && value === true && field === HELD_FIELD)
      words.push(`needs:${NEEDS_REVIEW}`);
    else if (op === "is_set" && value === true && field === BREAKS_FIELD) words.push("is:breaking");
    else if (op === "is_set" && value === false && field === "assigned")
      words.push("assigned:none");
    else if (op === "eq" && value === true && field === "needs_reassigning")
      words.push("needs:reassigning");
    else if (op === "eq" && value === ME) words.push(`${field}:me`);
    else if (op === "eq" && field === HELD_FIELD)
      words.push(`needs:${NEEDS_REVIEW}:${String(value)}`);
    else if (op === "eq" && field === BREAKS_FIELD) words.push(`${field}:${String(value)}`);
    else if (op === "eq") words.push(`${field}:@${String(value)}`);
    else if (op === "has" && typeof value === "object" && value !== null && !Array.isArray(value))
      words.push(...Object.entries(value).map(([k, v]) => `${field}.${k}:${String(v)}`));
    else return null;
  }
  const again = searchWords(words.join(" "));
  return !again.text && sameJson(again.conditions, conditions) ? words : null;
}

/** Whether two JSON values say the same thing: arrays in order, objects whatever the order
 * of their keys, which a database needn't keep (PostgreSQL's jsonb sorts them). */
export function sameJson(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) || Array.isArray(b)) {
    return (
      Array.isArray(a) &&
      Array.isArray(b) &&
      a.length === b.length &&
      a.every((item, i) => sameJson(item, b[i]))
    );
  }
  if (typeof a === "object" && a !== null && typeof b === "object" && b !== null) {
    const keys = Object.keys(a);
    const theirs = b as Record<string, unknown>;
    return (
      keys.length === Object.keys(b).length &&
      keys.every((k) => k in theirs && sameJson((a as Record<string, unknown>)[k], theirs[k]))
    );
  }
  return a === b;
}

/** The address's `filters`, if it holds them. */
export function validateFilters(value: unknown): Filter[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const out = value
    .filter(
      (f): f is Filter =>
        typeof f === "object" &&
        f !== null &&
        typeof (f as Filter).field === "string" &&
        typeof (f as Filter).op === "string" &&
        "value" in f,
    )
    .slice(0, MAX_FILTERS)
    .map(({ field, op, value: v }) => ({ field, op, value: v }));
  return out.length ? out : undefined;
}
