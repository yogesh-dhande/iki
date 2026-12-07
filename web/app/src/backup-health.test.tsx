/**
 * Admin → Backup health (ADR 0366), against a fake API: each check with its state, reading
 * and target in words; a replica behind its target failing, since when; and deployments
 * whose backups can't be read, or that have none yet, saying so rather than looking healthy;
 * and the single-machine installer's backups (ADR 0360): where they go, how often, how long
 * they're kept, and a failed restore test as a failing check.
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
  tally,
  target,
  testOutcome,
  type BackupCheck,
  type BackupHealth,
  type InstallerBackups,
} from "./backup-health";
import { renderApp } from "./entity-fixtures";
import { answer, ME, signedIn } from "./test-server";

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
    database_replica: "measured",
    database_replica_restorable_at: null,
    database_replica_lag_seconds: null,
    database_backup_copy: "unavailable",
    database_backup_copy_restorable_at: null,
    database_backup_copy_lag_seconds: null,
    last_restore_drill_at: null,
    restore_drill_age_seconds: null,
    recovery_window_days: null,
    expected_recovery_window_days: null,
    locked_backup_at: null,
    locked_backup_age_seconds: null,
    locked_backup_interval_seconds: null,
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

const BEHIND = "The database’s copy in its other region is over 30 minutes behind.";

function rows(): string[][] {
  const table = screen.getByRole("table", { name: "Checks" });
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

describe("backup health's words", () => {
  it("says each reading and target in the unit that reads best", () => {
    expect([
      duration(45),
      duration(60),
      duration(780),
      duration(7200),
      duration(86400 * 34),
    ]).toEqual(["45 seconds", "1 minute", "13 minutes", "2 hours", "34 days"]);
    const replica = check({ key: "database_replica", label: "", measured: 780, target: 1800 });
    expect([reading(replica), target(replica)]).toEqual(["13 minutes behind", "Within 30 minutes"]);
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
});

describe("Admin → Backup health", () => {
  it("shows a replica behind its target as failing, since when, beside the checks that pass", async () => {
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
            key: "database_replica",
            label: "Database copy in the other region",
            state: "failing",
            note: BEHIND,
            at: ago(2040),
            measured: 2040,
            target: 1800,
            alert: "database_replica_lag",
          }),
          check({
            key: "restore_drill",
            label: "Last verified restore drill",
            note: "Within 90 days.",
            at: ago(86400 * 34),
            measured: 86400 * 34,
            target: 86400 * 90,
          }),
        ],
        alerts: [
          {
            code: "database_replica_lag",
            severity: "critical",
            message: BEHIND,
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
    const [database, replica, drill] = rows();
    expect(database?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^2 minutes behind/),
      "Within 5 minutes",
    ]);
    expect(replica?.[0]).toContain(BEHIND);
    expect(replica?.[0]).toContain("First seen 3 hours ago");
    expect(replica?.slice(1, 4)).toEqual([
      "Failing",
      expect.stringMatching(/^34 minutes behind/),
      "Within 30 minutes",
    ]);
    expect(drill?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^34 days ago/),
      "Every 90 days",
    ]);
    for (const badge of screen.getAllByText("Failing")) expect(badge).toHaveClass("badge-bad");
  });

  it("shows a read replica against 5 minutes, with the backups it falls back to", async () => {
    answer(
      "GET /api/v1/backup-health",
      health({
        database_backup_copy: "measured",
        checks: [
          check({
            key: "database_replica",
            label: "Database copy in the other region",
            note: "Within its target of 5 minutes.",
            at: ago(45),
            measured: 45,
            target: 300,
          }),
          check({
            key: "database_backup_copy",
            label: "Database backups in the other region",
            state: "warning",
            note: "The database’s backups in its other region are over 30 minutes behind.",
            at: ago(1980),
            measured: 1980,
            target: 1800,
            alert: "database_backup_copy_lag",
          }),
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/backup-health/");
    await screen.findByRole("status", { name: "Summary" });
    const [replica, backups] = rows();
    expect(replica?.slice(1, 4)).toEqual([
      "Good",
      expect.stringMatching(/^45 seconds behindRestorable to /),
      "Within 5 minutes",
    ]);
    expect(backups?.[0]).toContain("Database backups in the other region");
    expect(backups?.slice(1, 4)).toEqual([
      "Warning",
      expect.stringMatching(/^33 minutes behindRestorable to /),
      "Within 30 minutes",
    ]);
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
