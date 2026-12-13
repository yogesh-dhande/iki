/**
 * Instrument collection (row 62ak, worker/README "Collecting instrument files"): a project's
 * rules for collecting files from an instrument PC's folder, each saved as a new edition;
 * their dry runs, the files they collected and the changes they saw at the source. A
 * project Admin keeps the rules, and a Compute admin approves each new source.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";

import { everyPage, iki } from "./api";
import { readDateTime, type DateTimeDraft } from "./entity-values";
import { mentionSearchQuery, rankChoices, searchable, type Choice } from "./notebook-references";
import type { SearchAnswer } from "./search";
import { isoText, readInstant, wallText } from "./time-zone";

export type CollectionRule = Schemas["CollectionRuleOut"];
export type RuleToApprove = Schemas["CollectionRuleToApproveOut"];
export type RuleConfig = Schemas["CollectionRuleConfig"];
export type RuleEdition = Schemas["CollectionRuleVersionOut"];
export type DryRun = Schemas["CollectionPreviewPage"];
export type DryRunEntry = Schemas["CollectionPreviewEntryOut"];
export type CollectedFile = Schemas["CollectedFileOut"];
export type SourceFlag = Schemas["CollectionFlagOut"];
export type Collector = Schemas["CollectionWorkerOut"];
export type RuleStatus = CollectionRule["status"];
export type RuleChange = Schemas["CollectionRuleControl"]["change"];

export const INSTRUMENT_COLLECTION = ["instrument-collection"] as const;

/** How often what a collector reports is read again while it's shown: its heartbeat's grace
 * is two minutes, so a rule's status is never more than this behind. */
export const COLLECTION_POLL_MS = 15_000;

const PAGE = 50;

const rulesPath = "/api/v1/projects/{project_id}/collection-rules/{rule_id}" as const;

/** A project's rules, every one: a project has a handful. */
export function rulesQuery(projectId: string) {
  return queryOptions({
    queryKey: [...INSTRUMENT_COLLECTION, projectId, "rules"],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/projects/{project_id}/collection-rules", {
            params: { path: { project_id: projectId }, query: page },
            signal,
          }),
        ),
      ),
    refetchInterval: COLLECTION_POLL_MS,
  });
}

export function ruleQuery(projectId: string, ruleId: string) {
  return queryOptions({
    queryKey: [...INSTRUMENT_COLLECTION, projectId, "rule", ruleId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET(rulesPath, {
          params: { path: { project_id: projectId, rule_id: ruleId } },
          signal,
        }),
      ),
    refetchInterval: COLLECTION_POLL_MS,
  });
}

