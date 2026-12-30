/**
 * Entities and their types, as the pages read them: queries, and how each
 * kind of value reads to people (units in their display unit, references by
 * HRID, files by name).
 */

import { ApiError, isApiError, unwrap, type ProblemOf, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";

import { everyPage, iki, projectQuery, queryClient } from "./api";
import { exactFirst } from "./exact-first";
import { searchWords, validateFilters, type Filter } from "./filter-words";
import { objectList, objectListText } from "./object-lists";
import { fetchPageRead } from "./page-reads";
import { stepSearch, type StepSearch } from "./step-search";

export type EntityType = Schemas["EntityTypeOut"];
export type FieldDef = Schemas["FieldOut"];
export type Entity = Schemas["EntityOut"];
export type Revision = Schemas["RevisionOut"];
export type RevisionDetail = Schemas["RevisionDetailOut"];
export type EntityProject = Schemas["EntityProjectOut"];
export type Origin = Schemas["OriginOut"];
export type Making = Schemas["MakingOut"];
export type EntryRef = Schemas["EntryRefOut"];
export type Ref = Schemas["RefOut"];
/** A record a pin in another's values names at a revision, as it was then (ADR 0189). */
export type Pinned = Schemas["PinnedOut"];

export const ENTITIES = ["entities"] as const;

/** A project's notebook and its entries' drafts (ADR 0335): kept under ENTITIES, as a
 * change to a record can change them. */
export const NOTEBOOK = [...ENTITIES, "notebook"] as const;

/** The installed types: they change only when the deployment does. */
export const typesQuery = queryOptions({
  queryKey: ["entity-types"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(await iki.GET("/api/v1/entity-types", { params: { query: page }, signal })),
    ),
  staleTime: 10 * 60_000,
});

export function typeQuery(name: string) {
  return queryOptions({
    ...typesQuery,
    select: (types: EntityType[]) => typeNamed(types, name),
  });
}

/** A type, then the types it extends, nearest first, ending with `iki/core.Entity`, as the
 * server resolves them (ADR 0282). Just the name, for a type that isn't installed. */
export function lineageOf(name: string, types: readonly EntityType[]): string[] {
  const found = types.find((t) => t.name === name);
  return found ? [name, ...found.ancestors] : [name];
}

/** Whether records of `type` are `name`'s: it's that type, or one it extends. */
export function isA(
  type: Pick<EntityType, "name" | "ancestors"> | undefined,
  name: string,
): boolean {
  return type !== undefined && (type.name === name || type.ancestors.includes(name));
}

/** The installed type by its name, or the API's 404 for one that isn't. */
export function typeNamed(types: EntityType[], name: string): EntityType {
  const found = types.find((t) => t.name === name);
  if (!found) {
    throw new ApiError({
      type: "about:blank",
      title: "Not Found",
      status: 404,
      detail: `There’s no entity type ${name}.`,
      code: "not_found",
    });
  }
  return found;
}

export interface EntityFilter {
  project?: string | undefined;
  type?: string | undefined;
  archived?: boolean | undefined;
  /** Text in their HRID or title. */
  q?: string | undefined;
  /** Conditions on fields, all of which must hold. */
  filters?: Filter[] | undefined;
  sort?: string | undefined;
  descending?: boolean | undefined;
  /** Further sorts, in order, for what `sort` ties (ADR 0232). */
  then?: readonly SortKey[] | undefined;
  /** Only a collection's members (its HRID), from every project the reader can read. */
  collection?: string | undefined;
  /** Only the records a run wrote, by its HRID: an import's, say (ADR 0178). */
  run?: string | undefined;
}

/** The search the grid runs, without its paging: a component that shows the grid's
 * results is given the same (ADR 0117), and a saved search keeps it (ADR 0037).
 *
 * Words such as `assigned:me` are conditions (ADR 0122); the rest is text. They're a group
 * of their own (`all`) after the filters', so the search reads back as the same filters
 * and words: that's how a saved search opens in the grid as it was saved. */
export function gridSearch(filter: EntityFilter) {
  const words = searchWords(filter.q ?? "");
  const conditions = [
    ...(filter.filters ?? []),
    ...(words.conditions.length ? [{ all: words.conditions }] : []),
  ];
  return {
    exact_type: false,
    ...(filter.collection
      ? { collection: filter.collection }
      : filter.project
        ? { project: filter.project }
        : {}),
    ...(filter.type ? { type: filter.type } : {}),
    ...(filter.run ? { run: filter.run } : {}),
    ...(filter.archived === undefined ? {} : { archived: filter.archived }),
    ...(words.text.trim() ? { q: words.text.trim() } : {}),
    ...(conditions.length ? { where: { all: conditions as Schemas["Condition"][] } } : {}),
    ...(filter.sort
      ? {
          sort: [
            sortKeyText({ field: filter.sort, descending: filter.descending ?? false }),
            ...(filter.then ?? []).map(sortKeyText),
          ],
        }
      : {}),
  };
}

/** The address of everything the grid's search finds, as CSV (ADR 0175): the same search,
 * as the download's parameters, with the columns the grid shows if it's given them. */
export function searchCsvUrl(filter: EntityFilter, columns: readonly string[] = []): string {
  const search = gridSearch(filter);
  const query = new URLSearchParams();
  // The grid's columns, as it shows them; without them, the type's.
  for (const column of columns) query.append("columns", column);
  if (search.type) query.set("type", search.type);
  if ("project" in search) query.set("project", search.project);
  if ("collection" in search) query.set("collection", search.collection);
  if (search.run) query.set("run", search.run);
  if (search.archived !== undefined) query.set("archived", String(search.archived));
  if (search.q) query.set("q", search.q);
  if (search.where) query.set("where", JSON.stringify(search.where));
  for (const field of search.sort ?? []) query.append("sort", field);
  return `/api/v1/entities/search.csv?${query.toString()}`;
}

/** How a text search the server refused as too broad (`search_too_broad`) can be narrowed:
 * by a project, or by a longer or more specific word. It says no more than that: nothing of
 * what matched, or where. */
export type NarrowBy = ProblemOf<"search_too_broad">["narrow_by"];

/** How to narrow a search that `error` refused as too broad; undefined for other errors. */
export function narrowBy(error: unknown): NarrowBy | undefined {
  return isApiError(error, "search_too_broad") ? error.problem.narrow_by : undefined;
}

/** What a search refused as too broad says where results would be: the next step the page
 * offers. "project" names one only where the page has a project to choose (`choosable`);
 * elsewhere a longer word is what the person can do. */
export function tooBroadText(by: NarrowBy, choosable: boolean): string {
  if (by === "term") return TOO_BROAD;
  return choosable ? TOO_BROAD_ACROSS : TOO_BROAD_ACROSS_TERM;
}

export const TOO_BROAD = "This search is too broad. Enter a longer or more specific word.";
export const TOO_BROAD_ACROSS =
  "This search matches too much across projects. Choose a project to narrow it.";
export const TOO_BROAD_ACROSS_TERM =
  "This search matches too much across projects. Enter a longer or more specific word.";

/** A search sends its filters as JSON, but has the same lifetime as the other reads on a page. */
export function searchEntities(body: Schemas["SearchIn"], signal: AbortSignal) {
  return iki.POST("/api/v1/entities/search", { body, fetch: fetchPageRead, signal });
}

/** A page at a time, in the order asked for; the grid asks for more as it scrolls. */
export function entitiesQuery(filter: EntityFilter) {
  return infiniteQueryOptions({
    queryKey: [...ENTITIES, "list", filter],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await searchEntities(
          {
            limit: 100,
            ...gridSearch(filter),
            ...(pageParam ? { cursor: pageParam } : {}),
          },
          signal,
        ),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    // A search that went wrong (too slow, say) won't go right by asking again: not at once,
    // nor when a grid that a route's loader started it for comes to show it.
    retry: false,
    retryOnMount: false,
    // Changing a filter or the sort keeps the grid in place until the new results come.
    // Another type has other columns, so its rows aren't kept.
    placeholderData: (previous, query) =>
      (query?.queryKey[2] as EntityFilter | undefined)?.type === filter.type
        ? keepPreviousData(previous)
        : undefined,
  });
}

export type SavedSearch = Schemas["SavedSearchOut"];
export const SAVED_SEARCHES = ["saved-searches"] as const;

/** A project's saved searches: the caller's own, and those shared with the project. */
export function savedSearchesQuery(projectId: string) {
  return queryOptions({
    queryKey: [...SAVED_SEARCHES, projectId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/saved-searches", {
            params: { query: { project: projectId, ...page } },
            signal,
          }),
        ),
      ),
  });
}

