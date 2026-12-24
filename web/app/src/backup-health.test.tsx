/**
 * Admin → Backup health (ADR 0366), against a fake API: each check with its state, reading
 * and target in words; the recovery standby (ADR 0377) in a card of its own, its last applied
 * point against the region's target, its locked backups apart, and for every reason it's
 * degraded, unknown or at risk what that means and what to do; deployments whose backups
 * can't be read, or that have none yet, saying so rather than looking healthy; and the
 * single-machine installer's backups (ADR 0360): where they go, how often, how long they're
 * kept, and a failed restore test as a failing check. The frame shows a replaced
 * deployment's read-only banner.
 */

import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  atLabel,
  duration,
  every,
  hasTarget,
  kept,
  reading,
  standbyGuide,
  standbySplit,
  tally,
  target,
  testOutcome,
  type BackupCheck,
  type BackupHealth,
  type InstallerBackups,
} from "./backup-health";
import { renderApp } from "./entity-fixtures";
import { answer, ME, page, signedIn } from "./test-server";

const NOW = Date.now();
const ago = (seconds: number) => new Date(NOW - seconds * 1000).toISOString();

function check(fields: Partial<BackupCheck> & Pick<BackupCheck, "key" | "label">): BackupCheck {
  return {
    state: "good",
    note: "",
    at: null,
    measured: null,
    target: null,
    unit: "seconds",
    alert: null,
    ...fields,
  };
}

function health(fields: Partial<BackupHealth>): BackupHealth {
  return {
    source: "aws",
    observed_at: ago(40),
    observation: "current",
    stale_after_seconds: 600,
    pitr: "enabled",
    latest_restorable_at: null,
    failed_backups: 0,
    file_replication: "measured",
    file_replication_lag_seconds: 12,
    last_restore_drill_at: null,
    restore_drill_age_seconds: null,
    recovery_window_days: null,
    expected_recovery_window_days: null,
    locked_files_lag_seconds: null,
    checks: [],
    alerts: [],
    installer_backups: null,
    ...fields,
  };
}

const NAS = "nfs://nas.kinase-lab.example.org/backups/iki";

/** A kinase-screening lab's server, backed up to its NAS every hour and tested weekly. */
function installerBackups(fields: Partial<InstallerBackups> = {}): InstallerBackups {
  return {
    target: { kind: "share", location: NAS, on_this_machine: false },
    every_minutes: 60,
    retention: { hourly: 48, daily: 35, weekly: 26, monthly: 24 },
    restore_test_every_days: 7,
    kit_issued_at: "2026-12-01T17:05:00Z",
    latest_point: {
      id: "20261206T140000Z-k7q2",
      taken_at: ago(240),
      restorable_at: ago(239),
      database_bytes: 184_320_000,
      files_versions: 412,
      files_new_versions: 3,
      files_bytes: 1_240_000_000,
    },
    last_run: { at: ago(230), result: "ok", stage: null, message: null },
    points: 61,
    oldest_point_at: "2026-12-01T17:06:00Z",
    last_restore_test: null,
    ...fields,
  };
}

/** The server's words for a standby over AWS's 30-minute regional target. */
const BEHIND = "Replication is outside the RPO.";

function rows(name = "Checks"): string[][] {
  const table = screen.getByRole("table", { name });
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) =>
      // As a wide screen shows them: the phone's copies of the state and target left out.
      [...row.querySelectorAll("th, td")].map((cell) => {
        const shown = cell.cloneNode(true) as HTMLElement;
        shown.querySelectorAll(".backup-narrow").forEach((e) => {
          e.remove();
        });
        return shown.textContent;
      }),
    );
}

/**
 * A source on AWS with its standby current: applied 45 seconds ago against the region's
 * 30-minute target, its locked backups 25 minutes old against an hourly snapshot and reaching
 * the 35 days configured, and this deployment the one in charge.
 */
function standbyChecks(
  fields: {
    state?: BackupCheck["state"];
    note?: string;
    target?: number;
    reason?: BackupCheck["reason"];
    applied?: number;
    lockedEvery?: number;
    lockedAge?: number;
  } = {},
): BackupCheck[] {
  const applied = fields.applied ?? 45;
  const lockedAge = fields.lockedAge ?? 1500;
  return [
    check({
      key: "recovery_standby",
      label: "Recovery standby",
      state: fields.state ?? "good",
      note: fields.note ?? "Current.",
      at: ago(applied),
      measured: fields.reason ? null : applied,
      reason: fields.reason ?? null,
      target: fields.target ?? 1800,
    }),
    check({
      key: "standby_recovery_window",
      label: "Locked recovery window",
      note: "As long as configured.",
      measured: 35,
      target: 35,
      unit: "days",
    }),
    check({
      key: "standby_locked_backup",
      label: "Newest locked database copy",
      note: "Within its interval.",
      at: ago(lockedAge),
      measured: lockedAge,
      target: fields.lockedEvery ?? 3600,
    }),
    check({
      key: "recovery_authority",
      label: "Recovery authority",
      note: "This deployment is the current writer.",
      at: ago(20),
    }),
  ];
}

