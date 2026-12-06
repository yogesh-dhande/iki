/**
 * Backup health (ADR 0366): each reading of the deployment's backups against its target, as
 * Admin → Backup health shows it to Org Admins. The server decides each check's state; this
 * says its reading and target in words.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions } from "@tanstack/react-query";

import { iki } from "./api";

export type BackupHealth = Schemas["BackupHealthOut"];
export type BackupCheck = Schemas["BackupCheckOut"];
export type BackupAlert = Schemas["BackupAlertOut"];
export type InstallerBackups = Schemas["InstallerBackupsOut"];
export type InstallerRestoreTest = Schemas["InstallerRestoreTestOut"];
export type CheckState = BackupCheck["state"];

export const BACKUP_HEALTH = ["backup-health"] as const;

/** The collector reads the provider every two minutes: the page reads again each minute. */
export const backupHealthQuery = queryOptions({
  queryKey: BACKUP_HEALTH,
  queryFn: async ({ signal }) => unwrap(await iki.GET("/api/v1/backup-health", { signal })),
  refetchInterval: 60_000,
});

function plural(count: number, unit: string): string {
  return `${count.toLocaleString("en-GB")} ${unit}${count === 1 ? "" : "s"}`;
}

/** "45 seconds", "13 minutes", "5 hours", "34 days": a span, to the unit that reads best. */
export function duration(seconds: number): string {
  if (seconds < 60) return plural(Math.max(0, Math.round(seconds)), "second");
  if (seconds < 2 * 60 * 60) return plural(Math.floor(seconds / 60), "minute");
  if (seconds < 2 * 24 * 60 * 60) return plural(Math.floor(seconds / 3600), "hour");
  return plural(Math.floor(seconds / 86400), "day");
}

/**
 * What the check read, in words: "13 minutes behind", "2 failed", "35 days", "412 versions",
 * "Off this machine"; null for none.
 */
export function reading(check: BackupCheck): string | null {
  // The installer's keys and where its backups go are a fact, not a number.
  if (check.key === "backup_keys") {
    return check.state === "good" ? "In the latest point" : "Not in the latest point";
  }
  if (check.key === "backup_copy") {
    return check.state === "good" ? "Off this machine" : "On this machine";
  }
  const measured = check.measured;
  if (measured === null) return null;
  if (check.key === "backup_files") return plural(measured, "version");
  if (check.unit === "count") return `${measured.toLocaleString("en-GB")} failed`;
  if (check.unit === "days") return plural(measured, "day");
  if (check.key === "restore_drill") return `${duration(measured)} ago`;
  if (check.key === "locked_backup") return `${duration(measured)} old`;
  return `${duration(measured)} behind`;
}

/** What its time is: "Restorable to", "Verified", "Failed". */
export function atLabel(check: BackupCheck): string {
  if (["database", "database_replica", "database_backup_copy"].includes(check.key)) {
    return "Restorable to";
  }
  if (check.key === "restore_drill") {
    return check.alert === "restore_test_failed" ? "Failed" : "Verified";
  }
  if (check.key === "locked_backup" || check.key === "backup_files") return "Taken";
  return "At";
}

/** Its target, in words: "Within 5 minutes", "None", "At least 35 days"; null for none. */
export function target(check: BackupCheck): string | null {
  const goal = check.target;
  if (goal === null) return null;
  if (check.unit === "count") return goal === 0 ? "None" : `At most ${String(goal)}`;
  if (check.unit === "days") return `At least ${plural(goal, "day")}`;
  if (check.key === "restore_drill") return `Every ${duration(goal)}`;
  return `Within ${duration(goal)}`;
}

/** Checks that state a fact rather than measure against a target. */
const WITHOUT_TARGET = new Set(["backup_files", "backup_keys", "backup_copy"]);

/** Whether the check is measured against a target at all. */
export function hasTarget(check: BackupCheck): boolean {
  return !WITHOUT_TARGET.has(check.key);
}

/** "every 15 minutes", "every hour", "every 6 hours", "every day": how often, in words. */
export function every(minutes: number): string {
  if (minutes % 1440 === 0)
    return minutes === 1440 ? "every day" : `every ${plural(minutes / 1440, "day")}`;
  if (minutes % 60 === 0)
    return minutes === 60 ? "every hour" : `every ${plural(minutes / 60, "hour")}`;
  return `every ${plural(minutes, "minute")}`;
}

/** "48 hourly, 35 daily, 26 weekly and 24 monthly points": what the installer keeps. */
export function kept(retention: InstallerBackups["retention"]): string {
  const parts = (["hourly", "daily", "weekly", "monthly"] as const)
    .filter((age) => retention[age] > 0)
    .map((age) => `${retention[age].toLocaleString("en-GB")} ${age}`);
  if (!parts.length) return "Only the latest point";
  const listed =
    parts.length < 2
      ? parts.join("")
      : `${parts.slice(0, -1).join(", ")} and ${parts.at(-1) ?? ""}`;
  return `${listed} points`;
}

/** What a failed restore test was doing, as the server's stages name it. */
const TEST_STAGE: Record<string, string> = {
  choose: "choosing the recovery point",
  room: "checking for room to restore it",
  database: "restoring the database",
  files: "restoring the files",
  keys: "restoring the keys",
  verify: "verifying the restored copy",
  record: "recording the result",
  cleanup: "cleaning up",
};

/**
 * The latest restore test, after its time: "passed in 3 minutes and checked 412 files; its
 * data reached 1 minute before the point was taken", or "failed while restoring the files:
 * …".
 */
export function testOutcome(test: InstallerRestoreTest): string {
  if (test.result === "failed") {
    const doing = TEST_STAGE[test.stage ?? ""] ?? "running";
    // The card ends the sentence, so the message's own full stop is dropped.
    const message = test.message?.replace(/\.+$/, "");
    return `failed while ${doing}${message ? `: ${message}` : ""}`;
  }
  let text = `passed in ${duration(test.duration_seconds ?? 0)}`;
  if (test.files_checked !== null) text += ` and checked ${plural(test.files_checked, "file")}`;
  if (test.data_until && test.point_taken_at) {
    const behind = (Date.parse(test.point_taken_at) - Date.parse(test.data_until)) / 1000;
    text += `; its data reached ${duration(Math.max(0, behind))} before the point was taken`;
  }
  return text;
}

/** The badge's tone for each state. */
export const STATE_TONE: Record<CheckState, string> = {
  good: "badge-good",
  warning: "badge-busy",
  failing: "badge-bad",
  unknown: "badge-bad",
};

/** How the page's summary reads: critical if any alert is, otherwise any alert at all. */
export function overall(health: BackupHealth): "critical" | "attention" | "clear" {
  if (health.alerts.some((a) => a.severity === "critical")) return "critical";
  return health.alerts.length ? "attention" : "clear";
}

/** "2 failing, 1 can’t be read and 1 warning": how many checks are in each state. */
export function tally(checks: BackupCheck[]): string {
  const counts = (["failing", "unknown", "warning"] as const)
    .map((state) => [state, checks.filter((c) => c.state === state).length] as const)
    .filter(([, count]) => count > 0)
    .map(([state, count]) => {
      if (state === "failing") return `${String(count)} failing`;
      if (state === "unknown") return `${String(count)} can’t be read`;
      return plural(count, "warning");
    });
  if (counts.length < 2) return counts.join("");
  return `${counts.slice(0, -1).join(", ")} and ${counts[counts.length - 1] ?? ""}`;
}