/** A picker's answer: the records found, and which of them are outside the form's project. */
export interface PickerFound {
  entities: Entity[];
  /** IDs of those not in the form's project: choosing one adds it there (a run's input), or
   * names another project's record (a reference). Empty with no project. */
  elsewhere: ReadonlySet<string>;
  /** More match than it found: the picker says to type more to narrow them. */
  more: boolean;
  /** Other projects' records weren't searched: across them, the search was too broad
   * (`search_too_broad`). Only the form's project's are listed. */
  onlyHere?: boolean;
}

/** How many records a picker lists from each place it finds them: the best matches. */
const PICKER_SHOWN = 20;

/** Entities a reference may name, for a picker: by HRID or the text in their title, of any
 * one of its types (ADR 0136), or any entity for none or `iki/core.Entity`. The one whose
 * ID or whole name is what's typed comes first. In a project's form (`project`, its ID),
 * the project's records come next, then other projects' the reader can see, as one registry entry's records share its ID (ADR 0115) and a run reads
 * only its project's. No placeholder: until the answer for `q` comes, a picker shows none,
 * never another text's answer, which would change under someone choosing from it. */
export function pickerQuery(types: readonly string[], q: string, project = "") {
  const named = types.includes("iki/core.Entity") ? [] : [...types];
  return queryOptions({
    queryKey: [...ENTITIES, "picker", named.join(" "), q.trim(), project],
    queryFn: async ({ signal }): Promise<PickerFound> => {
      const find = async (scope: string) =>
        unwrap(
          await iki.GET("/api/v1/entities", {
            params: {
              query: {
                limit: PICKER_SHOWN,
                archived: false,
                ...(named.length ? { type: named } : {}),
                ...(q.trim() ? { q: q.trim() } : {}),
                ...(scope ? { project: scope } : {}),
              },
            },
            signal,
          }),
        );
      // The record whose ID or name is what's typed first, wherever it is.
      const first = (entities: Entity[]) =>
        exactFirst(
          entities,
          q,
          (e) => e.hrid,
          (e) => e.title,
        );
      if (!project) {
        const found = await find("");
        return {
          entities: first(found.items),
          elsewhere: new Set(),
          more: Boolean(found.next_cursor),
        };
      }
      // Too broad across projects, the project's own are still worth listing.
      const [here, everywhere] = await Promise.all([
        find(project),
        find("").catch((error: unknown) => {
          if (narrowBy(error)) return null;
          throw error;
        }),
      ]);
      const mine = new Set(here.items.map((e) => e.id));
      const others = (everywhere?.items ?? []).filter((e) => !mine.has(e.id));
      return {
        entities: first([...here.items, ...others]),
        elsewhere: new Set(others.map((e) => e.id)),
        more: Boolean(here.next_cursor ?? everywhere?.next_cursor),
        ...(everywhere ? {} : { onlyHere: true }),
      };
    },
    staleTime: 30_000,
  });
}

