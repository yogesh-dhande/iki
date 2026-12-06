/**
 * Admin → Backup health (ADR 0366), against a fake API: each check with its state, reading
 * and target in words; a replica behind its target failing, since when; and deployments
 * whose backups can't be read, or that have none yet, saying so rather than looking healthy.
 */

import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  duration,
  reading,
  tally,
  target,
  type BackupCheck,
  type BackupHealth,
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
            note: "The single-machine installer doesn’t back the database up yet.",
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
