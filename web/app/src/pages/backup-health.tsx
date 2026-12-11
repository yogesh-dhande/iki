/**
 * Admin → Backup health (ADR 0366): for Org Admins, each reading of the deployment's backups
 * against its target, in words: the latest time the database can be restored to, failed
 * backups, the files' replication and the last verified restore drill, each good, a warning,
 * failing, or one Iki can't read. A cloud deployment's recovery standby (ADR 0377) has a card
 * of its own: how far behind this database it is against the region's target, its locked
 * backups, and whether this deployment is still the one in charge, with what to do when not. A deployment with no point-in-time
 * recovery, whose protection can't be read, or installed by the single-machine installer before
 * its backups are configured, says so here rather than looking healthy. With the installer's
 * backups (ADR 0360), it also says where they go, how often, how long they're kept, and how the
 * latest restore test went.
 */

import { useSuspenseQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import {
  atLabel,
  backupHealthQuery,
  duration,
  every,
  hasTarget,
  kept,
  overall,
  reading,
  recoveryHome,
  standbyGuide,
  standbySplit,
  STATE_TONE,
  tally,
  target,
  testOutcome,
  type BackupCheck,
  type BackupHealth,
  type InstallerBackups,
} from "../backup-health";
import { formatSize } from "../entities";
import { usePageTitle } from "../layout";
import { BACKUP_CHECK_STATE } from "../status-words";
import { PageHeader, RelativeTime } from "../ui";

const HEADLINE = {
  critical: "Backups need attention now",
  attention: "Backups need attention",
  clear: "Backups are within their targets",
} as const;

const ALERT_CLASS = {
  critical: "alert alert-error",
  attention: "alert alert-warning",
  clear: "alert alert-success",
} as const;

const PROVIDER: Record<string, string> = { aws: "AWS", gcp: "Google Cloud" };

function When({ value }: { value: string }) {
  return (
    <time dateTime={value}>
      {new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
    </time>
  );
}

/** How current the provider's readings are, in a sentence; null where none are read. */
function Freshness({ health }: { health: BackupHealth }) {
  const provider = PROVIDER[health.source] ?? health.source;
  const minutes = String(Math.round(health.stale_after_seconds / 60));
  if (health.observation === "current" && health.observed_at) {
    return (
      <p>
        Iki read {provider} <RelativeTime value={health.observed_at} />.
      </p>
    );
  }
  if (health.observation === "stale" && health.observed_at) {
    return (
      <p>
        Iki last read {provider} <RelativeTime value={health.observed_at} />. Readings over{" "}
        {minutes} minutes old aren’t trusted, so each shows as one Iki can’t read. Check that the
        backup-health collector is running.
      </p>
    );
  }
  if (health.observation === "never") {
    return (
      <p>
        Iki hasn’t read {provider} yet. The backup-health collector reads it every two minutes: if
        this lasts, check that it’s running and can reach {provider}.
      </p>
    );
  }
  return null;
}

/** Where the readings come from, or why there are none. */
function Source({ health, standby }: { health: BackupHealth; standby: boolean }) {
  let text: ReactNode;
  const below = standby ? ` The ${recoveryHome(health.source)} reports on the standby below.` : "";
  switch (health.source) {
    case "aws":
      text =
        "Read from AWS: the RDS database’s own point-in-time recovery, its backup events, and " +
        "the files’ replication metrics in CloudWatch." +
        below;
      break;
    case "gcp":
      text =
        "Read from Google Cloud: the Cloud SQL database’s own point-in-time recovery, its " +
        "backup runs, and the files bucket’s replication in Cloud Monitoring." +
        below;
      break;
    case "installer":
      text = health.installer_backups ? (
        <>
          Backed up by the single-machine installer to{" "}
          <code>{health.installer_backups.target.location}</code>, as it reports after each run and
          restore test. Change where and how often on the server with{" "}
          <code>sudo python3 -IB install.py backup configure</code>.
        </>
      ) : (
        <>
          <strong>No backups are configured yet.</strong> This deployment was installed with the
          single-machine installer. Until its backups are configured nothing can restore lost data:
          on the server, run <code>sudo python3 -IB install.py backup configure</code> with a disk,
          share or bucket to back up to.
        </>
      );
      break;
    case "disabled":
      text = (
        <>
          This deployment is declared to have no point-in-time recovery (
          <code>backupHealth.provider</code> is <code>disabled</code>). Its database can be restored
          only as far as your own backups reach.
        </>
      );
      break;
    default:
      text = (
        <>
          This deployment doesn’t say where its backups are, so Iki can’t read them. Set{" "}
          <code>backupHealth.provider</code> in its Helm values: <code>aws</code> or{" "}
          <code>gcp</code>, or <code>disabled</code> for one known to have no point-in-time
          recovery.
        </>
      );
  }
  return <p>{text}</p>;
}

function Summary({ health }: { health: BackupHealth }) {
  const state = overall(health);
  const counted = tally(health.checks);
  return (
    <div className={ALERT_CLASS[state]} role="status" aria-label="Summary">
      <p className="alert-title">{HEADLINE[state]}</p>
      {counted ? <p>{counted}.</p> : null}
      <Freshness health={health} />
    </div>
  );
}

function CheckRow({
  check,
  since,
  source,
}: {
  check: BackupCheck;
  since: string | null | undefined;
  source: string;
}) {
  const read = reading(check);
  const goal = target(check);
  const guide = standbyGuide(check, source);
  const badge = (
    <span className={`badge ${STATE_TONE[check.state]}`}>{BACKUP_CHECK_STATE[check.state]}</span>
  );
  // On a phone the state shows under the check's name and the target under the reading, in
  // two columns rather than four.
  return (
    <tr>
      <th scope="row">
        <span className="backup-check-label">{check.label}</span>
        <span className="backup-narrow backup-check-state">{badge}</span>
        <span className="backup-check-note">{guide ? guide.says : check.note}</span>
        {since && check.state !== "good" ? (
          <span className="backup-check-note">
            First seen <RelativeTime value={since} />
          </span>
        ) : null}
        {guide ? (
          <span className="backup-check-next">
            <strong>What to do:</strong> {guide.next}
          </span>
        ) : null}
        {guide && check.note && check.note !== guide.says ? (
          <details className="backup-check-details">
            <summary>Details</summary>
            <span className="backup-check-note">{check.note}</span>
          </details>
        ) : null}
      </th>
      <td className="backup-wide">{badge}</td>
      <td>
        {read ?? (check.reason && check.at ? null : <span className="muted">No reading</span>)}
        {check.at ? (
          <span className="backup-check-note">
            {atLabel(check)} <When value={check.at} />
          </span>
        ) : null}
        {goal ? <span className="backup-narrow backup-check-note">Target: {goal}</span> : null}
      </td>
      <td className="backup-wide">
        {goal ?? <span className="muted">{hasTarget(check) ? "None set" : "No target"}</span>}
      </td>
    </tr>
  );
}

/** A table of checks, as wide screens and phones each lay it out. */
function ChecksTable({
  checks,
  labelledBy,
  since,
  source,
}: {
  checks: BackupCheck[];
  labelledBy: string;
  since: Map<string, string | null>;
  source: string;
}) {
  return (
    <div className="table-scroll">
      <table className="table backup-checks" aria-labelledby={labelledBy}>
        <thead>
          <tr>
            <th scope="col">Check</th>
            <th scope="col" className="backup-wide">
              State
            </th>
            <th scope="col">Reading</th>
            <th scope="col" className="backup-wide">
              Target
            </th>
          </tr>
        </thead>
        <tbody>
          {checks.map((check) => (
            <CheckRow
              key={check.key}
              check={check}
              since={check.alert ? since.get(check.alert) : undefined}
              source={source}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** How often each cloud locks a copy of the standby. */
const LOCKED_EVERY: Record<string, string> = { aws: "every hour", gcp: "every six hours" };

/**
 * The recovery standby (ADR 0377): the database copy the recovery administrators own in the
 * other region, what it protects, its checks, and how it works for those who ask.
 */
function StandbyCard({
  health,
  checks,
  since,
}: {
  health: BackupHealth;
  checks: BackupCheck[];
  since: Map<string, string | null>;
}) {
  const home = recoveryHome(health.source);
  const cadence = LOCKED_EVERY[health.source];
  return (
    <section className="card card-wide" aria-labelledby="backup-standby">
      <h2 className="section-title" id="backup-standby">
        Recovery standby
      </h2>
      <p>
        A standby copy of this database runs in your other region, in a separate {home} that this
        deployment’s administrators can’t change or delete. Each change made here reaches it,
        normally within seconds. If this region is lost, your recovery administrators switch to the
        standby, with every change up to its last applied point.
      </p>
      <p>
        The standby also keeps locked backups{cadence ? `, ${cadence},` : ""} that nobody can delete
        early, to go back to an earlier point after a bad change or release. How recent the newest
        is and how far back they reach are checked on their own.
      </p>
      <ChecksTable
        checks={checks}
        labelledBy="backup-standby"
        since={since}
        source={health.source}
      />
      <details className="disclosure">
        <summary>How the standby works</summary>
        <p>
          The standby is a PostgreSQL logical-replication subscriber of this database, owned by the{" "}
          {home}. This database keeps a replication slot for it, holding the write-ahead log (WAL)
          the standby hasn’t confirmed, up to a reserve sized for at least 72 hours. The space
          warnings are at half and three quarters of that reserve.
        </p>
        <p>
          Every 30 seconds this deployment commits a heartbeat. The last applied point is the newest
          heartbeat the standby has durably applied, and its lag is measured from it. After a lost
          or invalidated slot, a failed release, or a checksum mismatch, recovery administrators
          reseed the standby from a point-in-time copy. It then shows as current and verifying until
          its checksums match this database’s.
        </p>
        <p>
          During a release the subscription pauses at a verified cutoff, a planned fence, and
          recovery can use that point until the release is verified on the standby.
        </p>
        <p>
          The recovery authority is a record in the {home} naming the deployment in charge. This
          deployment reads it every 30 seconds. Once it reads that it has been replaced, it stays
          read-only, even after a restart.
        </p>
      </details>
    </section>
  );
}

/** Where the installer's backups go, how often, how long they're kept, and how they're tested. */
function InstallerBackupsCard({ backups }: { backups: InstallerBackups }) {
  const point = backups.latest_point;
  const run = backups.last_run;
  const test = backups.last_restore_test;
  return (
    <section className="card card-wide" aria-labelledby="installer-backups">
      <h2 className="section-title" id="installer-backups">
        Backups
      </h2>
      <dl className="summary">
        <dt>Where</dt>
        <dd>
          <code className="backup-location">{backups.target.location}</code>,{" "}
          {backups.target.on_this_machine
            ? "on this machine’s own disks: they won’t survive losing it"
            : "off this machine"}
        </dd>
        <dt>Schedule</dt>
        <dd>A recovery point {every(backups.every_minutes)}</dd>
        <dt>Keeps</dt>
        <dd>
          {kept(backups.retention)}
          {backups.oldest_point_at ? (
            <>
              : {backups.points.toLocaleString("en-GB")} now, the oldest from{" "}
              <When value={backups.oldest_point_at} />
            </>
          ) : null}
        </dd>
        <dt>Latest point</dt>
        <dd>
          {point ? (
            <>
              <When value={point.taken_at} />: the database ({formatSize(point.database_bytes)}) and{" "}
              {point.files_versions.toLocaleString("en-GB")} file version
              {point.files_versions === 1 ? "" : "s"} ({formatSize(point.files_bytes)})
            </>
          ) : (
            <span className="muted">None taken yet</span>
          )}
        </dd>
        {run.result === "failed" ? (
          <>
            <dt>Last run</dt>
            <dd>
              Failed <RelativeTime value={run.at} />
              {run.message ? `: ${run.message}` : ""}
            </dd>
          </>
        ) : null}
        <dt>Restore test</dt>
        <dd>
          {backups.restore_test_every_days
            ? `Every ${duration(backups.restore_test_every_days * 86400)}`
            : "Only when run on the server"}
          .{" "}
          {test ? (
            <>
              The latest, <When value={test.at} />, {testOutcome(test)}.
            </>
          ) : (
            <span className="muted">None has run yet.</span>
          )}
        </dd>
        <dt>Recovery kit</dt>
        <dd>
          Issued <When value={backups.kit_issued_at} />. Keep it off this machine: without it the
          backups can’t be read.
        </dd>
      </dl>
    </section>
  );
}

export function BackupHealthPage() {
  usePageTitle("Backup health");
  const health = useSuspenseQuery(backupHealthQuery).data;
  const since = new Map(health.alerts.map((a) => [a.code, a.since]));
  const { own, standby } = standbySplit(health.checks);
  return (
    <>
      <PageHeader title="Backup health" />
      <Summary health={health} />
      <section className="card card-wide" aria-labelledby="backup-checks">
        <h2 className="section-title" id="backup-checks">
          Checks
        </h2>
        <Source health={health} standby={standby.length > 0} />
        <ChecksTable checks={own} labelledBy="backup-checks" since={since} source={health.source} />
      </section>
      {standby.length ? <StandbyCard health={health} checks={standby} since={since} /> : null}
      {health.installer_backups ? (
        <InstallerBackupsCard backups={health.installer_backups} />
      ) : null}
      <section className="card card-wide" aria-labelledby="backup-telling">
        <h2 className="section-title" id="backup-telling">
          How you’re told
        </h2>
        <p>
          Org Admins are told in Iki, and by email unless they turn it off, when a condition lasts
          five minutes, or ten for a warning; and again when the conditions end. The organization’s
          webhooks receive each as <code>backup_health.alerted</code> and{" "}
          <code>backup_health.cleared</code>, and where the chart’s monitoring is on, Prometheus
          alerts on the same conditions.
        </p>
        <p className="muted">
          The targets are the deployment’s <code>backupHealth.targets</code>. Choose how you’re told
          in <a href="/account/notifications/">your notification settings</a>.
        </p>
      </section>
    </>
  );
}