/**
 * By ID or HRID, as in the page's address. A registry entry's records share its HRID
 * (ADR 0115), so `project` (a project's slug) says whose record; without it, an HRID that
 * names records in several of the reader's projects answers 409 (`choose_project`).
 */
export function entityQuery(ref: string, project?: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "one", ref.toUpperCase(), project ?? null],
    queryFn: async ({ signal }) => {
      const id = project ? (await queryClient.query(projectQuery(project))).id : undefined;
      return unwrap(
        await iki.GET("/api/v1/entities/{ref}", {
          params: { path: { ref }, query: id ? { project: id } : {} },
          signal,
        }),
      );
    },
  });
}

/** The record and its stable header. A project lookup disambiguates shared HRIDs. */
export const RECORD_PAGES = [...ENTITIES, "page"] as const;

export function recordPageQuery(ref: string, project?: string) {
  return queryOptions({
    queryKey: [...RECORD_PAGES, ref.toUpperCase(), project ?? null],
    queryFn: async ({ signal }) => {
      const id = project ? (await queryClient.query(projectQuery(project))).id : undefined;
      return unwrap(
        await iki.GET("/api/v1/entities/{ref}/page", {
          params: { path: { ref }, query: id ? { project: id } : {} },
          signal,
        }),
      );
    },
  });
}