/** Its editions, newest first. */
export function editionsQuery(projectId: string, ruleId: string) {
  return infiniteQueryOptions({
    queryKey: [...INSTRUMENT_COLLECTION, projectId, "rule", ruleId, "editions"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/collection-rules/{rule_id}/versions", {
          params: {
            path: { project_id: projectId, rule_id: ruleId },
            query: { limit: 20, ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** Its latest dry run: read again while the collector is still reporting it. */
export function dryRunQuery(projectId: string, ruleId: string, running: boolean) {
  return infiniteQueryOptions({
    queryKey: [...INSTRUMENT_COLLECTION, projectId, "rule", ruleId, "dry-run"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/collection-rules/{rule_id}/preview", {
          params: {
            path: { project_id: projectId, rule_id: ruleId },
            query: { limit: PAGE, ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: running ? 5_000 : false,
  });
}

export interface CollectedFilter {
  unmatched: boolean;
  acquisition?: string | undefined;
}

/** The files it collected, newest first. */
export function collectedQuery(projectId: string, ruleId: string, filter: CollectedFilter) {
  return infiniteQueryOptions({
    queryKey: [...INSTRUMENT_COLLECTION, projectId, "rule", ruleId, "collected", filter],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/collection-rules/{rule_id}/files", {
          params: {
            path: { project_id: projectId, rule_id: ruleId },
            query: {
              limit: PAGE,
              ...(filter.unmatched ? { unmatched: true } : {}),
              ...(filter.acquisition ? { acquisition: filter.acquisition } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
    refetchInterval: COLLECTION_POLL_MS,
  });
}

/** What changed or went missing at the source after it was collected, newest first. */
export function flagsQuery(projectId: string, ruleId: string) {
  return infiniteQueryOptions({
    queryKey: [...INSTRUMENT_COLLECTION, projectId, "rule", ruleId, "flags"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/collection-rules/{rule_id}/flags", {
          params: {
            path: { project_id: projectId, rule_id: ruleId },
            query: { limit: PAGE, ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** The collectors a rule in the project can name. */
export function collectorsQuery(projectId: string) {
  return queryOptions({
    queryKey: [...INSTRUMENT_COLLECTION, projectId, "collectors"],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/projects/{project_id}/collection-workers", {
            params: { path: { project_id: projectId }, query: page },
            signal,
          }),
        ),
      ),
  });
}

/** Every project's rules waiting for a Compute admin, oldest first. */
export const rulesToApproveQuery = queryOptions({
  queryKey: [...INSTRUMENT_COLLECTION, "to-approve"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(
        await iki.GET("/api/v1/compute/collection-rules", { params: { query: page }, signal }),
      ),
    ),
  refetchInterval: COLLECTION_POLL_MS,
});

/** What a manual link can point to: a record or a run in the rule's own project. */
export function linkChoicesQuery(typed: string, recent: SearchAnswer | undefined, project: string) {
  const q = typed.trim();
  const enough = searchable(q);
  return queryOptions({
    ...mentionSearchQuery(enough ? q : ""),
    select: (answer: SearchAnswer): Choice[] => {
      const lower = q.toLowerCase();
      return rankChoices(answer, recent, project, 40)
        .filter((c) => (c.kind === "entity" || c.kind === "run") && c.here)
        .filter(
          (c) => enough || !lower || `${c.title} ${c.hrid ?? ""}`.toLowerCase().includes(lower),
        )
        .slice(0, 20);
    },
  });
}

// --- How a rule reads ----------------------------------------------------------------

/** What collects for it: one PC's collector, or any with its label. */
export function sourceText(rule: Pick<CollectionRule, "config" | "chosen_worker">): string {
  const { config } = rule;
  if (config.worker_id) return rule.chosen_worker?.name ?? "A collector that isn’t registered here";
  return `Any collector labelled “${config.label ?? ""}”`;
}

/** Which files it takes by their modification time on the instrument PC. */
export function effectiveText(rule: Pick<CollectionRule, "config" | "effective_from">): string {
  const chosen = rule.config.effective_from;
  if (chosen === "all") return "All files";
  if (chosen == null) {
    return rule.effective_from
      ? `When turned on: ${whenText(rule.effective_from)}`
      : "When turned on";
  }
  return whenText(chosen);
}

export function whenText(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Where its approval stands. */
export function approvalText(rule: Pick<CollectionRule, "approved_at" | "version">): string {
  return rule.approved_at
    ? `Approved ${whenText(rule.approved_at)}`
    : rule.version > 1
      ? "This edition changed the source. It waits for a Compute admin to approve it."
      : "Waiting for a Compute admin to approve it.";
}

/** What its status means, after its word (status-words.ts). */
export const STATUS_DETAIL: Record<RuleStatus, string> = {
  starting: "Started. Waiting for its collector’s first report, for up to two minutes.",
  online: "Its collector reports in, and watches the folder.",
  unresponsive: "No collector has reported for over two minutes.",
  folder_not_found: "Its collector reports in, but can’t find the folder.",
  stopped: "It isn’t collecting.",
  paused: "It can’t collect here until an Admin edits it.",
};

/** What a Start, Stop or Dry run can't be pressed for, or null when it can. */
export function cannot(
  rule: CollectionRule,
  change: Exclude<RuleChange, "approve">,
): string | null {
  // Why it can't collect here, such as an imported rule's collector that isn't here.
  if (rule.paused) return rule.paused;
  if (!rule.approved_at) return "A Compute admin approves the source first.";
  if (change === "start" && !rule.config.enabled)
    return "It’s turned off in its settings. Edit it to turn it on.";
  if (change === "preview" && rule.started_at) return "Stop it to run a dry run.";
  return null;
}

/** Whether its dry run is still being reported. */
export function dryRunning(rule: CollectionRule): boolean {
  return Boolean(rule.approved_at && !rule.started_at && !rule.preview_at);
}

export const CONTENT_FIELDS = [
  { value: "sample_id", label: "Sample ID" },
  { value: "plate_id", label: "Plate ID" },
  { value: "run_name", label: "Run name" },
] as const;

// --- Editing a rule ------------------------------------------------------------------

export type ContentField = (typeof CONTENT_FIELDS)[number]["value"];

/** A rule as its editor holds it while it's typed in. */
export interface RuleDraft {
  instrument: string;
  folder: string;
  source: "worker" | "label";
  workerId: string;
  label: string;
  /** One pattern a line. */
  include: string;
  exclude: string;
  effective: "on" | "all" | "from";
  from: DateTimeDraft;
  completion: "stable" | "marker";
  stableSeconds: string;
  markerSuffix: string;
  grouping: "none" | "folder" | "prefix";
  separator: string;
  link: "none" | "record" | "run";
  contentField: "" | ContentField;
  fromPath: "" | "name" | "folder";
  pattern: string;
  entityType: string;
  /** A text field to match; "" for the record's or run's ID. */
  matchField: string;
  mode: "upload" | "in_place";
  objectPrefix: string;
  quietMinutes: string;
  enabled: boolean;
}

export const NEW_RULE: RuleDraft = {
  instrument: "",
  folder: "",
  source: "worker",
  workerId: "",
  label: "",
  include: "**",
  exclude: "",
  effective: "on",
  from: { wall: "" },
  completion: "stable",
  stableSeconds: "10",
  markerSuffix: "",
  grouping: "none",
  separator: "",
  link: "none",
  contentField: "",
  fromPath: "",
  pattern: "",
  entityType: "",
  matchField: "",
  mode: "upload",
  objectPrefix: "",
  quietMinutes: "60",
  enabled: true,
};

const lines = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

/** A saved rule, to edit. */
export function draftOf(config: RuleConfig): RuleDraft {
  const date = config.effective_from;
  const fixed = typeof date === "string" && date !== "all" ? date : "";
  const read = fixed ? readInstant(fixed) : null;
  const linking = config.linking;
  return {
    instrument: config.instrument,
    folder: config.folder,
    source: config.worker_id ? "worker" : "label",
    workerId: config.worker_id ?? "",
    label: config.label ?? "",
    include: (config.include ?? ["**"]).join("\n"),
    exclude: (config.exclude ?? []).join("\n"),
    effective: date === "all" ? "all" : read ? "from" : "on",
    from: read
      ? {
          wall: wallText(read.ms),
          stored: {
            value: fixed,
            wall: wallText(read.ms),
            offset: -new Date(read.ms).getTimezoneOffset() || 0,
            fraction: read.fraction,
          },
        }
      : { wall: "" },
    completion: config.marker_suffix ? "marker" : "stable",
    stableSeconds: String(config.stable_seconds),
    markerSuffix: config.marker_suffix ?? "",
    grouping: config.grouping?.by ?? "none",
    separator: config.grouping?.separator ?? "",
    link: !linking ? "none" : linking.entity_type ? "record" : "run",
    contentField: linking?.content_field ?? "",
    fromPath: linking?.from_path ?? "",
    pattern: linking?.pattern ?? "",
    entityType: linking?.entity_type ?? "",
    matchField: linking?.field ?? "",
    mode: config.mode,
    objectPrefix: config.object_prefix ?? "",
    quietMinutes: String(Math.round(config.quiet_seconds / 60)),
    enabled: config.enabled,
  };
}

const LABEL = /^[a-z0-9]([a-z0-9._-]{0,48}[a-z0-9])?$/;
const MARKER = /^\.[a-zA-Z0-9_.-]{1,32}$/;
const ABSOLUTE = /^(\/|[A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+)/;

function whole(text: string, low: number, high: number): number | null {
  const value = Number(text.trim());
  return /^\d+$/.test(text.trim()) && value >= low && value <= high ? value : null;
}

/** What's wrong with each field, by the config key its error belongs to, as the API would
 * say: blank when nothing is. */
export function draftErrors(draft: RuleDraft): Record<string, string | false> {
  const pattern = draft.pattern.trim();
  const captures = pattern.split("{id}").length - 1;
  const date = draft.effective === "from" ? readDateTime(draft.from) : null;
  return {
    instrument: !draft.instrument.trim() && "Name the instrument.",
    folder: !draft.folder.trim()
      ? "Enter the folder the instrument writes to."
      : !ABSOLUTE.test(draft.folder.trim()) &&
        "Enter its full path, such as D:\\Exports or \\\\lab-nas\\plates.",
    worker_id: draft.source === "worker" && !draft.workerId && "Choose the collector.",
    label:
      draft.source === "label" &&
      (!draft.label.trim()
        ? "Enter the label."
        : !LABEL.test(draft.label.trim()) &&
          "Use lowercase letters, digits, dots, dashes and underscores."),
    include: !lines(draft.include).length && "Enter at least one pattern, such as **/*.csv.",
    effective_from:
      date !== null &&
      (date.kind === "blank"
        ? "Enter the date and time."
        : date.kind === "invalid" || date.kind === "none"
          ? date.message
          : date.kind === "two" && draft.from.offset === undefined && "Choose which."),
    stable_seconds:
      draft.completion === "stable" &&
      whole(draft.stableSeconds, 1, 3600) === null &&
      "Enter whole seconds from 1 to 3,600.",
    marker_suffix:
      draft.completion === "marker" &&
      !MARKER.test(draft.markerSuffix.trim()) &&
      "Enter a suffix that starts with a dot, such as .done.",
    grouping:
      draft.grouping === "prefix" && !draft.separator.trim() && "Enter the separator, such as _.",
    linking:
      draft.link !== "none" &&
      (!draft.contentField && !draft.fromPath
        ? "Choose where the ID is: in the file, in its path, or both."
        : draft.fromPath && (captures !== 1 || pattern.length < 4)
          ? "Put {id} once in the pattern, where the ID is, such as Plate-{id}.csv."
          : draft.link === "record" && !draft.entityType && "Choose the record type."),
    object_prefix:
      draft.mode === "in_place" &&
      !draft.objectPrefix.trim().endsWith("/") &&
      "Enter the bucket prefix, ending in /, such as s3://lab-raw/plates/.",
    quiet_seconds:
      whole(draft.quietMinutes, 1, 43_200) === null && "Enter whole minutes from 1 to 43,200.",
  };
}

/** The draft as the API takes it. Check it with `draftErrors` first. */
export function configOf(draft: RuleDraft): RuleConfig {
  let effective: RuleConfig["effective_from"] = null;
  if (draft.effective === "all") effective = "all";
  if (draft.effective === "from") {
    const reading = readDateTime(draft.from);
    const instant =
      reading.kind === "one"
        ? reading.instant
        : reading.kind === "two"
          ? reading.instants.find((i) => i.offset === draft.from.offset)
          : undefined;
    const stored = draft.from.stored;
    effective =
      stored?.wall === draft.from.wall
        ? stored.value
        : instant
          ? isoText(
              instant.ms,
              reading.kind === "one" || reading.kind === "two" ? reading.wall.fraction : "",
            )
          : null;
  }
  const linking: RuleConfig["linking"] =
    draft.link === "none"
      ? null
      : {
          content_field: draft.contentField || null,
          from_path: draft.fromPath || null,
          pattern: draft.fromPath ? draft.pattern.trim() : null,
          entity_type: draft.link === "record" ? draft.entityType : null,
          field: draft.matchField || null,
        };
  return {
    instrument: draft.instrument.trim(),
    folder: draft.folder.trim(),
    worker_id: draft.source === "worker" ? draft.workerId : null,
    label: draft.source === "label" ? draft.label.trim() : null,
    enabled: draft.enabled,
    include: lines(draft.include),
    exclude: lines(draft.exclude),
    effective_from: effective,
    stable_seconds: Number(draft.stableSeconds) || 10,
    marker_suffix: draft.completion === "marker" ? draft.markerSuffix.trim() : null,
    mode: draft.mode,
    object_prefix: draft.mode === "in_place" ? draft.objectPrefix.trim() : null,
    linking,
    grouping:
      draft.grouping === "none"
        ? null
        : {
            by: draft.grouping,
            separator: draft.grouping === "prefix" ? draft.separator : null,
          },
    quiet_seconds: Number(draft.quietMinutes) * 60,
  };
}

/** Whether saving the draft changes only its effective date, which keeps its approval and
 * whether it's collecting, or more, which a Compute admin approves again. */
export function onlyTheDate(saved: RuleConfig, draft: RuleDraft): boolean {
  const next = configOf(draft);
  const strip = (config: RuleConfig) =>
    JSON.stringify({ ...draftOf(config), effective: "", from: { wall: "" } });
  return strip(saved) === strip(next);
}

/** A 64-character SHA-256 as people compare it: its first and last eight. */
export function shortSum(sha256: string): string {
  return `${sha256.slice(0, 8)}…${sha256.slice(-8)}`;
}

/** Errors the API gave, by the config key they're about: a create's pointers name the key
 * itself, an edit's are under `config/`. */
export function configErrors(errors: Record<string, string>): Record<string, string> {
  const found: Record<string, string> = {};
  for (const [pointer, detail] of Object.entries(errors)) {
    const key = pointer.replace(/^config\//, "").split("/")[0] ?? pointer;
    if (!(key in found)) found[key] = detail;
  }
  return found;
}
