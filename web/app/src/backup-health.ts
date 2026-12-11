/**
 * Backup health (ADR 0366): each reading of the deployment's backups against its target, as
 * Admin → Backup health shows it to Org Admins. The server decides each check's state; this
 * says its reading and target in words. A cloud deployment's recovery standby (ADR 0377), the
 * database copy its recovery administrators own in the other region, has checks of its own:
 * how far behind it is, the space this database holds for it, its locked backups, and the
 * recovery authority; for each reason one is wrong, this says what it means and what to do.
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
  // Who's in charge, the space held for the standby and its pace are facts, not numbers.
  if (check.key === "recovery_authority") {
    if (check.state === "good") return "This deployment is in charge";
    if (check.state === "failing") return "Replaced by recovery";
    return null;
  }
  if (check.key === "standby_wal") {
    if (check.state === "failing") return "Over three quarters used";
    return check.state === "warning" ? "Over half used" : null;
  }
  if (check.key === "standby_apply") {
    return check.state === "good" ? null : "Slower than this database";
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

/** What its time is: "Restorable to", "Last applied", "Verified", "Failed". */
export function atLabel(check: BackupCheck): string {
  if (check.key === "database") return "Restorable to";
  // The newest change from this database the standby has durably applied.
  if (check.key === "recovery_standby") return "Last applied";
  if (check.key === "recovery_authority") return "Checked";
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
const WITHOUT_TARGET = new Set([
  "backup_files",
  "backup_keys",
  "backup_copy",
  "recovery_authority",
  "standby_wal",
  "standby_apply",
]);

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

/** The checks of the recovery standby (ADR 0377), which the page shows in a card of its own. */
const STANDBY_KEYS = new Set([
  "recovery_standby",
  "standby_wal",
  "standby_apply",
  "recovery_authority",
]);

/**
 * With a standby, the locked recovery window and the newest locked copy are the standby's
 * own backups, in its recovery account: this database's are no longer locked separately.
 */
const STANDBY_HISTORY = new Set(["recovery_window", "locked_backup"]);

/**
 * The deployment's checks split in two: this database's, and its recovery standby's, which
 * are none where it has no standby.
 */
export function standbySplit(checks: BackupCheck[]): {
  own: BackupCheck[];
  standby: BackupCheck[];
} {
  const hasStandby = checks.some((c) => STANDBY_KEYS.has(c.key));
  const isStandby = (c: BackupCheck) =>
    STANDBY_KEYS.has(c.key) || (hasStandby && STANDBY_HISTORY.has(c.key));
  return { own: checks.filter((c) => !isStandby(c)), standby: checks.filter(isStandby) };
}

/** The standby's checks whose server names are its machinery, in plain words. */
const STANDBY_LABEL: Record<string, string> = {
  standby_wal: "Space held for the standby",
  standby_apply: "Standby keeping up",
};

/** What the page calls the check. */
export function label(check: BackupCheck): string {
  return STANDBY_LABEL[check.key] ?? check.label;
}

/** Where the standby lives, as each cloud names it. */
export function recoveryHome(source: string): string {
  return source === "gcp" ? "recovery project" : "recovery account";
}

/** What a standby check's state means, and what to do about it. */
export interface StandbyGuide {
  says: string;
  next: string;
}

type Explain = (home: string, check: BackupCheck) => StandbyGuide;

const RESEED = "rebuild it from a fresh copy of this database (a reseed)";

/**
 * For each reason the standby is degraded, unknown or at risk, as the check's alert names it:
 * what it means and the next step. Org Admins can't change the standby, so the next step is
 * usually to ask the recovery administrators who can.
 */
const STANDBY_REASON: Record<string, Explain> = {
  standby_observer_stale: (home) => ({
    says: `The ${home} hasn’t reported on the standby recently, so how current it is isn’t known.`,
    next: `Ask your recovery administrators to check that the standby’s monitor in the ${home} is running.`,
  }),
  standby_heartbeat_missing: () => ({
    says:
      "The standby isn’t receiving the check-in this deployment sends every 30 seconds, " +
      "so how current it is isn’t known.",
    next:
      "Check that this deployment’s recovery poller, which sends the check-in, is running. If " +
      "it is, ask your recovery administrators to check the standby’s connection to this database.",
  }),
  standby_apply_stalled: () => ({
    says: "The standby has stopped applying changes from this database, so it falls further behind.",
    next:
      "Ask your recovery administrators to check the standby for errors. If it can’t resume, " +
      `they ${RESEED}.`,
  }),
  standby_relation_missing: () => ({
    says: "A table in this database isn’t reaching the standby, so the standby is missing its data.",
    next: `Ask your recovery administrators to ${RESEED}.`,
  }),
  standby_slot_lost: () => ({
    says:
      "The standby was disconnected so long that this database stopped keeping the changes it " +
      "hadn’t received. It can’t catch up by itself.",
    next:
      `Ask your recovery administrators to ${RESEED}. Until then, recovering from it would ` +
      "lose the changes made after its last applied point.",
  }),
  standby_schema_mismatch: () => ({
    says:
      "The standby’s tables don’t match this database’s, usually because a release didn’t " +
      "finish on the standby.",
    next:
      "Ask your recovery administrators to finish the release on the standby, or to " +
      `${RESEED}.`,
  }),
  standby_degraded: () => ({
    says:
      "The standby can’t be trusted until it’s rebuilt. Recovering now would use its last " +
      "verified point.",
    next: `Ask your recovery administrators to ${RESEED}. This deployment keeps working meanwhile.`,
  }),
  standby_unknown: (home) => ({
    says: "Iki can’t tell how current the standby is.",
    next: `Ask your recovery administrators to check that the standby and its monitor in the ${home} are running.`,
  }),
  standby_rpo: (_home, check) => ({
    says:
      `The standby is more than ${check.target === null ? "its target" : duration(check.target)} ` +
      "behind this database. If this region were lost now, more recent work would be lost " +
      "than the target allows.",
    next:
      "If it doesn’t catch up within a few minutes, ask your recovery administrators whether " +
      "the standby is disconnected or needs more capacity.",
  }),
  standby_disconnected: () => ({
    says:
      "The standby isn’t connected to this database. It’s still within its target, and " +
      "catches up by itself once it reconnects.",
    next:
      "If it stays disconnected, ask your recovery administrators to check the connection " +
      "between the two.",
  }),
  standby_falling_behind: () => ({
    says:
      "The standby is applying changes more slowly than this database makes them, so it will " +
      "pass its target if this goes on.",
    next: "Ask your recovery administrators to give the standby more capacity.",
  }),
  standby_wal_warning: () => ({
    says:
      "This database is holding over half the space it sets aside for changes the standby " +
      "hasn’t received yet.",
    next:
      "Ask your recovery administrators why the standby isn’t keeping up. If the space " +
      "fills, the standby has to be rebuilt.",
  }),
  standby_wal_critical: () => ({
    says:
      "This database is holding over three quarters of the space it sets aside for changes " +
      "the standby hasn’t received. Once it’s full they’re discarded, and the standby has to " +
      "be rebuilt.",
    next: "Ask your recovery administrators to reconnect the standby now.",
  }),
  standby_fence_overdue: () => ({
    says:
      "The standby has been paused for a release for longer than planned. Recovery can still " +
      "use the point verified before the release.",
    next:
      "Ask whoever is running the release to finish it or roll it back, so the standby can " +
      "resume.",
  }),
  recovery_authority_unknown: (home) => ({
    says:
      `Iki can’t read the record in the ${home} that says which deployment is in charge. ` +
      "This deployment keeps working.",
    next:
      "Ask your recovery administrators to check that this deployment can still read its " +
      "recovery record.",
  }),
};

/**
 * What a standby check that isn't good means and what to do, or null where the server's own
 * note says it all: a good check, or a warning with no alert, such as a pause for a release.
 */
export function standbyGuide(check: BackupCheck, source: string): StandbyGuide | null {
  if (!STANDBY_KEYS.has(check.key) || check.state === "good") return null;
  const home = recoveryHome(source);
  const explain = check.alert ? STANDBY_REASON[check.alert] : undefined;
  if (explain) return explain(home, check);
  if (check.key === "recovery_authority" && check.state === "failing") {
    return {
      says:
        "Recovery administrators have moved this deployment’s work to its standby. This " +
        "deployment is read-only now: it refuses changes and starts no new work.",
      next: "Use the recovered deployment instead. Ask your recovery administrators for its address.",
    };
  }
  // A planned pause or a short disconnection within target: the server's note says which.
  if (check.state === "warning") return null;
  // A reason added later still gets a next step, beside the server's own words for it.
  return {
    says: check.note,
    next: `Ask your recovery administrators, who look after the standby in the ${home}.`,
  };
}