export function recordOverviewQuery(ref: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "overview", ref.toUpperCase()],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/overview", { params: { path: { ref } }, signal }),
      ),
  });
}

/** An entity by its ID, or a project's record of a registry entry by the entry's ID, in the
 * project with ID `project`: a view's targets are entries, shown as its project's records. */
export function recordQuery(ref: string, project?: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "record", ref.toUpperCase(), project ?? null],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}", {
          params: { path: { ref }, query: project ? { project } : {} },
          signal,
        }),
      ),
  });
}

/** How the API names an entity unambiguously: a record of a registry entry by its ID, since
 * other projects' records have its HRID too; anything else by its HRID. */
export function apiRef(entity: Pick<Entity, "id" | "hrid" | "entry">): string {
  return entity.entry ? entity.id : entity.hrid;
}

/** An entity page's `?project=`: a slug, for a record of a registry entry (ADR 0115). */
export interface EntityPageSearch {
  project?: string | undefined;
  /** The signing the identity provider sent the person back from (ADR 0126). */
  signing?: string | undefined;
  /** A thread of its discussion to show (ADR 0362), as a mention's notification links it. */
  comment_thread?: string | undefined;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function validateEntityPageSearch(search: Record<string, unknown>): EntityPageSearch {
  const out: EntityPageSearch = {};
  if (typeof search["project"] === "string" && search["project"]) {
    out.project = search["project"].slice(0, 100);
  }
  if (typeof search["signing"] === "string" && UUID.test(search["signing"])) {
    out.signing = search["signing"];
  }
  if (typeof search["comment_thread"] === "string" && UUID.test(search["comment_thread"])) {
    out.comment_thread = search["comment_thread"];
  }
  return out;
}

/** The `?project=` a link to an entity carries: a record's project, so the link opens that
 * project's record of the entry rather than asking which. Other entities need none. */
export function recordSearch(
  entity: { entry?: EntryRef | null | undefined; owner_project?: { slug: string } | null },
  fallback?: string,
): EntityPageSearch {
  if (!entity.entry) return {};
  const slug = entity.owner_project?.slug ?? fallback;
  return slug ? { project: slug } : {};
}

/** Whether a type's entities are records of registry entries (ADR 0115). */
export function hasIdentity(types: EntityType[] | undefined, name: string): boolean {
  return Boolean(types?.find((t) => t.name === name)?.identity.length);
}

export function provenanceQuery(ref: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "provenance", ref.toUpperCase()],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/provenance", { params: { path: { ref } }, signal }),
      ),
  });
}

/** Where runs imported it from, newest first. */
export function originsQuery(ref: string, cursor?: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "origins", ref.toUpperCase(), cursor ?? null],
    queryFn: ({ signal }) =>
      everyPage(
        async (page) =>
          unwrap(
            await iki.GET("/api/v1/entities/{ref}/origins", {
              params: { path: { ref }, query: page },
              signal,
            }),
          ),
        cursor,
      ),
  });
}

/** How it was made, one tool at a time (ADR 0106): Iki's records first, then sources'. */
export function makingQuery(ref: string, cursor?: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "making", ref.toUpperCase(), cursor ?? null],
    queryFn: ({ signal }) =>
      everyPage(
        async (page) =>
          unwrap(
            await iki.GET("/api/v1/entities/{ref}/makings", {
              params: { path: { ref }, query: page },
              signal,
            }),
          ),
        cursor,
      ),
  });
}

/** The bundles from other deployments that made it here, or added to its history. */
export function bundleOriginsQuery(ref: string, cursor?: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "bundles", ref.toUpperCase(), cursor ?? null],
    queryFn: ({ signal }) =>
      everyPage(
        async (page) =>
          unwrap(
            await iki.GET("/api/v1/entities/{ref}/bundles", {
              params: { path: { ref }, query: page },
              signal,
            }),
          ),
        cursor,
      ),
  });
}

