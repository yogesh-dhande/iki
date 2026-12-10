/**
 * The calendar Iki judges dates by (DA-S-5): each project's own date, in its time zone, which
 * new projects take from the deployment's. Expiry, retest, stability pulls and due dates turn
 * at midnight there, not at midnight UTC. This is how the app names a zone, picks one, and
 * says which date and zone a check used, now or when it decided something.
 */

import { isProblem, unwrap, type Problem, type Schemas } from "@ikisci/sdk";
import { queryOptions, useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import { iki, problemOf } from "./api";
import { formatDate, type EntityType } from "./entities";
import { SearchPicker } from "./search-picker";
import { Loading, ProblemAlert } from "./ui";

export type CalendarDate = Schemas["CalendarDateOut"];
export type DateRule = Schemas["DateRuleOut"];

/** The zones people choose from: the server's, so every browser offers the same names. */
export const timeZonesQuery = queryOptions({
  queryKey: ["time-zones"],
  queryFn: async ({ signal }) => unwrap(await iki.GET("/api/v1/time-zones", { signal })).zones,
  staleTime: Infinity,
});

export const DEPLOYMENT_CALENDAR = ["deployment-calendar"] as const;

/** The zone new projects start in. */
export const deploymentCalendarQuery = queryOptions({
  queryKey: DEPLOYMENT_CALENDAR,
  queryFn: async ({ signal }) => unwrap(await iki.GET("/api/v1/deployment/calendar", { signal })),
});

const OFFSETS = new Map<string, Intl.DateTimeFormat | null>();

function offsetFormat(zone: string): Intl.DateTimeFormat | null {
  let format = OFFSETS.get(zone);
  if (format === undefined) {
    try {
      format = new Intl.DateTimeFormat("en-GB", { timeZone: zone, timeZoneName: "shortOffset" });
    } catch {
      // A zone this browser doesn't know: named without its offset.
      format = null;
    }
    OFFSETS.set(zone, format);
  }
  return format;
}

/** A zone's offset from UTC at an instant: "UTC+9", "UTC+5:30", "UTC-8", "UTC+0". Null where
 * the browser doesn't know the zone. */
export function zoneOffset(zone: string, at: number = Date.now()): string | null {
  const name = offsetFormat(zone)
    ?.formatToParts(at)
    .find((part) => part.type === "timeZoneName")?.value;
  if (!name) return null;
  const offset = name.replace(/^(GMT|UTC)/, "");
  return `UTC${offset || "+0"}`;
}

/** A zone as people read it, as the server's setup page names it too: "Asia/Tokyo (UTC+9)".
 * UTC is just "UTC". */
export function zoneLabel(zone: string, at: number = Date.now()): string {
  if (zone === "UTC") return zone;
  const offset = zoneOffset(zone, at);
  return offset ? `${zone} (${offset})` : zone;
}

/** Noon UTC on a date: its zone's offset on that date, whichever side of a clock change. */
function onDate(date: string): number {
  return new Date(`${date}T12:00:00Z`).getTime();
}

/** A project date and its zone: "10 Dec 2026 in Asia/Tokyo (UTC+9)". */
export function calendarText({ today, time_zone }: CalendarDate): string {
  return `${formatDate(today)} in ${zoneLabel(time_zone, onDate(today))}`;
}

/** Whether a type's records have dates for rules to judge, so their pages say by which
 * calendar: a lot's expiry, a pull's window. A type without one has nothing to say. */
export function judgesDates(type: EntityType | undefined): boolean {
  return type?.fields.some((f) => f.type === "date") ?? false;
}

/** Where a record's dates are judged now, near the controls they decide: "Date checks use
 * 10 Dec 2026, today in Asia/Tokyo (UTC+9)." */
export function CalendarNote({
  calendar,
  lead = "Date checks use",
  muted = true,
}: {
  calendar: CalendarDate | null | undefined;
  /** What uses the date: "Stock checked for". */
  lead?: string;
  /** Quiet beside what it's about; not in an alert, which has colors of its own. */
  muted?: boolean;
}) {
  if (!calendar) return null;
  return (
    <p className={muted ? "muted calendar-note" : "calendar-note"}>
      {lead} <time dateTime={calendar.today}>{formatDate(calendar.today)}</time>, today in{" "}
      {zoneLabel(calendar.time_zone, onDate(calendar.today))}.
    </p>
  );
}

/** The dates a set of rules used, each once, with the rules that used it. */
function byDate(rules: readonly DateRule[]): { calendar: CalendarDate; rules: string[] }[] {
  const found = new Map<string, { calendar: CalendarDate; rules: string[] }>();
  for (const rule of rules) {
    const key = `${rule.today} ${rule.time_zone}`;
    const seen = found.get(key);
    if (seen) {
      if (!seen.rules.includes(rule.rule)) seen.rules.push(rule.rule);
    } else {
      found.set(key, {
        calendar: { today: rule.today, time_zone: rule.time_zone },
        rules: [rule.rule],
      });
    }
  }
  return [...found.values()];
}

/** The dates and zones a decision used, as recorded: "10 Dec 2026 in Asia/Tokyo (UTC+9)".
 * With `withRules`, the rules that read each too, for an audit. */
export function DatesUsed({
  rules,
  withRules = false,
}: {
  rules: readonly (DateRule | null | undefined)[] | null | undefined;
  withRules?: boolean;
}) {
  const dates = byDate((rules ?? []).filter((r): r is DateRule => r != null));
  return dates.map((d, index) => (
    <span key={`${d.calendar.today} ${d.calendar.time_zone}`}>
      {index ? "; " : ""}
      <time dateTime={d.calendar.today}>{calendarText(d.calendar)}</time>
      {withRules ? (
        <span className="muted">
          {" "}
          ({d.rules.length === 1 ? "rule" : "rules"} {d.rules.join(", ")})
        </span>
      ) : null}
    </span>
  ));
}

/** Under "Date used for this decision", the dates and zones it used; nothing where no rule
 * read a date. */
export function DateUsed({
  rules,
  withRules = false,
}: {
  rules: readonly (DateRule | null | undefined)[] | null | undefined;
  withRules?: boolean;
}) {
  if (!rules?.some((r) => r != null)) return null;
  return (
    <span className="date-used">
      Date used for this decision: <DatesUsed rules={rules} withRules={withRules} />
    </span>
  );
}

/** The date rules a refusal says it used: the guard's or the draw's, or each broken rule's. */
export function problemDateRules(problem: Problem | undefined): DateRule[] {
  if (!problem) return [];
  const own =
    isProblem(problem, "guard_refused") || isProblem(problem, "validation_failed")
      ? (problem.date_rules ?? [])
      : [];
  const broken = (problem.errors ?? []).flatMap((e) => (e.date_rule ? [e.date_rule] : []));
  return [...own, ...broken];
}

/** Under a refused change: the date and zone that refused it, where a date rule did. */
export function RefusedOn({ problem }: { problem: Problem | undefined }) {
  const rules = problemDateRules(problem);
  if (!rules.length) return null;
  return (
    <p className="muted calendar-note">
      <DateUsed rules={rules} />
    </p>
  );
}

interface Zone {
  id: string;
  label: string;
  /** What a search reads: its name with spaces for underscores, and its offset. */
  words: string;
}

/** A zone to choose, named with its offset now. */
function zoneOf(name: string): Zone {
  const label = zoneLabel(name);
  return { id: name, label, words: label.toLowerCase().replace(/_/g, " ") };
}

/** Zones whose name or offset has what's typed: those with a word starting with it first
 * ("york" finds America/New_York), then those with it inside a word. */
function matchZones(options: readonly Zone[], typed: string): Zone[] {
  const q = typed.trim().toLowerCase().replace(/_/g, " ").replace(/\s+/g, " ");
  if (!q) return [...options];
  const starts: Zone[] = [];
  const within: Zone[] = [];
  for (const zone of options) {
    const at = zone.words.indexOf(q);
    if (at < 0) continue;
    if (at === 0 || /[/ (]/.test(zone.words.charAt(at - 1))) starts.push(zone);
    else within.push(zone);
  }
  return [...starts, ...within];
}

function renderZone(zone: Zone) {
  return <span>{zone.label}</span>;
}

/**
 * The one way to choose a time zone: a searchable list of IANA zones, each with its offset
 * now. Type a city, a region or an offset ("tokyo", "new york", "+5:30").
 */
export function TimeZonePicker({
  label,
  help,
  value,
  onChange,
  error,
  disabled = false,
}: {
  label: string;
  help: string;
  value: string | null;
  onChange: (zone: string | null) => void;
  error?: string | undefined;
  disabled?: boolean;
}) {
  const zones = useQuery(timeZonesQuery);
  const options = useMemo(() => {
    const names = zones.data ?? [];
    // A zone that's set but not offered (an old name, say) is offered too, so it stays set.
    const all = value && !names.includes(value) ? [value, ...names] : names;
    return all.map(zoneOf);
  }, [zones.data, value]);
  if (zones.error) return <ProblemAlert problem={problemOf(zones.error)} />;
  if (!zones.data) return <Loading label="Loading time zones…" />;
  const chosen = options.find((z) => z.id === value) ?? null;
  return (
    <SearchPicker
      label={label}
      help={help}
      error={error}
      required
      disabled={disabled}
      value={chosen}
      onChange={(zone) => {
        onChange(zone?.id ?? null);
      }}
      find={{ options, match: matchZones }}
      textOf={(zone) => zone.label}
      render={renderZone}
      emptyText={(typed) => `No time zone matches “${typed}”.`}
    />
  );
}
