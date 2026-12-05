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

/** What the check read, in words: "13 minutes behind", "2 failed", "35 days"; null for none. */
export function reading(check: BackupCheck): string | null {
  const measured = check.measured;
  if (measured === null) return null;
  if (check.unit === "count") return `${measured.toLocaleString("en-GB")} failed`;
  if (check.unit === "days") return plural(measured, "day");
  if (check.key === "restore_drill") return `${duration(measured)} ago`;
  if (check.key === "locked_backup") return `${duration(measured)} old`;
  return `${duration(measured)} behind`;
}

/** What its time is: "Restorable to", "Verified". */
export function atLabel(check: BackupCheck): string {
  if (["database", "database_replica", "database_backup_copy"].includes(check.key)) {
    return "Restorable to";
  }
  if (check.key === "restore_drill") return "Verified";
  if (check.key === "locked_backup") return "Taken";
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