export function entityProjectsQuery(ref: string, cursor?: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "projects", ref.toUpperCase(), cursor ?? null],
    queryFn: ({ signal }) =>
      everyPage(
        async (page) =>
          unwrap(
            await iki.GET("/api/v1/entities/{ref}/projects", {
              params: { path: { ref }, query: page },
              signal,
            }),
          ),
        cursor,
      ),
  });
}

/** An entity at a revision. `project` (an ID) says whose record of a registry entry: a
 * view's targets are entries, pinned in the view's own project (ADR 0115). */
export function revisionQuery(ref: string, number: number, project?: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "revision", ref.toUpperCase(), number, project ?? null],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/revisions/{number}", {
          params: { path: { ref, number }, query: project ? { project } : {} },
          signal,
        }),
      ),
    // A revision never changes.
    staleTime: Infinity,
  });
}

/** Which entities a list shows: ?show=archived|all. */
export type Showing = "current" | "archived" | "all";

/** The lists' order when their address names none: last changed, newest first (ADR 0176),
 * so recent work is at the top. An index on when records changed serves it across types. */
export const DEFAULT_SORT = { field: "updated_at", descending: true } as const;

/** One of a search's sorts: a field, and which way. */
export interface SortKey {
  field: string;
  descending: boolean;
}

/** The most sorts a search has after its first (ADR 0232), as the API takes. */
export const MAX_THEN = 3;

/** Further sorts as an address keeps them: a field's name, with `-` first for descending. */
export function sortKeysOf(then: readonly string[] | undefined): SortKey[] {
  return (then ?? []).map((t) => ({ field: t.replace(/^-/, ""), descending: t.startsWith("-") }));
}

export function sortKeyText(key: SortKey): string {
  return `${key.descending ? "-" : ""}${key.field}`;
}

export interface EntitySearch {
  type?: string | undefined;
  show?: Showing | undefined;
  q?: string | undefined;
  filters?: Filter[] | undefined;
  sort?: string | undefined;
  desc?: boolean | undefined;
  /** Further sorts, for what `sort` ties: `["priority", "-needed_by"]` (ADR 0232). */
  then?: string[] | undefined;
  /** A collection's members, by its HRID. */
  collection?: string | undefined;
  /** The records a run wrote, by its HRID. */
  run?: string | undefined;
  /** A plugin's component to show them in, by its name, in place of the grid. */
  view?: string | undefined;
}

/** A plugin's component's name: `acme/lab.box_map`. */
export const COMPONENT_NAME = /^[a-z][a-z0-9_]*\/[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$/;

export function validateEntitySearch(search: Record<string, unknown>): EntitySearch {
  const out: EntitySearch = {};
  if (typeof search["type"] === "string" && search["type"]) out.type = search["type"];
  if (search["show"] === "archived" || search["show"] === "all") out.show = search["show"];
  if (typeof search["q"] === "string" && search["q"]) out.q = search["q"].slice(0, 200);
  const filters = validateFilters(search["filters"]);
  if (filters) out.filters = filters;
  if (typeof search["sort"] === "string" && search["sort"]) out.sort = search["sort"];
  if (search["desc"] === true) out.desc = true;
  const then = search["then"];
  if (
    out.sort &&
    Array.isArray(then) &&
    then.length > 0 &&
    then.length <= MAX_THEN &&
    then.every((t) => typeof t === "string" && /^-?[a-z][a-z0-9_]{0,99}$/.test(t))
  ) {
    out.then = then as string[];
  }
  if (typeof search["collection"] === "string" && search["collection"]) {
    out.collection = search["collection"].slice(0, 100);
  }
  if (typeof search["run"] === "string" && search["run"]) out.run = search["run"].slice(0, 100);
  const view = search["view"];
  if (typeof view === "string" && view.length <= 200 && COMPONENT_NAME.test(view)) out.view = view;
  return out;
}

/** A new entity's form: ?type=iki/dna.DNASequence. */
export interface NewEntitySearch {
  type?: string | undefined;
}

export function validateNewEntitySearch(search: Record<string, unknown>): NewEntitySearch {
  return typeof search["type"] === "string" && search["type"] ? { type: search["type"] } : {};
}

/** A new record's address: its type, and for a request sent from a notebook step (ADR
 * 0335), the step. */
export interface NewRecordSearch extends NewEntitySearch, StepSearch {}

export function validateNewRecordSearch(search: Record<string, unknown>): NewRecordSearch {
  return { ...validateNewEntitySearch(search), ...stepSearch(search) };
}

// --- Reading values ---------------------------------------------------------------

/** Drops floating-point noise from a conversion (52.341000000000001 → 52.341). */
function clean(value: number): number {
  return Number(value.toPrecision(12));
}

const number = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 20 });
const SUPERSCRIPT: Record<string, string> = {
  "-": "⁻",
  "0": "⁰",
  "1": "¹",
  "2": "²",
  "3": "³",
  "4": "⁴",
  "5": "⁵",
  "6": "⁶",
  "7": "⁷",
  "8": "⁸",
  "9": "⁹",
};

