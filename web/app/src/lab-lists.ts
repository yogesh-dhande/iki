/**
 * Lab lists (ADR 0270): the dropdowns a lab curates itself, such as its purification
 * methods. A list's options are its registry's: every project in the registry picks from
 * the same ones, in the list's order. A field that uses one is a reference to the list's
 * type, which a form shows as a dropdown of the active options; a record that names an
 * option archived or superseded since keeps it, and says so.
 *
 * Its registry's registrars and the list's curators add, relabel, reorder, archive and
 * supersede options, each with a reason. Org Admins appoint the curators, a list at a time:
 * a registry role (ADR 0292), as a registrar's is.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions, useQueries, useQuery } from "@tanstack/react-query";

import { everyPage, iki } from "./api";
import { ENTITIES, type EntityType, type FieldDef } from "./entities";
import { exactFirst } from "./exact-first";
import { registriesQuery } from "./registries";

export type LabList = Schemas["ListOut"];
export type ListOption = Schemas["OptionOut"];
export type RegistryRole = Schemas["RegistryRoleOut"];

/** Whose lists: a project's, which its records pick from, or a registry's, as its
 * curators and Org Admins read them. */
export type ListScope = { project: string } | { registry: string };

/** Under ENTITIES: a record's change changes how often an option is used, and an option's
 * change changes how records read. */
export const LAB_LISTS = [...ENTITIES, "lab-lists"] as const;

/** More options than this, and a dropdown is searched as people type, rather than
 * scrolled: as Benchling's dropdowns and GitHub's pickers do once a list is long. */
export const LONG_LIST = 15;

/** The most of a list's matches a picker shows at once, and asks the API for: as GitHub's
 * pickers show their first matches, and Slack's menus load theirs from the server once a
 * list is longer than a menu holds. A list may have thousands of options, and nobody
 * scrolls through them; they type a few letters of the one they want. A list this short
 * or shorter comes whole in the first answer, and is narrowed in the browser. */
export const SHOWN_MATCHES = 50;

/** What a picker says when more match than it shows. */
export function narrowText(shown: number): string {
  return `Showing the first ${shown.toLocaleString()}. Type to narrow them.`;
}

/** The built-in fields every option has (ADR 0270), before its list's own. */
export const OPTION_FIELDS = ["code", "label", "description", "position"] as const;

function query(scope: ListScope): { project: string } | { registry: string } {
  return "project" in scope ? { project: scope.project } : { registry: scope.registry };
}

function scopeKey(scope: ListScope): string {
  return "project" in scope ? `project:${scope.project}` : `registry:${scope.registry}`;
}

/** The lab list a reference field picks from: its only target, if that's a list. */
export function listOf(field: FieldDef, types: readonly EntityType[]): EntityType | undefined {
  if (field.type !== "ref" || field.to.length !== 1) return undefined;
  const found = types.find((t) => t.name === field.to[0]);
  return found?.lab_list ? found : undefined;
}

/** A list field's item, or the field itself: what `listOf` asks of a list of references. */
export function listOfItems(field: FieldDef, types: readonly EntityType[]): EntityType | undefined {
  if (field.type === "list" && field.items === "ref") {
    return listOf({ ...field, type: "ref" }, types);
  }
  return listOf(field, types);
}

/** One list, in a registry: its registry, how many options it offers, whether the reader
 * curates it, whether its plugin is detached. */
export function labListQuery(name: string, scope: ListScope) {
  return queryOptions({
    queryKey: [...LAB_LISTS, "list", name, scopeKey(scope)],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/lists/{name}", {
          params: { path: { name }, query: query(scope) },
          signal,
        }),
      ),
  });
}

/** A list's first options that match what's typed, in its order, and whether more do. */
export interface OptionMatches {
  items: ListOption[];
  more: boolean;
}

/**
 * The first of a list's options (SHOWN_MATCHES) whose label or code has `typed` in it, in
 * its order, found by the API: the active ones a dropdown offers, or with `every`,
 * archived and superseded ones too, as records may still name them. With nothing typed,
 * its first options; when those are all of them (`more` false), a picker narrows them as
 * people type without asking again. A list may have 10,000 options (LIST_MAX_OPTIONS),
 * and no picker reads them all.
 */
export function optionMatchesQuery(name: string, scope: ListScope, typed: string, every = false) {
  return queryOptions({
    queryKey: [...LAB_LISTS, "options", name, scopeKey(scope), every, "matching", typed.trim()],
    queryFn: ({ signal }) => fetchOptionMatches(name, scope, typed, every, signal),
    staleTime: 30_000,
  });
}

