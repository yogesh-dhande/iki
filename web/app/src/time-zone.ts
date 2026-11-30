/**
 * Pages the server renders (the audit log, say) show times in the viewer's time zone,
 * as the app does: the app tells the server which one in this cookie
 * (iki_server.web.timezones), and the server's own pages' iki.js does too.
 */
export const TIME_ZONE_COOKIE = "iki_time_zone";

export function rememberTimeZone(): void {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (!zone || !/^[A-Za-z0-9_+\-/]+$/.test(zone)) return;
  const secure = window.location.protocol === "https:" ? "; secure" : "";
  document.cookie = `${TIME_ZONE_COOKIE}=${zone}; path=/; max-age=31536000; samesite=lax${secure}`;
}

// --- Wall-clock times -------------------------------------------------------------------
//
// A form takes a time as the browser's clocks show it (a `datetime-local` input), and the
// API keeps an instant. Most local times name one instant. Where the clocks go back, an
// hour's times name two; where they go forward, an hour's name none. Neither is guessed:
// a form asks which, or says the time doesn't happen (ADR 0035).

/** The browser's time zone, as people name it: "America/Los_Angeles". */
export function browserZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "your time zone";
}

/** A local date and time, as a `datetime-local` input gives it: to the minute, the second,
 * or a fraction of one (`fraction` holds its digits, "" for none). */
export interface WallTime {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
  fraction: string;
}

const WALL = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?$/;

/** "2026-11-01T01:30" (seconds and a fraction optional) as a wall time, or null if it isn't
 * a real one. */
export function readWall(text: string): WallTime | null {
  const found = WALL.exec(text.trim());
  if (!found) return null;
  const wall = {
    year: Number(found[1]),
    month: Number(found[2]),
    day: Number(found[3]),
    hour: Number(found[4]),
    minute: Number(found[5]),
    second: Number(found[6] ?? 0),
    fraction: found[7] ?? "",
  };
  const asUtc = new Date(utcMs(wall));
  const real =
    asUtc.getUTCFullYear() === wall.year &&
    asUtc.getUTCMonth() + 1 === wall.month &&
    asUtc.getUTCDate() === wall.day &&
    asUtc.getUTCHours() === wall.hour &&
    asUtc.getUTCMinutes() === wall.minute &&
    asUtc.getUTCSeconds() === wall.second;
  return real ? wall : null;
}

/** The wall time's fields read as if they were UTC, in milliseconds (years before 100 too:
 * `Date.UTC` would take them as 19xx). */
function utcMs(wall: WallTime): number {
  const date = new Date(0);
  date.setUTCFullYear(wall.year, wall.month - 1, wall.day);
  date.setUTCHours(
    wall.hour,
    wall.minute,
    wall.second,
    Number(wall.fraction.padEnd(3, "0").slice(0, 3)),
  );
  return date.getTime();
}

/** The browser's zone's offset from UTC at an instant, in minutes east of it. */
export function offsetAt(ms: number): number {
  return -new Date(ms).getTimezoneOffset() || 0;
}

/** An instant a wall time names, and the zone's offset from UTC there. */
export interface Instant {
  ms: number;
  offset: number;
}

const DAY = 86_400_000;

function shows(ms: number, wall: WallTime): boolean {
  const date = new Date(ms);
  return (
    date.getFullYear() === wall.year &&
    date.getMonth() + 1 === wall.month &&
    date.getDate() === wall.day &&
    date.getHours() === wall.hour &&
    date.getMinutes() === wall.minute &&
    date.getSeconds() === wall.second
  );
}

/** Each instant at which the browser's clocks show `wall`, earliest first: one, as a rule;
 * two where the clocks go back; none where they go forward. */
export function instantsAt(wall: WallTime): Instant[] {
  const asUtc = utcMs(wall);
  const offsets = new Set([offsetAt(asUtc - DAY), offsetAt(asUtc), offsetAt(asUtc + DAY)]);
  const found = new Map<number, Instant>();
  for (const offset of offsets) {
    const ms = asUtc - offset * 60_000;
    if (shows(ms, wall)) found.set(ms, { ms, offset: offsetAt(ms) });
  }
  return [...found.values()].sort((a, b) => a.ms - b.ms);
}

/** Where the clocks change near `wall`: the offsets before and after, and the times the
 * clocks show just before and from the change ("02:00" to "03:00", or back to "01:00"). */
export interface ClockChange {
  before: number;
  after: number;
  from: string;
  to: string;
}

export function clockChange(wall: WallTime): ClockChange | null {
  const asUtc = utcMs(wall);
  let low = Math.floor((asUtc - DAY) / 60_000) * 60_000;
  let high = Math.ceil((asUtc + DAY) / 60_000) * 60_000;
  const before = offsetAt(low);
  const after = offsetAt(high);
  if (before === after) return null;
  // The first minute at the new offset.
  while (high - low > 60_000) {
    const middle = low + Math.floor((high - low) / 120_000) * 60_000;
    if (offsetAt(middle) === before) low = middle;
    else high = middle;
  }
  const clock = (ms: number) => new Date(ms).toISOString().slice(11, 16);
  return {
    before,
    after,
    from: clock(high + before * 60_000),
    to: clock(high + after * 60_000),
  };
}

/** An offset from UTC in minutes, as "UTC-07:00" or "UTC+05:30". */
export function offsetText(minutes: number): string {
  const sign = minutes < 0 ? "-" : "+";
  const size = Math.abs(minutes);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `UTC${sign}${pad(Math.floor(size / 60))}:${pad(size % 60)}`;
}

/** An ISO 8601 instant's milliseconds since the epoch, however many digits its fraction
 * has (the API keeps microseconds), and those digits; null if it isn't one. */
export function readInstant(iso: string): { ms: number; fraction: string } | null {
  const fraction = /T\d{2}:\d{2}:\d{2}\.(\d+)/.exec(iso)?.[1] ?? "";
  const ms = new Date(iso.replace(/(T\d{2}:\d{2}:\d{2}\.\d{3})\d+/, "$1")).getTime();
  return Number.isNaN(ms) ? null : { ms, fraction };
}

/** An instant as the browser's clocks show it, as a `datetime-local` input normalises its
 * value: "2026-03-01T09:30", with seconds where they aren't 0 and milliseconds where they
 * aren't 0. */
export function wallText(ms: number): string {
  const date = new Date(ms);
  const pad = (n: number, size = 2) => String(n).padStart(size, "0");
  const millis = date.getMilliseconds();
  const seconds =
    date.getSeconds() || millis
      ? `:${pad(date.getSeconds())}${millis ? `.${pad(millis, 3).replace(/0+$/, "")}` : ""}`
      : "";
  return (
    `${pad(date.getFullYear(), 4)}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}${seconds}`
  );
}

/** An instant in UTC, as the API takes it, with its fraction's digits as given. */
export function isoText(ms: number, fraction: string): string {
  const whole = new Date(Math.floor(ms / 1000) * 1000).toISOString().slice(0, 19);
  return `${whole}${fraction ? `.${fraction}` : ""}Z`;
}