/**
 * A number as people read it. Below a millionth, it's in scientific notation with
 * every digit it has (1.5 × 10⁻²¹), since decimals would show it as 0 or drop digits.
 */
export function formatNumber(value: number): string {
  if (value !== 0 && Math.abs(value) < 1e-6) {
    // toExponential gives the shortest digits that read back as the same number.
    const [mantissa = "", exponent = ""] = value.toExponential().split("e");
    const power = exponent.replace(/[-0-9]/g, (c) => SUPERSCRIPT[c] ?? c);
    return `${number.format(Number(mantissa))} × 10${power}`;
  }
  return number.format(value);
}

/**
 * The unit a quantity's value was entered in (ADR 0316), from the record's (or the row's)
 * values: one of its `input_units`, which it's shown in. Undefined for a quantity that
 * keeps only its own unit, or one entered in a unit that doesn't convert by a scale.
 */
export function enteredUnit(
  field: Pick<FieldDef, "entered_unit_field" | "input_units">,
  values: Record<string, unknown> | undefined,
): Schemas["UnitOption"] | undefined {
  const entered = field.entered_unit_field ? values?.[field.entered_unit_field] : undefined;
  const found = field.input_units.find((u) => u.code === entered);
  return found?.scale != null ? found : undefined;
}

/**
 * A quantity in the unit people read it in, and in the unit it's stored in: the unit it
 * was entered in (`values` holds which), or else its display unit.
 */
export function quantity(
  field: FieldDef,
  value: number,
  values?: Record<string, unknown>,
): { shown: string; stored: string } {
  const stored = `${formatNumber(value)} ${field.unit_symbol ?? field.unit ?? ""}`.trim();
  const entered = enteredUnit(field, values);
  if (entered?.scale != null) {
    const converted = clean(value * entered.scale + (entered.offset ?? 0));
    return { shown: `${formatNumber(converted)} ${entered.symbol}`, stored };
  }
  if (field.display_scale != null && field.display_unit) {
    const converted = clean(value * field.display_scale + (field.display_offset ?? 0));
    const unit = field.display_unit_symbol ?? field.display_unit;
    return { shown: `${formatNumber(converted)} ${unit}`, stored };
  }
  return { shown: stored, stored };
}

/** An amount (ADR 0139) as people write it, exactly, in the unit it's in: "400 μL", "3 vial".
 * A count kept in plain numbers (UCUM's "1") is the number alone. */
export function amountText(value: string, unit: { unit: string; unit_symbol: string }): string {
  return unit.unit === "1" ? value : `${value} ${unit.unit_symbol}`;
}

export function formatDate(value: string): string {
  return new Date(`${value}T00:00:00Z`).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

// A time as people read it, in their own time zone and saying which: "1 Mar 2026, 09:30
// GMT". Spelled out part by part: `dateStyle` and `timeStyle` can't be given with
// `timeZoneName`, and every browser throws a TypeError if they are.
const DATE_TIME: Intl.DateTimeFormatOptions = {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZoneName: "short",
};
const TO_THE_MINUTE = new Intl.DateTimeFormat("en-GB", DATE_TIME);
const TO_THE_SECOND = new Intl.DateTimeFormat("en-GB", { ...DATE_TIME, second: "2-digit" });

/** A datetime value as people read it: to the second when it was given to the second. A
 * value that isn't a time reads as it is. */
export function formatDateTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return (date.getUTCSeconds() === 0 ? TO_THE_MINUTE : TO_THE_SECOND).format(date);
}