describe("backup health's words", () => {
  it("says each reading and target in the unit that reads best", () => {
    expect([
      duration(45),
      duration(60),
      duration(780),
      duration(7200),
      duration(86400 * 34),
    ]).toEqual(["45 seconds", "1 minute", "13 minutes", "2 hours", "34 days"]);
    const standby = check({ key: "recovery_standby", label: "", measured: 780, target: 1800 });
    expect([reading(standby), target(standby), atLabel(standby)]).toEqual([
      "13 minutes behind",
      "Within 30 minutes",
      "Last applied",
    ]);
    const drill = check({
      key: "restore_drill",
      label: "",
      measured: 86400 * 34,
      target: 86400 * 90,
    });
    expect([reading(drill), target(drill)]).toEqual(["34 days ago", "Every 90 days"]);
    const failed = check({
      key: "failed_backups",
      label: "",
      measured: 2,
      target: 0,
      unit: "count",
    });
    expect([reading(failed), target(failed)]).toEqual(["2 failed", "None"]);
    const window = check({
      key: "recovery_window",
      label: "",
      measured: 30,
      target: 35,
      unit: "days",
    });
    expect([reading(window), target(window)]).toEqual(["30 days", "At least 35 days"]);
    expect(reading(check({ key: "database", label: "" }))).toBeNull();
    const files = check({ key: "backup_files", label: "", measured: 412, unit: "count" });
    expect([reading(files), target(files), hasTarget(files), atLabel(files)]).toEqual([
      "412 versions",
      null,
      false,
      "Taken",
    ]);
    expect(reading(check({ key: "backup_keys", label: "" }))).toBe("In the latest point");
    expect(reading(check({ key: "backup_copy", label: "", state: "warning" }))).toBe(
      "On this machine",
    );
    const failedTest = check({ key: "restore_drill", label: "", alert: "restore_test_failed" });
    expect(atLabel(failedTest)).toBe("Failed");
    expect([every(15), every(60), every(360), every(1440)]).toEqual([
      "every 15 minutes",
      "every hour",
      "every 6 hours",
      "every day",
    ]);
    expect(kept({ hourly: 48, daily: 35, weekly: 0, monthly: 24 })).toBe(
      "48 hourly, 35 daily and 24 monthly points",
    );
    expect(kept({ hourly: 0, daily: 0, weekly: 0, monthly: 0 })).toBe("Only the latest point");
    const test = {
      at: ago(3600),
      result: "passed" as const,
      duration_seconds: 192,
      data_until: "2026-12-06T13:58:45Z",
      point_taken_at: "2026-12-06T14:00:00Z",
      files_checked: 412,
      stage: null,
      message: null,
    };
    expect(testOutcome(test)).toBe(
      "passed in 3 minutes and checked 412 files; its data reached 1 minute before the point was taken",
    );
    expect(
      testOutcome({
        ...test,
        result: "failed",
        stage: "files",
        message: "Restic couldn’t read pack 5f2c from the NAS.",
      }),
    ).toBe("failed while restoring the files: Restic couldn’t read pack 5f2c from the NAS");
    expect(
      tally([
        check({ key: "a", label: "", state: "failing" }),
        check({ key: "b", label: "", state: "unknown" }),
        check({ key: "c", label: "", state: "warning" }),
        check({ key: "d", label: "", state: "warning" }),
      ]),
    ).toBe("1 failing, 1 can’t be read and 2 warnings");
  });

  it("says the standby's facts in words, without a target, and its machinery plainly", () => {
    const authority = (state: BackupCheck["state"]) =>
      check({ key: "recovery_authority", label: "Recovery authority", state });
    expect([
      reading(authority("good")),
      reading(authority("failing")),
      reading(authority("unknown")),
      atLabel(authority("good")),
      hasTarget(authority("good")),
    ]).toEqual(["This deployment is in charge", "Replaced by recovery", null, "Checked", false]);
    const space = (measured: number) =>
      check({ key: "standby_wal", label: "Space held for the standby", unit: "percent", measured });
    expect([reading(space(10)), reading(space(56)), reading(space(80))]).toEqual([
      "10% of reserve used",
      "56% of reserve used",
      "80% of reserve used",
    ]);
    expect(hasTarget(space(56))).toBe(false);
    const pace = check({ key: "standby_apply", label: "Standby keeping up", state: "warning" });
    expect([reading(pace), hasTarget(pace)]).toEqual(["Slower than this database", false]);
    // The source database's own point-in-time recovery is restorable to a time.
    expect(atLabel(check({ key: "database", label: "" }))).toBe("Restorable to");
  });

  it("puts the standby's locked backups with it, and leaves them alone without one", () => {
    const own = [
      check({ key: "database", label: "" }),
      check({ key: "locked_files", label: "" }),
      check({ key: "recovery_window", label: "" }),
    ];
    expect(standbySplit(own)).toEqual({ own, standby: [] });
    const standby = check({ key: "recovery_standby", label: "" });
    const authority = check({ key: "recovery_authority", label: "" });
    const split = standbySplit([
      ...own,
      check({ key: "standby_recovery_window", label: "" }),
      check({ key: "standby_locked_backup", label: "" }),
      standby,
      authority,
    ]);
    expect(split.own).toEqual(own);
    expect(split.standby.map((c) => c.key)).toEqual([
      "standby_recovery_window",
      "standby_locked_backup",
      "recovery_standby",
      "recovery_authority",
    ]);
  });

  it("leaves a good standby, or a warning without an alert, to the server's words", () => {
    const current = check({ key: "recovery_standby", label: "", note: "Current, verifying." });
    expect(standbyGuide(current, "aws")).toBeNull();
    const fence = check({
      key: "recovery_standby",
      label: "",
      state: "warning",
      note: "Paused while a release is applied. Recovery can use the point verified before it.",
    });
    expect(standbyGuide(fence, "aws")).toBeNull();
    // Not the standby's: the database's own checks keep their notes.
    const database = check({ key: "database", label: "", state: "failing", alert: "pitr_unknown" });
    expect(standbyGuide(database, "aws")).toBeNull();
  });
});