/** What {@link optionMatchesQuery} asks the API, for a query of several registries'. */
export async function fetchOptionMatches(
  name: string,
  scope: ListScope,
  typed: string,
  every: boolean,
  signal?: AbortSignal,
): Promise<OptionMatches> {
  const q = typed.trim();
  const found = unwrap(
    await iki.GET("/api/v1/lists/{name}/options", {
      params: {
        path: { name },
        query: { ...query(scope), archived: every, limit: SHOWN_MATCHES, ...(q ? { q } : {}) },
      },
      ...(signal ? { signal } : {}),
    }),
  );
  return { items: found.items, more: Boolean(found.next_cursor) };
}

/**
 * The active option whose label or code is `text`, in any case, found by the API wherever
 * it is in the list: what a sheet's cell names when it's opened on text alone. A search
 * for the text (optionMatchesQuery) gives the first options with it in their labels,
 * which in a long list may all come before it. A list names each option once by its
 * label or code, so there's one at most; null, for none.
 */
export function exactOptionQuery(name: string, scope: ListScope, text: string) {
  const exact = text.trim();
  return queryOptions({
    queryKey: [...LAB_LISTS, "options", name, scopeKey(scope), "exact", exact.toLocaleLowerCase()],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/lists/{name}/options", {
          params: { path: { name }, query: { ...query(scope), exact, limit: 1 } },
          signal,
        }),
      ).items[0] ?? null,
    enabled: exact !== "",
    staleTime: 30_000,
  });
}

/** The most options one request names (the API's page). */
const NAMED_PER_REQUEST = 100;

/**
 * A list's options by ID, as records' references hold them, or by HRID, as a filter's
 * address names them, whatever's become of them since: so they read by their labels
 * without the list being read.
 */
export function namedOptionsQuery(
  name: string,
  scope: ListScope,
  by: "id" | "hrid",
  named: readonly string[],
) {
  const wanted = [...new Set(named)].sort();
  return queryOptions({
    queryKey: [...LAB_LISTS, "options", name, scopeKey(scope), "named", by, wanted],
    queryFn: async ({ signal }) => {
      const chunks = [];
      for (let at = 0; at < wanted.length; at += NAMED_PER_REQUEST) {
        chunks.push(wanted.slice(at, at + NAMED_PER_REQUEST));
      }
      const pages = await Promise.all(
        chunks.map(async (chunk) =>
          unwrap(
            await iki.GET("/api/v1/lists/{name}/options", {
              params: {
                path: { name },
                query: {
                  ...query(scope),
                  ...(by === "id" ? { id: chunk } : { hrid: chunk }),
                  limit: NAMED_PER_REQUEST,
                },
              },
              signal,
            }),
          ),
        ),
      );
      return pages.flatMap((p) => p.items);
    },
    enabled: wanted.length > 0,
    staleTime: 30_000,
  });
}

/** How many of a list's options its page shows at once, and asks the API for. */
export const OPTIONS_PER_PAGE = 100;

/**
 * A page of a list's options (OPTIONS_PER_PAGE), in its order, as the list's own page reads
 * them: the active ones, or with `every` archived and superseded ones too; only those
 * whose label or code has `typed` in it; from `cursor`, the page before's `next_cursor`.
 */
export function optionsPageQuery(
  name: string,
  scope: ListScope,
  { every, typed, cursor }: { every: boolean; typed: string; cursor: string | undefined },
) {
  const q = typed.trim();
  return queryOptions({
    queryKey: [...LAB_LISTS, "options", name, scopeKey(scope), "page", every, q, cursor ?? ""],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/lists/{name}/options", {
          params: {
            path: { name },
            query: {
              ...query(scope),
              archived: every,
              limit: OPTIONS_PER_PAGE,
              ...(q ? { q } : {}),
              ...(cursor ? { cursor } : {}),
            },
          },
          signal,
        }),
      ),
    staleTime: 30_000,
  });
}

/** One of a list's options, by its code, whatever's become of it: the one a record's link
 * to the list names (`#option-sec`), or one being changed, as it is now. */
export function optionQuery(name: string, scope: ListScope, code: string) {
  return queryOptions({
    queryKey: [...LAB_LISTS, "options", name, scopeKey(scope), "code", code],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/lists/{name}/options/{code}", {
          params: { path: { name, code }, query: query(scope) },
          signal,
        }),
      ),
    enabled: code !== "",
    staleTime: 30_000,
  });
}

/**
 * Every one of a list's options, archived and superseded ones too, in its order: for its
 * curators' reordering, as an order names every option, and the revision of each it was
 * made from. A list has 10,000 options at most (LIST_MAX_OPTIONS), so it's read only when
 * a curator opens Reorder. Nothing else reads a list whole: its page reads a page of it at
 * a time (optionsPageQuery), pickers ask for what's typed (optionMatchesQuery), and
 * records' options are read by ID (namedOptionsQuery).
 */
export function wholeListQuery(name: string, scope: ListScope) {
  return queryOptions({
    queryKey: [...LAB_LISTS, "options", name, scopeKey(scope), "whole"],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/lists/{name}/options", {
            params: { path: { name }, query: { ...query(scope), archived: true, ...page } },
            signal,
          }),
        ),
      ),
    staleTime: 30_000,
  });
}