const SIZE_UNITS = ["KiB", "MiB", "GiB", "TiB"] as const;

export function formatSize(bytes: number): string {
  if (bytes < 1024) return bytes === 1 ? "1 byte" : `${String(bytes)} bytes`;
  let size = bytes;
  let unit = "bytes";
  for (const next of SIZE_UNITS) {
    if (size < 1024) break;
    size /= 1024;
    unit = next;
  }
  return `${size.toFixed(size < 10 ? 1 : 0)} ${unit}`;
}

/**
 * A value as plain text, for the grid and for comparing revisions. `values` are the
 * record's, or a row's, with the value: they say the unit a quantity was entered in (ADR
 * 0316). Without them, a quantity reads in its own unit.
 */
export function valueText(
  field: FieldDef,
  value: unknown,
  entity?: Pick<Entity, "refs" | "files" | "people"> & Partial<Pick<Entity, "request">>,
  values?: Record<string, unknown>,
): string {
  if (value === null || value === undefined) return "";
  if (Array.isArray(value) && field.items === "row") {
    // A list of rows (ADR 0137): each row's values, rows apart by semicolons.
    const cells = field.row?.fields ?? [];
    return value
      .map((row) =>
        cells
          .map((c) => {
            const cells = row as Record<string, unknown>;
            // Its quantities' units are shown with them.
            if (c.made_by === "quantity.units") return "";
            return valueText(c, cells[c.name], entity, cells);
          })
          .filter(Boolean)
          .join(" · "),
      )
      .join("; ");
  }
  // A list of objects, such as a plasmid's features: how many, and their names, never JSON.
  const objects = objectList(value);
  if (objects) return objectListText(objects);
  if (Array.isArray(value)) {
    const item: FieldDef = { ...field, type: field.items ?? "string" };
    return value.map((v) => valueText(item, v, entity)).join(", ");
  }
  switch (field.type) {
    case "bool":
      return value === true ? "Yes" : "No";
    case "int":
    case "float":
      return formatNumber(value as number);
    case "quantity":
      return quantity(field, value as number, values).shown;
    case "enum":
      return valueLabel(field, value as string);
    case "date":
      return formatDate(value as string);
    case "datetime":
      return formatDateTime(value as string);
    case "ref": {
      const found = entity?.refs[value as string];
      if (!found) return "An entity you can’t read";
      // A lab list's option (ADR 0270) by its label, as it's called now.
      if (found.code) {
        const retired = found.superseded ? " (superseded)" : found.archived ? " (archived)" : "";
        return `${found.title}${retired}`;
      }
      return found.hrid;
    }
    case "file":
      return entity?.files[value as string]?.name ?? "A file you can’t read";
    case "person": {
      const found = entity?.people?.[value as string];
      if (!found) return "Someone you can’t see";
      return found.active ? found.name : `${found.name} (deactivated)`;
    }
    case "json":
      return JSON.stringify(value);
    case "state":
      return unsentState(entity, field) ? unsentLabel(entity) : stateLabel(field, value as string);
    default:
      return typeof value === "string" ? value : JSON.stringify(value);
  }
}

/**
 * A request's service state (ADR 0132) before the request is sent: nobody has set it. It
 * holds its type's initial state, whose name, such as Submitted, would say it had been
 * sent, so pages say it's not sent instead.
 */
export function unsentState(
  entity:
    | {
        request?: Pick<Schemas["RequestSidesOut"], "service_fields" | "submitted"> | null;
      }
    | undefined,
  field: Pick<FieldDef, "name" | "type">,
): boolean {
  const sides = entity?.request;
  return Boolean(
    sides &&
    !sides.submitted &&
    field.type === "state" &&
    sides.service_fields.includes(field.name),
  );
}

/** How an unsent request reads, as a badge or a value: as the server words it. */
export function unsentLabel(
  entity: { request?: Pick<Schemas["RequestSidesOut"], "submission_info"> | null } | undefined,
): string {
  return entity?.request?.submission_info.label ?? "";
}

/** One of an enum's values as people read it, as its type words it: Out of specification
 * for `oos`, Does not conform for `does_not_conform`, µL for the unit `uL`. Never the value
 * itself, unless the type no longer has it. */
