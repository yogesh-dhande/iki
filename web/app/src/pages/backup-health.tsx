/**
 * Admin → Backup health (ADR 0366): for Org Admins, each reading of the deployment's backups
 * against its target, in words: the latest time the database can be restored to, its copy in
 * the other region, failed backups, the files' replication and the last verified restore drill,
 * each good, a warning, failing, or one Iki can't read. A deployment with no point-in-time
 * recovery, whose protection can't be read, or installed by the single-machine installer before
 * it backs anything up, says so here rather than looking healthy.
 */

import { useSuspenseQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import {
  atLabel,
  backupHealthQuery,
  overall,
  reading,
  STATE_TONE,
  tally,
  target,
  type BackupCheck,
  type BackupHealth,
} from "../backup-health";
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
function Source({ health }: { health: BackupHealth }) {
  let text: ReactNode;
  switch (health.source) {
    case "aws":
      text =
        "Read from AWS: the RDS database, its copy in the other region (its automated " +
        "backups copied there, and its read replica if it has one), its backup events, and " +
        "the replication metrics in CloudWatch.";
      break;
    case "gcp":
      text =
        "Read from Google Cloud: the Cloud SQL database, its replica in the other region, its " +
        "backup runs, and the files bucket’s replication in Cloud Monitoring.";
      break;
    case "installer":
      text = (
        <>
          <strong>No backups are configured yet.</strong> This deployment was installed with the
          single-machine installer, which doesn’t back Iki up yet: its backups and verified restores
          come in a later release. Until then nothing here can restore lost data: don’t keep the
          only copy of records you must retain on this machine.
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

function CheckRow({ check, since }: { check: BackupCheck; since: string | null | undefined }) {
  const read = reading(check);
  const goal = target(check);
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
        <span className="backup-check-note">{check.note}</span>
        {since && check.state !== "good" ? (
          <span className="backup-check-note">
            First seen <RelativeTime value={since} />
          </span>
        ) : null}
      </th>
      <td className="backup-wide">{badge}</td>
      <td>
        {read ?? <span className="muted">No reading</span>}
        {check.at ? (
          <span className="backup-check-note">
            {atLabel(check)} <When value={check.at} />
          </span>
        ) : null}
        {goal ? <span className="backup-narrow backup-check-note">Target: {goal}</span> : null}
      </td>
      <td className="backup-wide">{goal ?? <span className="muted">None set</span>}</td>
    </tr>
  );
}

export function BackupHealthPage() {
  usePageTitle("Backup health");
  const health = useSuspenseQuery(backupHealthQuery).data;
  const since = new Map(health.alerts.map((a) => [a.code, a.since]));
  return (
    <>
      <PageHeader title="Backup health" />
      <Summary health={health} />
      <section className="card card-wide" aria-labelledby="backup-checks">
        <h2 className="section-title" id="backup-checks">
          Checks
        </h2>
        <Source health={health} />
        <div className="table-scroll">
          <table className="table backup-checks" aria-labelledby="backup-checks">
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
              {health.checks.map((check) => (
                <CheckRow
                  key={check.key}
                  check={check}
                  since={check.alert ? since.get(check.alert) : undefined}
                />
              ))}
            </tbody>
          </table>
        </div>
      </section>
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