describe("Admin → Backup health", () => {
  it("keeps pending first readings neutral and counts only the unreadable check", async () => {
    const records = check({
      key: "record_verification",
      label: "Record verification",
      state: "pending",
      note: "The first record check hasn't run yet. It's overdue if it hasn't finished 8 days after Iki was installed.",
      target: 8 * 86400,
    });
    const audit = check({
      key: "audit_drain",
      label: "Audit publisher",
      state: "pending",
      note: "Nothing has been recorded yet, so nothing has gone to the independent audit log. The first event goes as soon as anything is recorded.",
      target: 300,
    });
    const missing = check({ key: "database", label: "Database recovery point", state: "unknown" });
    expect(tally([records, audit])).toBe("");
    answer("GET /api/v1/backup-health", health({ checks: [records, audit, missing] }));
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const summary = await screen.findByRole("status", { name: "Summary" });
    expect(summary).toHaveTextContent("1 can’t be read.");
    expect(screen.getAllByText("Not yet", { selector: ".badge-muted" })).toHaveLength(4);
    expect(rows().slice(0, 2)).toEqual([
      [records.label + records.note, "Not yet", "No reading", "Within 8 days"],
      [audit.label + audit.note, "Not yet", "No reading", "Within 5 minutes"],
    ]);
  });

  it("shows the last check and its counts while the next check is interrupted", async () => {
    const note =
      "Last check took 9 seconds. 512 checked, 0 mismatched, 0 unavailable. Interrupted after 500 records.";
    const result = check({
      key: "record_verification",
      label: "Record verification",
      state: "warning",
      note,
      at: ago(86400),
      measured: 86400,
      target: 8 * 86400,
      alert: "records_interrupted",
    });
    answer("GET /api/v1/backup-health", health({ checks: [result] }));
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const row = await screen.findByRole("row", { name: /Record verification/ });
    expect(row).toHaveTextContent(note);
    expect(row).toHaveTextContent("24 hours ago");
    expect(row).toHaveTextContent("Within 8 days");
    expect(row).toHaveTextContent("Completed");
  });
  it("shows a standby behind its target as failing, since when, beside the checks that pass", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({
        checks: [
          check({
            key: "database",
            label: "Database recovery point",
            note: "Within its target of 5 minutes.",
            at: ago(120),
            measured: 120,
            target: 300,
          }),
          check({
            key: "restore_drill",
            label: "Last verified restore drill",
            note: "Within 90 days.",
            at: ago(86400 * 34),
            measured: 86400 * 34,
            target: 86400 * 90,
          }),
          check({
            key: "recovery_standby",
            label: "Recovery standby",
            state: "failing",
            note: BEHIND,
            at: ago(2040),
            measured: 2040,
            target: 1800,
            alert: "standby_rpo",
          }),
          check({
            key: "recovery_authority",
            label: "Recovery authority",
            note: "This deployment is the current writer.",
            at: ago(20),
          }),
        ],
        alerts: [
          {
            code: "standby_rpo",
            severity: "critical",
            message: "The recovery standby is over 30 minutes behind.",
            since: ago(3 * 3600),
          },
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const summary = await screen.findByRole("status", { name: "Summary" });
    expect(summary).toHaveTextContent("Backups need attention now");
    expect(summary).toHaveTextContent("1 failing.");
    expect(summary).toHaveTextContent("Iki read AWS");
    const [database, drill] = rows();
    expect(database?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^2 minutes behindRestorable to /),
      "Within 5 minutes",
    ]);
    const [standby, authority] = rows("Recovery standby");
    expect(standby?.[0]).toContain(
      "The standby is more than 30 minutes behind this database. If this region were lost now, " +
        "more recent work would be lost than the target allows.",
    );
    expect(standby?.[0]).toContain("First seen 3 hours ago");
    expect(standby?.[0]).toContain("What to do: If it doesn’t catch up within a few minutes");
    expect(standby?.[0]).toContain(`Details${BEHIND}`);
    expect(standby?.slice(1, 4)).toEqual([
      "Failing",
      expect.stringMatching(/^34 minutes behindLast applied /),
      "Within 30 minutes",
    ]);
    expect(authority?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^This deployment is in chargeChecked /),
      "No target",
    ]);
    expect(drill?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^34 days ago/),
      "Every 90 days",
    ]);
    for (const badge of screen.getAllByText("Failing")) expect(badge).toHaveClass("badge-bad");
  });

  it("shows a current standby's last applied point, its locked backups apart, and who's in charge", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({
        checks: [
          check({
            key: "database",
            label: "Database recovery point",
            note: "Within its target of 5 minutes.",
            at: ago(120),
            measured: 120,
            target: 300,
          }),
          check({
            key: "locked_files",
            label: "Locked file replication lag",
            note: "Within its target of 15 minutes.",
            measured: 40,
            target: 900,
          }),
          ...standbyChecks(),
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const summary = await screen.findByRole("status", { name: "Summary" });
    expect(summary).toHaveTextContent("Backups are within their targets");
    const checks = screen.getByRole("region", { name: "Checks" });
    expect(checks).toHaveTextContent(
      "Read from AWS: the RDS database’s own point-in-time recovery, its backup events, and " +
        "the files’ replication metrics in CloudWatch. The recovery account reports on the " +
        "standby below.",
    );
    expect(checks).not.toHaveTextContent(/read replica|copy in the other region|copied there/);
    // The database's own point-in-time recovery and locked files stay this deployment's.
    expect(rows().map((r) => r[0])).toEqual([
      expect.stringMatching(/^Database recovery point/),
      expect.stringMatching(/^Locked file replication lag/),
    ]);
    const card = screen.getByRole("region", { name: "Recovery standby" });
    expect(card).toHaveTextContent(
      "in a separate recovery account that this deployment’s administrators can’t change or delete",
    );
    expect(card).toHaveTextContent("The standby also keeps locked backups, every hour,");
    const [standby, window, locked, authority] = rows("Recovery standby");
    expect(standby?.[0]).toBe("Recovery standbyCurrent.");
    expect(standby?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^45 seconds behindLast applied /),
      "Within 30 minutes",
    ]);
    expect(window?.slice(1, 4)).toEqual(["Good", "35 days", "At least 35 days"]);
    expect(locked?.[0]).toMatch(/^Newest locked database copy/);
    expect(locked?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^25 minutes oldTaken /),
      "Within 60 minutes",
    ]);
    expect(authority?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^This deployment is in chargeChecked /),
      "No target",
    ]);
    expect(within(card).queryByText("What to do:")).toBeNull();
    // Its machinery is named only inside the disclosure, closed until asked for.
    const how = within(card).getByText("How the standby works");
    expect(how.closest("details")).not.toHaveAttribute("open");
    expect(how.closest("details")).toHaveTextContent("logical-replication subscriber");
    const outside = card.cloneNode(true) as HTMLElement;
    outside.querySelectorAll("details").forEach((d) => {
      d.remove();
    });
    expect(outside.textContent).not.toMatch(/subscriber|slot|WAL|replication/i);
  });

  it("shows Google Cloud's standby against 5 minutes, verifying after a reseed", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({
        source: "gcp",
        checks: standbyChecks({
          target: 300,
          note: "Current, verifying.",
          lockedEvery: 21_600,
          lockedAge: 4 * 3600,
        }),
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const card = await screen.findByRole("region", { name: "Recovery standby" });
    expect(screen.getByRole("region", { name: "Checks" })).toHaveTextContent(
      "The recovery project reports on the standby below.",
    );
    expect(card).toHaveTextContent("in a separate recovery project");
    expect(card).toHaveTextContent("locked backups, every six hours,");
    const [standby, , locked] = rows("Recovery standby");
    expect(standby?.[0]).toBe("Recovery standbyCurrent, verifying.");
    expect(standby?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^45 seconds behindLast applied /),
      "Within 5 minutes",
    ]);
    expect(locked?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^4 hours oldTaken /),
      "Within 6 hours",
    ]);
  });

  it("shows a planned fence for a release as a warning, at its verified point", async () => {
    const fence =
      "Paused while a release is applied. Recovery can use the point verified before it.";
    answer(
      "GET /api/v1/backup-health",
      health({
        checks: standbyChecks({ state: "warning", note: fence, reason: "release", applied: 240 }),
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    expect(await screen.findByRole("status", { name: "Summary" })).toHaveTextContent("1 warning.");
    const [standby] = rows("Recovery standby");
    expect(standby?.[0]).toBe(`Recovery standby${fence}`);
    expect(standby?.slice(1, 4)).toEqual([
      "Warning",
      expect.stringMatching(/^Verified cutoff /),
      "Within 30 minutes",
    ]);
  });

  /**
   * Every reason the standby is degraded, unknown or at risk, as its alert names it: the
   * check, its state, what the page says it means, and the start of what to do.
   */
  const REASONS: [string, string, BackupCheck["state"], string, string][] = [
    [
      "standby_observer_stale",
      "recovery_standby",
      "unknown",
      "The recovery account hasn’t reported on the standby recently, so how current it is isn’t known.",
      "Ask your recovery administrators to check that the standby’s monitor in the recovery account is running.",
    ],
    [
      "standby_heartbeat_missing",
      "recovery_standby",
      "unknown",
      "The standby isn’t receiving the check-in this deployment sends every 30 seconds",
      "Check that this deployment’s recovery poller, which sends the check-in, is running.",
    ],
    [
      "standby_apply_stalled",
      "recovery_standby",
      "failing",
      "The standby has stopped applying changes from this database, so it falls further behind.",
      "Ask your recovery administrators to check the standby for errors. If it can’t resume, they rebuild it from a fresh copy of this database (a reseed).",
    ],
    [
      "standby_relation_missing",
      "recovery_standby",
      "failing",
      "A table in this database isn’t reaching the standby, so the standby is missing its data.",
      "Ask your recovery administrators to rebuild it from a fresh copy of this database (a reseed).",
    ],
    [
      "standby_slot_lost",
      "recovery_standby",
      "failing",
      "This database stopped keeping changes the standby hadn’t received.",
      "Until then, recovering from it would lose the changes made after its last applied point.",
    ],
    [
      "standby_schema_mismatch",
      "recovery_standby",
      "failing",
      "The standby’s tables don’t match this database’s, usually because a release didn’t finish on the standby.",
      "Ask your recovery administrators to finish the release on the standby, or to rebuild it",
    ],
    [
      "standby_degraded",
      "recovery_standby",
      "failing",
      "The standby can’t be trusted until it’s rebuilt. Recovering now would use its last verified point.",
      "This deployment keeps working meanwhile.",
    ],
    [
      "standby_unknown",
      "recovery_standby",
      "unknown",
      "Iki can’t tell how current the standby is.",
      "Ask your recovery administrators to check that the standby and its monitor in the recovery account are running.",
    ],
    [
      "standby_rpo",
      "recovery_standby",
      "failing",
      "The standby is more than 30 minutes behind this database.",
      "ask your recovery administrators whether the standby is disconnected or needs more capacity.",
    ],
    [
      "standby_disconnected",
      "recovery_standby",
      "warning",
      "The standby isn’t connected to this database. It’s already behind its target.",
      "If it stays disconnected, ask your recovery administrators to check the connection between the two.",
    ],
    [
      "standby_fence_overdue",
      "recovery_standby",
      "warning",
      "The standby has been paused for a release for longer than planned.",
      "Ask whoever is running the release to finish it or roll it back",
    ],
    [
      "standby_falling_behind",
      "standby_apply",
      "warning",
      "The standby is applying changes more slowly than this database makes them",
      "Ask your recovery administrators to give the standby more capacity.",
    ],
    [
      "standby_wal_warning",
      "standby_wal",
      "warning",
      "This database is holding over half the space it sets aside for changes the standby hasn’t received yet.",
      "If the space fills, the standby has to be rebuilt.",
    ],
    [
      "standby_wal_critical",
      "standby_wal",
      "failing",
      "Once it’s full they’re discarded, and the standby has to be rebuilt.",
      "Ask your recovery administrators to reconnect the standby now.",
    ],
    [
      "recovery_authority_unknown",
      "recovery_authority",
      "unknown",
      "Iki can’t read the record in the recovery account that says which deployment is in charge. This deployment keeps working.",
      "Ask your recovery administrators to check that this deployment can still read its recovery record.",
    ],
  ];

  it.each(REASONS)("says what %s means and what to do", async (alert, key, state, says, next) => {
    const note = `The server’s own words for ${alert}.`;
    const reason = check({
      key,
      label:
        {
          recovery_standby: "Recovery standby",
          standby_apply: "Standby keeping up",
          standby_wal: "Space held for the standby",
          recovery_authority: "Recovery authority",
        }[key] ?? key,
      state,
      note,
      alert,
      ...(key === "recovery_standby" ? { at: ago(2040), measured: 2040, target: 1800 } : {}),
    });
    answer(
      "GET /api/v1/backup-health",
      health({
        checks: [reason],
        alerts: [{ code: alert, severity: "warning", message: note, since: ago(600) }],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const card = await screen.findByRole("region", { name: "Recovery standby" });
    const [row] = rows("Recovery standby");
    expect(row?.[0]).toContain(says);
    expect(row?.[0]).toContain("First seen 10 minutes ago");
    expect(within(card).getByText("What to do:").parentElement).toHaveTextContent(next);
    // The server's own words, which may name its machinery, wait behind "Details".
    const details = within(card).getByText("Details").closest("details");
    expect(details).toHaveTextContent(note);
    expect(details).not.toHaveAttribute("open");
    expect(row?.[1]).toBe(
      {
        good: "Good",
        warning: "Warning",
        failing: "Failing",
        unknown: "Can’t be read",
        pending: "Not yet",
      }[state],
    );
    // The state is in words, not only colour, and its machinery isn't in the check's name.
    expect(row?.[0]?.split("Details")[0]).not.toMatch(/WAL|slot|subscri/);
  });

  it("says a replaced deployment is read-only, and to use the recovered one", async () => {
    const replaced = "This deployment was replaced by recovery. It is read-only.";
    answer(
      "GET /api/v1/backup-health",
      health({
        checks: [
          check({
            key: "recovery_authority",
            label: "Recovery authority",
            state: "failing",
            note: replaced,
            at: ago(15),
          }),
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    await screen.findByRole("region", { name: "Recovery standby" });
    const [authority] = rows("Recovery standby");
    expect(authority?.[0]).toContain(
      "Recovery administrators have moved this deployment’s work to its standby. This " +
        "deployment is read-only now: it refuses changes and starts no new work.",
    );
    expect(authority?.[0]).toContain(
      "What to do: Use the recovered deployment instead. Ask your recovery administrators for its address.",
    );
    expect(authority?.[0]).toContain(`Details${replaced}`);
    expect(authority?.slice(1, 4)).toEqual([
      "Failing",
      expect.stringMatching(/^Replaced by recoveryChecked /),
      "No target",
    ]);
  });

  it("gives a reason it has no words for the server's note and a next step", async () => {
    const note = "The standby reported an error Iki doesn’t know yet.";
    answer(
      "GET /api/v1/backup-health",
      health({
        checks: [
          check({
            key: "recovery_standby",
            label: "Recovery standby",
            state: "unknown",
            note,
            alert: "standby_new_reason",
          }),
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const card = await screen.findByRole("region", { name: "Recovery standby" });
    const [standby] = rows("Recovery standby");
    expect(standby?.[0]).toContain(note);
    expect(standby?.[0]).toContain(
      "What to do: Ask your recovery administrators, who look after the standby in the recovery account.",
    );
    expect(standby?.[2]).toBe("No reading");
    // The note is already shown, so there are no details to open.
    expect(within(card).queryByText("Details")).toBeNull();
  });

  it("keeps a deployment without a standby to its own checks", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({
        checks: [
          check({ key: "database", label: "Database recovery point", target: 300 }),
          check({ key: "locked_files", label: "Locked file replication lag", target: 900 }),
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    await screen.findByRole("status", { name: "Summary" });
    expect(rows().map((r) => r[0])).toEqual([
      "Database recovery point",
      "Locked file replication lag",
    ]);
    expect(screen.queryByRole("region", { name: "Recovery standby" })).toBeNull();
    expect(screen.getByRole("region", { name: "Checks" })).not.toHaveTextContent("standby");
  });

  it("says plainly that the single-machine installer has no backups yet", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({
        source: "installer",
        observed_at: null,
        observation: "not_collected",
        pitr: "disabled",
        checks: [
          check({
            key: "database",
            label: "Database recovery point",
            state: "failing",
            note: "No backups are configured: run the installer’s backup configure command on the server.",
            target: 300,
            alert: "backups_not_configured",
          }),
          check({
            key: "restore_drill",
            label: "Last verified restore drill",
            state: "warning",
            note: "No verified restore drill is recorded.",
            target: 86400 * 90,
            alert: "restore_drill_due",
          }),
        ],
        alerts: [
          { code: "backups_not_configured", severity: "critical", message: "", since: null },
          { code: "restore_drill_due", severity: "warning", message: "", since: null },
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    expect(await screen.findByText("No backups are configured yet.")).toBeVisible();
    expect(screen.getByRole("status", { name: "Summary" })).toHaveTextContent(
      "1 failing and 1 warning.",
    );
    expect(rows().map((r) => r.slice(1, 3))).toEqual([
      ["Failing", "No reading"],
      ["Warning", "No reading"],
    ]);
    expect(screen.getByRole("region", { name: "Checks" })).toHaveTextContent(
      "sudo python3 -IB install.py backup configure",
    );
    expect(screen.queryByRole("region", { name: "Backups" })).toBeNull();
  });

  it("shows where the installer backs up, how often, and a failed restore test", async () => {
    const failed =
      "The latest restore test failed while restoring the files: Restic couldn’t read pack 5f2c.";
    answer(
      "GET /api/v1/backup-health",
      health({
        source: "installer",
        observed_at: null,
        observation: "not_collected",
        pitr: "disabled",
        checks: [
          check({
            key: "database",
            label: "Database recovery point",
            note: "A recovery point is taken every 1 hour; this one is within its target.",
            at: ago(239),
            measured: 239,
            target: 5400,
          }),
          check({
            key: "backup_files",
            label: "Files in the latest recovery point",
            note: "412 file versions (1.2 GiB), 3 new.",
            at: ago(240),
            measured: 412,
            unit: "count",
          }),
          check({ key: "backup_keys", label: "Keys to read it back", note: "Held." }),
          check({
            key: "backup_copy",
            label: "Copy off this machine",
            note: `Backups go to ${NAS}.`,
          }),
          check({
            key: "restore_drill",
            label: "Last verified restore drill",
            state: "failing",
            note: failed,
            at: ago(7200),
            measured: 86400 * 8,
            target: 86400 * 8,
            alert: "restore_test_failed",
          }),
        ],
        alerts: [
          {
            code: "restore_test_failed",
            severity: "critical",
            message: "The latest restore test failed.",
            since: ago(7000),
          },
        ],
        installer_backups: installerBackups({
          last_restore_test: {
            at: ago(7200),
            result: "failed",
            duration_seconds: 95,
            data_until: null,
            point_taken_at: ago(9000),
            files_checked: null,
            stage: "files",
            message: "Restic couldn’t read pack 5f2c.",
          },
        }),
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const summary = await screen.findByRole("status", { name: "Summary" });
    expect(summary).toHaveTextContent("Backups need attention now");
    expect(screen.getByRole("region", { name: "Checks" })).toHaveTextContent(
      `Backed up by the single-machine installer to ${NAS}`,
    );
    const [, files, keys, copy, drill] = rows();
    expect(files?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^412 versions/),
      "No target",
    ]);
    expect(keys?.slice(1, 4)).toEqual(["Good", "In the latest point", "No target"]);
    expect(copy?.slice(1, 4)).toEqual(["Good", "Off this machine", "No target"]);
    expect(drill?.[0]).toContain(failed);
    expect(drill?.[2]).toContain("Failed");
    const card = screen.getByRole("region", { name: "Backups" });
    const terms = within(card)
      .getAllByRole("term")
      .map((t) => t.textContent);
    expect(terms).toEqual([
      "Where",
      "Schedule",
      "Keeps",
      "Latest point",
      "Restore test",
      "Recovery kit",
    ]);
    expect(card).toHaveTextContent(`${NAS}, off this machine`);
    expect(card).toHaveTextContent("A recovery point every hour");
    expect(card).toHaveTextContent("48 hourly, 35 daily, 26 weekly and 24 monthly points: 61 now");
    expect(card).toHaveTextContent("412 file versions (1.2 GiB)");
    expect(card).toHaveTextContent("Every 7 days.");
    expect(card).toHaveTextContent(
      "failed while restoring the files: Restic couldn’t read pack 5f2c.",
    );
    expect(card).toHaveTextContent("Keep it off this machine");
  });

  it("names a failed last run and backups kept on the machine itself", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({
        source: "installer",
        observation: "not_collected",
        checks: [],
        alerts: [],
        installer_backups: installerBackups({
          target: { kind: "disk", location: "/srv/iki-backup", on_this_machine: true },
          last_run: {
            at: ago(120),
            result: "failed",
            stage: "target",
            message: "/srv/iki-backup has 2.1 GiB free; the backup needs about 3.4 GiB.",
          },
          restore_test_every_days: null,
        }),
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const card = await screen.findByRole("region", { name: "Backups" });
    expect(card).toHaveTextContent("/srv/iki-backup, on this machine’s own disks");
    expect(card).toHaveTextContent(
      "Failed 2 minutes ago: /srv/iki-backup has 2.1 GiB free; the backup needs about 3.4 GiB.",
    );
    expect(card).toHaveTextContent("Only when run on the server. None has run yet.");
  });

  it("says a deployment's protection can't be read, and why", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({
        source: "unknown",
        observed_at: null,
        observation: "not_collected",
        pitr: "unknown",
        checks: [
          check({
            key: "database",
            label: "Database recovery point",
            state: "unknown",
            note: "The latest time the database can be restored to can’t be read.",
            target: 300,
            alert: "pitr_unknown",
          }),
        ],
        alerts: [{ code: "pitr_unknown", severity: "critical", message: "", since: null }],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    for (const badge of await screen.findAllByText("Can’t be read")) {
      expect(badge).toHaveClass("badge-bad");
    }
    expect(screen.getByRole("status", { name: "Summary" })).toHaveTextContent(
      "Backups need attention now1 can’t be read.",
    );
    expect(screen.getByRole("region", { name: "Checks" })).toHaveTextContent(
      "This deployment doesn’t say where its backups are, so Iki can’t read them.",
    );
  });

  it("says when the collector's readings are too old to trust", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({ observed_at: ago(25 * 60), observation: "stale", checks: [], alerts: [] }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    expect(await screen.findByRole("status", { name: "Summary" })).toHaveTextContent(
      "Iki last read AWS 25 minutes ago. Readings over 10 minutes old aren’t trusted",
    );
  });
});

describe("the frames of a replaced deployment", () => {
  const replaced = "This deployment was replaced by recovery. It is read-only.";

  function readOnly() {
    const meta = document.createElement("meta");
    meta.name = "iki-read-only-reason";
    meta.content = replaced;
    document.head.append(meta);
  }

  it("shows the read-only banner with recovery's reason above Backup health", async () => {
    readOnly();
    answer("GET /api/v1/backup-health", health({ checks: standbyChecks() }));
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    const main = screen.getByRole("main");
    const banner = within(main).getByText("Read-only mode").closest('[role="status"]');
    expect(banner).toHaveTextContent(`Read-only mode ${replaced}`);
    // Above the page, in the admin area's own frame.
    expect(screen.getByRole("navigation", { name: "Admin" })).toBeInTheDocument();
    expect(main.firstElementChild).toBe(banner);
  });

  it("shows it on the rest of Iki's pages too", async () => {
    readOnly();
    answer("GET /api/v1/projects", page([]));
    signedIn();
    await renderApp("/projects/");
    const banner = within(screen.getByRole("main"))
      .getByText("Read-only mode")
      .closest('[role="status"]');
    expect(banner).toHaveTextContent(`Read-only mode ${replaced}`);
  });

  it("shows no banner while this deployment is in charge", async () => {
    answer("GET /api/v1/backup-health", health({ checks: standbyChecks() }));
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    expect(screen.queryByText("Read-only mode")).toBeNull();
  });
});