export function valueLabel(field: Pick<FieldDef, "value_labels">, value: string): string {
  return field.value_labels?.[value] ?? value;
}

/** A state field's state (ADR 0125), as people read it: its label, or its name. */
export function stateLabel(field: Pick<FieldDef, "states">, state: string): string {
  return field.states.find((s) => s.name === state)?.label ?? state;
}

/** A type's state fields (ADR 0125), in its order. */
export function stateFields(type: EntityType | undefined): FieldDef[] {
  return (type?.fields ?? []).filter((f) => f.type === "state");
}

/** The state changes a value correction would make, in the type's field order. */
export function editReturns(entity: Entity, type: EntityType | undefined) {
  return stateFields(type).flatMap((field) => {
    if (field.detached || !entity.locked_by.includes(field.name)) return [];
    const current = field.states.find((s) => s.name === entity.values[field.name]);
    return current?.on_edit
      ? [
          {
            field: field.name,
            to: current.on_edit,
            description: `${field.label} from ${current.label} to ${stateLabel(field, current.on_edit)}`,
          },
        ]
      : [];
  });
}

/** Who did something: their name, their email address if they gave no name. */
export function personName(user: { name: string; email: string } | null | undefined): string {
  if (!user) return "Someone no longer here";
  return user.name === "" ? user.email : user.name;
}

/** A name as it was recorded when something happened, then today's, marked current, if
 * it has changed since: “Ana Ruiz (current name: Ana Ruiz-Lopez)”. With nothing recorded,
 * today's alone, saying so: “Ana Ruiz-Lopez (current name)”. */
export function recordedName(
  recorded: string | null | undefined,
  current: string | null | undefined,
  unknown = personName(null),
): string {
  if (recorded)
    return current && current !== recorded ? `${recorded} (current name: ${current})` : recorded;
  return current ? `${current} (current name)` : unknown;
}

/** Who made a revision, by the name recorded with it: its user is who they are today. */
export function revisionAuthor(
  revision: Pick<Revision, "user" | "recorded_user_name" | "recorded_user_email">,
): string {
  return recordedName(
    revision.recorded_user_name ?? revision.recorded_user_email,
    revision.user ? personName(revision.user) : null,
  );
}

/** The project a revision was made in, by the name recorded with it, then today's if it's
 * one of ``known`` and was renamed since. Null where no name is told. */
export function revisionProject(
  revision: Pick<Revision, "project_id" | "recorded_project_name">,
  known: readonly { id: string; name: string }[],
): string | null {
  const { project_id: id, recorded_project_name: recorded } = revision;
  if (!recorded) return null;
  return recordedName(recorded, id ? known.find((p) => p.id === id)?.name : null);
}

/** A label inside a sentence: "Protein structures" → "protein structures"; "DNA" stays. */
export function inSentence(label: string): string {
  const second = label.charAt(1);
  if (second !== second.toLowerCase()) return label;
  return label.charAt(0).toLowerCase() + label.slice(1);
}

/** "iki/dna.DNASequence" → the type's label, or the name if it isn't installed. */
export function typeLabel(types: EntityType[] | undefined, name: string): string {
  return types?.find((t) => t.name === name)?.label ?? name;
}

/** A type's name as lists show it: its label, and its plugin's name when another installed
 * type has the same label, so two "Sample"s can be told apart. */
export interface TypeDisplayName {
  label: string;
  /** Its plugin, when its label alone is ambiguous. */
  plugin?: string;
}

export function typeDisplayName(
  type: Pick<EntityType, "name" | "label" | "plugin">,
  allTypes: readonly Pick<EntityType, "name" | "label">[],
): TypeDisplayName {
  const label = type.label.trim().toLowerCase();
  const shared = allTypes.some(
    (other) => other.name !== type.name && other.label.trim().toLowerCase() === label,
  );
  return shared ? { label: type.label, plugin: type.plugin } : { label: type.label };
}

/** The same as one string, where muted text can't show: an option, an accessible name. */
export function typeDisplayText(
  type: Pick<EntityType, "name" | "label" | "plugin">,
  allTypes: readonly Pick<EntityType, "name" | "label">[],
): string {
  const shown = typeDisplayName(type, allTypes);
  return shown.plugin ? `${shown.label} (${shown.plugin})` : shown.label;
}