/** A list's own curators in a registry, every page of them: a registry role (ADR 0292).
 * Its registrars curate every list besides. */
export function curatorsQuery(registryId: string, list: string) {
  return queryOptions({
    queryKey: [...LAB_LISTS, "curators", registryId, list],
    queryFn: async ({ signal }) => {
      const found: RegistryRole[] = [];
      let cursor: string | undefined;
      do {
        const page = unwrap(
          await iki.GET("/api/v1/registries/{registry_id}/roles", {
            params: {
              path: { registry_id: registryId },
              query: { role: "list_curator", list, limit: 100, ...(cursor ? { cursor } : {}) },
            },
            signal,
          }),
        );
        found.push(...page.items);
        cursor = page.next_cursor ?? undefined;
      } while (cursor);
      return found;
    },
  });
}

/** Whether an option is offered: not archived, nor superseded. */
export function isActive(option: Pick<ListOption, "archived" | "superseded_by">): boolean {
  return !option.archived && !option.superseded_by;
}

/** What's become of an option no dropdown offers: superseded (by which), or archived. */
export function retiredOf(option: ListOption): "superseded" | "archived" | undefined {
  return option.superseded_by ? "superseded" : option.archived ? "archived" : undefined;
}

/** An option as people read it: its label, and what's become of it if it isn't offered
 * any more. "Dialysis (archived)", "Protien G (superseded)". */
export function optionText(
  label: string,
  retired: "superseded" | "archived" | undefined | null,
): string {
  return retired ? `${label} (${retired})` : label;
}

/** Whether a reference is to a list's option: options have codes, records don't. */
export function isOptionRef(ref: { code?: string | null } | undefined): boolean {
  return Boolean(ref?.code);
}

/** Options whose label or code has `text` in it, in any case: the one whose code or whole
 * label is `text` first, then in the list's order. */
export function matching<T extends { label: string; code: string }>(
  options: readonly T[],
  text: string,
): T[] {
  const wanted = text.trim().toLocaleLowerCase();
  if (!wanted) return [...options];
  return exactFirst(
    options.filter(
      (o) =>
        o.label.toLocaleLowerCase().includes(wanted) || o.code.toLocaleLowerCase().includes(wanted),
    ),
    text,
    (o) => o.code,
    (o) => o.label,
  );
}

/** The list's own fields: its options' facts beside their code, label and description. */
export function factFields(type: EntityType): FieldDef[] {
  const builtIn = new Set<string>(OPTION_FIELDS);
  return type.fields.filter((f) => !builtIn.has(f.name) && !f.computed && !f.detached);
}

/** A type's page's address (ADR 0270): a list's options are a registry's, so it says
 * whose: the registry of a project, by its slug (a record's link to its option says the
 * record's), or a registry, by its ID. Neither, and it's the default registry's. */
export interface TypePageSearch {
  project?: string;
  registry?: string;
}

export function validateTypePageSearch(search: Record<string, unknown>): TypePageSearch {
  const text = (value: unknown) =>
    typeof value === "string" && value && value.length <= 100 ? value : undefined;
  const project = text(search["project"]);
  const registry = text(search["registry"]);
  return { ...(project ? { project } : {}), ...(registry ? { registry } : {}) };
}

/** A registry entry's page's address: a superseded option's names the project whose
 * records its notification asks to move (`?project=atlas`). */
export function validateEntrySearch(search: Record<string, unknown>): { project?: string } {
  const project = search["project"];
  return typeof project === "string" && project && project.length <= 100 ? { project } : {};
}

/** Where a list is read: its type's page, in the registry of the project a record is in. */
export function listSearch(project: string | undefined): TypePageSearch {
  return project ? { project } : {};
}

/**
 * How the options named read, by HRID: "Protein A affinity", "Dialysis (archived)". For
 * a filter's chip, whose value is an option's HRID, as the address holds it: `named` is
 * each list's HRIDs. In a project's registry, or across projects, every registry's the
 * reader sees.
 */
export function useOptionTexts(
  named: ReadonlyMap<string, readonly string[]>,
  projectId: string | undefined,
) {
  const registries = useQuery({ ...registriesQuery(), enabled: !projectId && named.size > 0 });
  const scopes: ListScope[] = projectId
    ? [{ project: projectId }]
    : (registries.data ?? []).map((r) => ({ registry: r.id }));
  const found = useQueries({
    queries: [...named].flatMap(([name, hrids]) =>
      scopes.map((scope) => namedOptionsQuery(name, scope, "hrid", hrids)),
    ),
  });
  const texts = new Map<string, string>();
  for (const q of found) {
    for (const o of q.data ?? []) texts.set(o.hrid, optionText(o.label, retiredOf(o)));
  }
  return texts;
}
