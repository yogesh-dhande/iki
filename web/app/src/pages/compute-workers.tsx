/**
 * Compute → Workers (ADR 0043, 0112, 0348): every registered worker, what it can run, how it
 * proves who it is and whether it's online, and the tokens workers register with. Compute
 * admins approve a new machine once its key fingerprint matches the one it printed, or
 * reject it; release a quarantined one; revoke one (its jobs are retried elsewhere); change
 * a self-hosted one's labels and teams; make a token (shown once), and revoke one, with its
 * workers if it leaked. Each decision says why, for the audit log, which Auditors open from
 * the worker's row. Organization admins cap the approved self-hosted workers.
 *
 * Make token, the page's one primary action, comes first: the workers list answers late,
 * and below it would push the button down under a press. What the token form reads as its
 * tier is chosen (Slurm clusters, teams, projects) is drawn as it was while a press is on
 * (steady.ts), so nothing above Make token moves under one either.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import {
  queryOptions,
  keepPreviousData,
  useInfiniteQuery,
  useQuery,
  useSuspenseQuery,
  type QueryClient,
} from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useId, useState, type SubmitEvent } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";

import { iki, meQuery, problemOf, useApiMutation } from "../api";
import {
  capacityText,
  COMPUTE,
  OVERVIEW_POLL_MS,
  parseLabels,
  quotaScopesQuery,
  registrationsQuery,
  slurmClustersQuery,
  TIER_NAME,
  workersQuery,
  type Registration,
  type RegistrationCreated,
  type Worker,
  type WorkerFilter,
} from "../compute";
import { required, useForm } from "../forms";
import { narrowText } from "../lab-lists";
import { usePageTitle } from "../layout";
import { useSteady } from "../steady";
import {
  Button,
  CheckboxesField,
  CheckboxField,
  ConfirmDialog,
  CopyButton,
  CopyValue,
  Loading,
  ProblemAlert,
  RelativeTime,
  SelectField,
  TextField,
  Time,
  useMessages,
} from "../ui";
import { rulesToApproveQuery } from "../instrument-collection";
import { ComputeHeader } from "./compute-header";
import { RulesToApprove } from "./compute-collection-rules";
import { NotFound } from "./errors";
import { WORKER_STATUS } from "../status-words";

// --- What the page reads -------------------------------------------------------------

/** The most a page of workers holds: the machines waiting for approval are read in one. */
export const PENDING_LIMIT = 100;

/** The machines waiting for a Compute admin, newest first: what the page asks them to
 * decide, and which tokens have any. */
export const pendingWorkersQuery = queryOptions({
  queryKey: [...COMPUTE, "workers", "pending"],
  queryFn: async ({ signal }) =>
    unwrap(
      await iki.GET("/api/v1/compute/workers", {
        params: { query: { limit: PENDING_LIMIT, admission: "pending" } },
        signal,
      }),
    ),
  refetchInterval: OVERVIEW_POLL_MS,
});

export type WorkerFleet = Schemas["WorkerFleetOut"];

/** The cap on approved self-hosted workers, and how many there are (ADR 0348). */
export const fleetQuery = queryOptions({
  queryKey: [...COMPUTE, "worker-fleet"],
  queryFn: async ({ signal }) => unwrap(await iki.GET("/api/v1/compute/worker-fleet", { signal })),
});

/** "7 of at most 10", or "7, no cap". */
export function fleetText(fleet: WorkerFleet): string {
  const now = fleet.approved_self_hosted.toLocaleString();
  return fleet.max_self_hosted === null
    ? `${now}, no cap`
    : `${now} of at most ${fleet.max_self_hosted.toLocaleString()}`;
}

/** A key fingerprint in groups of four characters, as people read one out to compare. */
export function fingerprintGroups(fingerprint: string): string[] {
  return fingerprint.match(/.{1,4}/g) ?? [];
}

/** The audit log's entries about one worker (Auditors read it). */
export function workerAuditHref(worker: { id: string }): string {
  return `/admin/audit/?${new URLSearchParams({ record_type: "worker", target: worker.id }).toString()}`;
}

/** Waits only for the tokens, drawn with the form to make one; starts every other read the
 * page makes, so each is asked once, but draws without them: they're all below the form, and
 * a slow list of workers mustn't keep anyone from making a token. */
export async function loadWorkers(
  queryClient: QueryClient,
  filter: Omit<WorkerFilter, "revoked">,
): Promise<void> {
  const noop = () => undefined;
  void queryClient.infiniteQuery(workersQuery({ ...filter, revoked: false })).catch(noop);
  void queryClient.query(pendingWorkersQuery).catch(noop);
  void queryClient.query(fleetQuery).catch(noop);
  void queryClient.query(rulesToApproveQuery).catch(noop);
  await queryClient.infiniteQuery(registrationsQuery).catch(noop);
}

export function ComputeWorkersPage() {
  usePageTitle("Workers");
  const me = useSuspenseQuery(meQuery).data;
  if (!me.can.manage_compute) return <NotFound />;
  return (
    <>
      <ComputeHeader />
      <div className="stack">
        <Registrations />
        <Workers />
        <RulesToApprove />
      </div>
    </>
  );
}

// --- Workers --------------------------------------------------------------------------

const TIER_FILTER = [
  { value: "all", label: "Every tier" },
  { value: "self_hosted", label: "Self-hosted" },
  { value: "backend", label: "Backend" },
  { value: "container", label: "Container" },
  { value: "vm", label: "VM" },
] as const;

const STATE_FILTER = [
  { value: "all", label: "Every state" },
  { value: "pending", label: "Waiting for approval" },
  { value: "approved", label: "Approved" },
  { value: "quarantined", label: "Quarantined" },
  { value: "rejected", label: "Rejected" },
] as const;

const STATUS = {
  online: { label: WORKER_STATUS.online, tone: "badge-good" },
  offline: { label: WORKER_STATUS.offline, tone: "badge-bad" },
  revoked: { label: WORKER_STATUS.revoked, tone: "badge-muted" },
  rejected: { label: WORKER_STATUS.rejected, tone: "badge-bad" },
  pending: { label: WORKER_STATUS.pending, tone: "badge-busy" },
  quarantined: { label: WORKER_STATUS.quarantined, tone: "badge-bad" },
} as const;

/** How a worker proves who it is (ADR 0348), as its row names it. */
export const ENROLLMENT: Record<Worker["enrollment"], string> = {
  machine_key: "Machine key",
  federation: "Workload identity",
  device_certificate: "Device certificate",
};

/** A decision about a worker, made in a dialog. */
type Decision = "approve" | "reject" | "release" | "revoke";

function Workers() {
  // The tier and state are in the address, so the overview's "Manage" links open it
  // filtered, and a link to the machines waiting for approval opens them.
  const search = useSearch({ from: "/admin/compute/workers" });
  const tier: WorkerFilter["tier"] = search.tier ?? "all";
  const state: WorkerFilter["state"] = search.state ?? "all";
  const navigate = useNavigate({ from: "/admin/compute/workers" });
  const filter = (next: { tier: WorkerFilter["tier"]; state: WorkerFilter["state"] }) => {
    void navigate({
      search: {
        ...(next.tier === "all" ? {} : { tier: next.tier }),
        ...(next.state === "all" ? {} : { state: next.state }),
      },
      replace: true,
    });
  };
  const me = useSuspenseQuery(meQuery).data;
  const [revoked, setRevoked] = useState(false);
  // A new filter keeps the list it had until the filtered one comes, so it isn't swapped
  // for "Loading workers…" and back under the pointer.
  const found = useInfiniteQuery({
    ...workersQuery({ tier, state, revoked }),
    placeholderData: keepPreviousData,
  });
  const pending = useQuery(pendingWorkersQuery);
  const [deciding, setDeciding] = useState<{ worker: Worker; decision: Decision } | undefined>();
  const [changing, setChanging] = useState<Worker | undefined>();
  const waiting = pending.data?.items.length ?? 0;

  return (
    <section
      className="card card-wide"
      aria-labelledby="workers"
      aria-busy={found.isPlaceholderData}
    >
      <h2 className="section-title" id="workers">
        Workers
      </h2>
      <p className="muted">
        Each runs the jobs of its tier it has the code and room for. A self-hosted one runs only its
        teams’ runs, in the projects it’s for. One on a Slurm cluster’s login node submits its
        cluster’s runs as Slurm jobs, many at once. A new machine waits until a Compute admin
        compares its key fingerprint and approves it. Revoking one stops it at once; the jobs it
        holds are retried on other workers if their action allows.
      </p>
      <FleetCap manageOrg={me.can.manage_org} readAudit={me.can.read_audit} />
      <div className="toolbar">
        <SelectField
          label="Tier"
          value={tier}
          onChange={(next) => {
            filter({ tier: next, state });
          }}
          options={TIER_FILTER}
          compact
        />
        <SelectField
          label="State"
          value={state}
          onChange={(next) => {
            filter({ tier, state: next });
          }}
          options={STATE_FILTER}
          compact
        />
        <CheckboxField label="Show revoked ones" checked={revoked} onChange={setRevoked} />
      </div>
      {/* Read with the list: the page is shown with both, so neither moves the other. */}
      {found.isPending || pending.isPending ? (
        <Loading label="Loading workers…" />
      ) : found.isError ? (
        <ProblemAlert problem={problemOf(found.error)} />
      ) : (
        <>
          {waiting && state !== "pending" ? (
            <div className="alert alert-warning" role="status">
              <p>
                {waiting === 1
                  ? "1 machine is waiting for approval."
                  : `${pending.data?.next_cursor ? "More than " : ""}${waiting.toLocaleString()} machines are waiting for approval.`}{" "}
                <Link to="/admin/compute/workers/" search={{ state: "pending" }} replace>
                  Show {waiting === 1 ? "it" : "them"}
                </Link>
              </p>
            </div>
          ) : null}
          {found.data.pages[0]?.items.length ? (
            <>
              <div className="table-scroll">
                <table className="table">
                  <thead>
                    <tr>
                      <th scope="col">Worker</th>
                      <th scope="col">Tier</th>
                      <th scope="col">Status</th>
                      <th scope="col">Identity</th>
                      <th scope="col">For</th>
                      <th scope="col">Running</th>
                      <th scope="col">Room for one job</th>
                      <th scope="col">Last seen</th>
                      <th scope="col">
                        <span className="visually-hidden">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {found.data.pages.flatMap((p) =>
                      p.items.map((worker) => (
                        <WorkerRow
                          key={worker.id}
                          worker={worker}
                          readAudit={me.can.read_audit}
                          onDecide={(decision) => {
                            setDeciding({ worker, decision });
                          }}
                          onChange={setChanging}
                        />
                      )),
                    )}
                  </tbody>
                </table>
              </div>
              {found.hasNextPage ? (
                <Button
                  variant="quiet"
                  busy={found.isFetchingNextPage}
                  busyText="Loading…"
                  onClick={() => void found.fetchNextPage()}
                >
                  Show more
                </Button>
              ) : null}
            </>
          ) : (
            <p className="muted">{emptyText(tier, state, revoked)}</p>
          )}
        </>
      )}
      {deciding ? (
        <DecideWorker
          worker={deciding.worker}
          decision={deciding.decision}
          onDone={() => {
            setDeciding(undefined);
          }}
        />
      ) : null}
      {changing ? (
        <ChangeWorker
          worker={changing}
          onDone={() => {
            setChanging(undefined);
          }}
        />
      ) : null}
    </section>
  );
}

/** What an empty list says, for the filters that emptied it. */
export function emptyText(
  tier: WorkerFilter["tier"],
  state: WorkerFilter["state"],
  revoked: boolean,
): string {
  if (tier === "all" && state === "all")
    return "No workers have registered yet. Make a registration token above, and give it to them.";
  if (state === "pending") return "No machines are waiting for approval.";
  const which = [
    tier === "all" ? "" : (TIER_NAME[tier] ?? tier),
    state === "all" ? "" : (STATE_FILTER.find((s) => s.value === state)?.label.toLowerCase() ?? ""),
  ]
    .filter(Boolean)
    .join(", ");
  return `No ${which ? `${which} ` : ""}workers${revoked ? "" : " that aren’t revoked"}.`;
}

function WorkerRow({
  worker,
  readAudit,
  onDecide,
  onChange,
}: {
  worker: Worker;
  readAudit: boolean;
  onDecide: (decision: Decision) => void;
  onChange: (w: Worker) => void;
}) {
  const status = STATUS[worker.status];
  const selfHosted = worker.tier === "self_hosted";
  const approved = worker.status === "online" || worker.status === "offline";
  const decide = (decision: Decision, label: string) => (
    <Button
      variant="quiet"
      label={`${label} ${worker.name}`}
      onClick={() => {
        onDecide(decision);
      }}
    >
      {label}
    </Button>
  );
  return (
    <tr>
      <th scope="row">
        {worker.name}
        {worker.hostname && worker.hostname !== worker.name ? (
          <span className="cell-meta">{worker.hostname}</span>
        ) : null}
        {worker.source_ip ? <span className="cell-meta">{worker.source_ip}</span> : null}
        <span className="cell-meta">
          iki-worker {worker.version}
          {worker.operating_system ? ` · ${worker.operating_system}` : ""}
        </span>
      </th>
      <td>
        {worker.collection_only
          ? "Instrument collection only"
          : (TIER_NAME[worker.tier] ?? worker.tier)}
        <SlurmCluster cluster={worker.slurm_cluster} />
        {worker.registration_label ? (
          <span className="cell-meta">Token “{worker.registration_label}”</span>
        ) : null}
      </td>
      <td>
        <span className={`badge ${status.tone}`}>{status.label}</span>
        {worker.duplicate_key_at ? (
          <>
            {" "}
            <span className="badge badge-bad">Key seen on two hosts</span>
            <span className="cell-meta">
              <RelativeTime value={worker.duplicate_key_at} />
            </span>
          </>
        ) : null}
      </td>
      <td>
        {ENROLLMENT[worker.enrollment]}
        {worker.key_fingerprint ? (
          <span className="cell-meta">
            <code className="fingerprint-short">{worker.key_fingerprint}</code>
          </span>
        ) : null}
        {worker.key_created_at ? (
          <span className="cell-meta">
            Key made <RelativeTime value={worker.key_created_at} />
          </span>
        ) : null}
      </td>
      <td>
        {selfHosted ? (
          <>
            {scopeText(worker.teams, worker.projects)}
            {worker.labels.length ? <Labels labels={worker.labels} /> : null}
          </>
        ) : (
          "Any project"
        )}
      </td>
      <td>
        {worker.running.length
          ? worker.running.map((run, index) => (
              <span key={run.id}>
                {index ? ", " : null}
                <Link to="/runs/$ref/" params={{ ref: run.hrid }}>
                  {run.hrid}
                </Link>
                <span className="cell-meta">
                  {run.action} in {run.project.name}
                </span>
              </span>
            ))
          : worker.jobs
            ? `${String(worker.jobs)} ${worker.jobs === 1 ? "job" : "jobs"}`
            : "Nothing"}
      </td>
      <td>{capacityText(worker.capacity)}</td>
      <td>
        <RelativeTime value={worker.last_seen_at} />
      </td>
      <td>
        <div className="row-actions">
          {worker.status === "pending" ? (
            <>
              {decide("approve", "Approve")}
              {decide("reject", "Reject")}
            </>
          ) : worker.status === "quarantined" ? (
            decide("release", "Release")
          ) : null}
          {approved && selfHosted ? (
            <Button
              variant="quiet"
              label={`Change ${worker.name}`}
              onClick={() => {
                onChange(worker);
              }}
            >
              Change
            </Button>
          ) : null}
          {worker.status === "revoked" ? null : decide("revoke", "Revoke")}
          {readAudit ? (
            <a
              className="button button-quiet"
              href={workerAuditHref(worker)}
              aria-label={`Audit log for ${worker.name}`}
            >
              Audit log
            </a>
          ) : null}
        </div>
      </td>
    </tr>
  );
}

/** A key fingerprint as people compare one: in groups of four, copied whole. */
export function Fingerprint({ value }: { value: string }) {
  return (
    <div className="copy-row">
      <code className="copy-value fingerprint" translate="no">
        {fingerprintGroups(value).map((group, index) => (
          // Spaced by CSS, not characters: what's selected and copied is the fingerprint.
          <span key={index}>{group}</span>
        ))}
      </code>
      <CopyButton value={value} label="key fingerprint" />
    </div>
  );
}

/** What it says about the machine before an admin decides: what it told Iki of itself. */
function MachineFacts({ worker }: { worker: Worker }) {
  return (
    <dl className="summary">
      {worker.key_fingerprint ? (
        <>
          <dt>Key fingerprint in Iki</dt>
          <dd>
            <Fingerprint value={worker.key_fingerprint} />
          </dd>
        </>
      ) : null}
      {worker.hostname ? (
        <>
          <dt>Host name</dt>
          <dd>{worker.hostname}</dd>
        </>
      ) : null}
      {worker.operating_system ? (
        <>
          <dt>Operating system</dt>
          <dd>{worker.operating_system}</dd>
        </>
      ) : null}
      {worker.source_ip ? (
        <>
          <dt>Registered from</dt>
          <dd>{worker.source_ip}</dd>
        </>
      ) : null}
      <dt>Registered</dt>
      <dd>
        <Time value={worker.registered_at} />
      </dd>
      {worker.registration_label ? (
        <>
          <dt>Registration token</dt>
          <dd>{worker.registration_label}</dd>
        </>
      ) : null}
      <dt>Proves who it is with</dt>
      <dd>{ENROLLMENT[worker.enrollment]}</dd>
      <dt>Runs</dt>
      <dd>
        {worker.collection_only
          ? "Instrument collection only"
          : (TIER_NAME[worker.tier] ?? worker.tier)}
      </dd>
      {worker.labels.length ? (
        <>
          <dt>Labels</dt>
          <dd>{worker.labels.join(", ")}</dd>
        </>
      ) : null}
    </dl>
  );
}

/** The command that prints a machine's fingerprint on it. */
function statusCommand(worker: Worker): string {
  return worker.collection_only ? "iki-collector status" : "iki-worker status";
}

const DECISIONS: Record<
  Decision,
  {
    title: (name: string) => string;
    confirm: string;
    busy: string;
    variant: "primary" | "danger";
    reason: string;
    help: string;
    done: (name: string) => string;
  }
> = {
  approve: {
    title: (name) => `Approve ${name}?`,
    confirm: "Approve",
    busy: "Approving…",
    variant: "primary",
    reason: "Why approve it?",
    help: "Such as how you compared the fingerprint, and the change or ticket the machine is for.",
    done: (name) => `Approved ${name}. It can take work now.`,
  },
  release: {
    title: (name) => `Release ${name} from quarantine?`,
    confirm: "Release",
    busy: "Releasing…",
    variant: "primary",
    reason: "Why release it?",
    help: "Such as why it was silent: the instrument PC was off for a move, say.",
    done: (name) => `Released ${name}. It can take work again.`,
  },
  reject: {
    title: (name) => `Reject ${name}?`,
    confirm: "Reject",
    busy: "Rejecting…",
    variant: "danger",
    reason: "Why reject it?",
    help: "Such as the fingerprint didn’t match, or nobody expected this machine.",
    done: (name) => `Rejected ${name}. It can’t take work.`,
  },
  revoke: {
    title: (name) => `Revoke ${name}?`,
    confirm: "Revoke worker",
    busy: "Revoking…",
    variant: "danger",
    reason: "Why revoke it?",
    help: "Such as the machine was retired, or its key may have been copied.",
    done: (name) => `Revoked ${name}. It can’t lease or report on jobs any more.`,
  },
};

/** Approving, releasing, rejecting or revoking a worker: each says why, for the audit log. */
function DecideWorker({
  worker,
  decision,
  onDone,
}: {
  worker: Worker;
  decision: Decision;
  onDone: () => void;
}) {
  const { say } = useMessages();
  const words = DECISIONS[decision];
  const [reason, setReason] = useState("");
  const [shown, setShown] = useState("");
  const decide = useApiMutation(async () => {
    const options = {
      params: { path: { worker_id: worker.id } },
      body: { reason: reason.trim() },
    };
    // Releasing a quarantined worker is approving it again (ADR 0348).
    return unwrap(
      decision === "reject"
        ? await iki.POST("/api/v1/compute/workers/{worker_id}/reject", options)
        : decision === "revoke"
          ? await iki.POST("/api/v1/compute/workers/{worker_id}/revoke", options)
          : await iki.POST("/api/v1/compute/workers/{worker_id}/approve", options),
    );
  });
  const form = useForm(decide.error, decide.isPending);
  const comparing = decision === "approve" || decision === "release";
  const typed = shown.replace(/\s+/g, "");
  const matches = typed === "" ? undefined : typed === worker.key_fingerprint;
  // A pasted fingerprint that isn't Iki's: the machine isn't approved until it is, so the
  // button is unavailable and says why. Iki's API never sees the pasted one: comparing them
  // is the person's check, which this holds them to.
  const mismatched = comparing && matches === false;
  const matchId = useId();

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const ok = form.validate({
      shown:
        comparing &&
        matches === false &&
        "This isn’t the fingerprint Iki has. Don’t approve the machine until they match.",
      reason: required(reason, "Say why, for the audit log."),
    });
    if (!ok) return;
    decide.mutate(undefined, {
      onSuccess: () => {
        say(words.done(worker.name));
        onDone();
      },
    });
  }

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable={!decide.isPending}
      onOpenChange={(open) => {
        if (!open) onDone();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            {words.title(worker.name)}
          </Heading>
          <form {...form.props} onSubmit={submit}>
            {form.alert}
            {decision === "approve" ? (
              <p>
                Compare the key fingerprint below with the one the machine printed when it
                registered. To see it again, run <code>{statusCommand(worker)}</code> on the
                machine. Approve it only if they match: anyone with the token could have registered.
              </p>
            ) : decision === "release" ? (
              <p>
                It was quarantined because Iki didn’t hear from it for a long time. Once released,
                it can take work again with the same key. Compare the fingerprint with{" "}
                <code>{statusCommand(worker)}</code> on the machine if you aren’t sure it’s the same
                one.
              </p>
            ) : decision === "reject" ? (
              <p>
                It can’t take work or collect files. It stays listed as rejected, for the record.
              </p>
            ) : (
              <p>
                It stops working at once.
                {worker.jobs
                  ? ` The ${worker.jobs === 1 ? "job it holds is" : `${String(worker.jobs)} jobs it holds are`} interrupted, and retried on other workers if their action allows.`
                  : " It holds no jobs now."}{" "}
                To bring it back, register it again.
              </p>
            )}
            {decision === "revoke" ? null : <MachineFacts worker={worker} />}
            {comparing && worker.key_fingerprint ? (
              <>
                <TextField
                  label="Fingerprint the machine shows"
                  value={shown}
                  onChange={setShown}
                  maxLength={200}
                  optional
                  error={form.errors["shown"]}
                  help="Paste it here, and Iki compares them for you. Or compare them by eye."
                />
                <p className={mismatched ? "field-error" : "muted"} role="status" id={matchId}>
                  {matches === undefined
                    ? ""
                    : matches
                      ? "They match."
                      : `They don’t match, so it can’t be ${decision === "release" ? "released" : "approved"}. Check you pasted all of it, or reject the machine.`}
                </p>
              </>
            ) : null}
            {worker.duplicate_key_at ? (
              <div className="alert alert-warning">
                <p>
                  Its key was used from two hosts at once{" "}
                  <RelativeTime value={worker.duplicate_key_at} />. Its key may have been copied to
                  another machine.
                </p>
              </div>
            ) : null}
            <TextField
              label={words.reason}
              value={reason}
              onChange={setReason}
              maxLength={2000}
              multiline
              error={form.errors["reason"]}
              help={`${words.help} It’s kept in the audit log.`}
            />
            <div className="actions">
              <Button
                type="submit"
                variant={words.variant}
                busy={decide.isPending}
                busyText={words.busy}
                disabled={mismatched}
                describedBy={mismatched ? matchId : undefined}
              >
                {words.confirm}
              </Button>
              <Button variant="quiet" onClick={onDone} disabled={decide.isPending}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

// --- The cap on self-hosted workers -------------------------------------------------------

/** How many self-hosted workers are approved, and the most there may be (ADR 0348). */
function FleetCap({ manageOrg, readAudit }: { manageOrg: boolean; readAudit: boolean }) {
  const fleet = useQuery(fleetQuery);
  const [changing, setChanging] = useState(false);
  return (
    <div className="fleet-cap">
      {fleet.isPending ? (
        <Loading label="Loading the cap on self-hosted workers…" />
      ) : fleet.isError ? (
        <ProblemAlert problem={problemOf(fleet.error)} />
      ) : (
        <p>
          Approved self-hosted workers: <strong>{fleetText(fleet.data)}</strong>.{" "}
          {manageOrg ? (
            <Button
              variant="quiet"
              onClick={() => {
                setChanging(true);
              }}
            >
              Change cap
            </Button>
          ) : (
            <span className="muted">An Organization admin sets the cap.</span>
          )}
          {readAudit ? (
            <a className="button button-quiet" href={FLEET_AUDIT}>
              Cap changes
            </a>
          ) : null}
        </p>
      )}
      {changing && fleet.data ? (
        <ChangeCap
          fleet={fleet.data}
          onDone={() => {
            setChanging(false);
          }}
        />
      ) : null}
    </div>
  );
}

const FLEET_AUDIT = "/admin/audit/?action=worker_fleet.limit_changed";

/** The cap as typed: blank for none, else a whole number in range. */
export function capError(text: string): string | false {
  const trimmed = text.trim();
  if (trimmed === "") return false;
  if (!/^\d+$/.test(trimmed) || Number(trimmed) > 2 ** 31 - 1)
    return "Enter a whole number, or leave it blank for no cap.";
  return false;
}

/** What lowering the cap does to the workers already approved, or nothing if it doesn't. */
export function lowerCapText(approved: number, cap: number | null): string | undefined {
  if (cap === null || approved <= cap) return undefined;
  const now = approved.toLocaleString();
  return `${now} self-hosted workers are approved now, more than ${cap.toLocaleString()}. They stay approved and keep running their jobs. No more are approved until fewer than ${cap.toLocaleString()} remain.`;
}

function ChangeCap({ fleet, onDone }: { fleet: WorkerFleet; onDone: () => void }) {
  const { say } = useMessages();
  const [text, setText] = useState(fleet.max_self_hosted?.toString() ?? "");
  const cap = text.trim() === "" || capError(text) ? null : Number(text.trim());
  const save = useApiMutation(async (max_self_hosted: number | null) =>
    unwrap(await iki.PUT("/api/v1/compute/worker-fleet", { body: { max_self_hosted } })),
  );
  const form = useForm(save.error, save.isPending);
  const lowering = capError(text) ? undefined : lowerCapText(fleet.approved_self_hosted, cap);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ max_self_hosted: capError(text) })) return;
    save.mutate(cap, {
      onSuccess: (saved) => {
        say(
          saved.max_self_hosted === null
            ? "Removed the cap on self-hosted workers."
            : `Capped self-hosted workers at ${saved.max_self_hosted.toLocaleString()}.`,
        );
        onDone();
      },
    });
  }

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable={!save.isPending}
      onOpenChange={(open) => {
        if (!open) onDone();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            Cap self-hosted workers
          </Heading>
          <form {...form.props} onSubmit={submit}>
            {form.alert}
            <p>
              The most self-hosted workers that can be approved at once, instrument collectors
              included. A machine that would go over it waits, pending, until there’s room.{" "}
              {fleet.approved_self_hosted.toLocaleString()} are approved now.
            </p>
            <TextField
              label="Most approved self-hosted workers"
              value={text}
              onChange={setText}
              maxLength={10}
              optional
              error={form.errors["max_self_hosted"]}
              help="Leave it blank for no cap."
            />
            <p className="muted" role="status">
              {lowering ?? ""}
            </p>
            <div className="actions">
              <Button type="submit" variant="primary" busy={save.isPending} busyText="Saving…">
                Save
              </Button>
              <Button variant="quiet" onClick={onDone} disabled={save.isPending}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

interface Named {
  id: string;
  name: string;
}

interface ScopeProject extends Named {
  /** Its team's ID. */
  team_id: string;
  /** Its team's name. */
  team: string;
}

/** "Structural Biology; Chemistry: Assays, Screens": its teams, each narrowed or whole. */
export function scopeText(
  teams: readonly Named[],
  projects: readonly { name: string; team: Named }[],
): string {
  return teams
    .map((team) => {
      const listed = projects.filter((p) => p.team.id === team.id).map((p) => p.name);
      return listed.length ? `${team.name}: ${listed.join(", ")}` : team.name;
    })
    .join("; ");
}

/** The Slurm cluster a worker (or its token) submits jobs to, if it's on one. */
function SlurmCluster({ cluster }: { cluster: string }) {
  if (!cluster) return null;
  return (
    <span className="cell-meta">
      On the Slurm cluster{" "}
      <Link to="/admin/compute/slurm/">
        <code>{cluster}</code>
      </Link>
    </span>
  );
}

function Labels({ labels }: { labels: readonly string[] }) {
  return (
    <span className="cell-meta">
      {labels.map((label, index) => (
        <span key={label}>
          {index ? " " : null}
          <code>{label}</code>
        </span>
      ))}
    </span>
  );
}

/** A read's answer as `useSteady` keeps it: what it found, its problem and whether it's still
 * reading, each as it was while a press is on. */
function useSteadyRead<T>(read: { data: T | undefined; error: Error | null; isPending: boolean }) {
  return {
    data: useSteady(read.data),
    error: useSteady(read.error),
    isPending: useSteady(read.isPending),
  };
}

const LABELS_HELP =
  "What the machine has, such as chromeleon, gpu or lab-3, separated by commas: lowercase letters, digits, dots, dashes and underscores.";

/**
 * The teams a self-hosted worker runs runs for, and perhaps only some of their projects:
 * found by name, any of them, as a quota's are.
 */
function ScopeFields({
  teams,
  projects,
  onTeams,
  onProjects,
  errors,
}: {
  teams: readonly Named[];
  projects: readonly ScopeProject[];
  onTeams: (teams: Named[]) => void;
  onProjects: (projects: ScopeProject[]) => void;
  errors: Record<string, string | undefined>;
}) {
  const [teamSearch, setTeamSearch] = useState("");
  const [projectSearch, setProjectSearch] = useState("");
  const teamIds = teams.map((t) => t.id);
  // Searched as typed, not deferred: only the answer for what's in the box is listed (see
  // quotaScopesQuery), so a box isn't ticked for one team as another takes its place.
  // Each drawn as it was while a press is on: Make token, or Save, is below them.
  const foundTeams = useSteadyRead(useQuery(quotaScopesQuery("team", teamSearch)));
  const foundProjects = useSteadyRead(
    useQuery({
      ...quotaScopesQuery("project", projectSearch, teamIds),
      enabled: teams.length > 0,
    }),
  );
  // What's chosen stays listed, whatever the search finds.
  const teamOptions = [
    ...teams,
    ...(foundTeams.data?.items ?? []).filter((t) => !teamIds.includes(t.id)),
  ];
  const projectOptions: ScopeProject[] = [
    ...projects,
    ...(foundProjects.data?.items ?? [])
      .filter((p) => !projects.some((q) => q.id === p.id))
      .map((p) => ({ id: p.id, name: p.name, team: p.team ?? "", team_id: p.team_id ?? "" })),
  ];
  return (
    <>
      <TextField
        label="Find a team"
        value={teamSearch}
        onChange={setTeamSearch}
        maxLength={100}
        optional
        help="Any team, whether you’re a member or not. Archived ones aren’t listed."
      />
      {foundTeams.error ? <ProblemAlert problem={problemOf(foundTeams.error)} /> : null}
      {teamOptions.length ? (
        <CheckboxesField
          label="Teams"
          literal={false}
          value={teamIds}
          onChange={(ids) => {
            onTeams(teamOptions.filter((t) => ids.includes(t.id)));
            onProjects(projects.filter((p) => ids.includes(p.team_id)));
          }}
          options={teamOptions.map((t) => ({ value: t.id, label: t.name }))}
          help="It runs these teams’ self-hosted runs."
          error={errors["teams"]}
        />
      ) : null}
      {foundTeams.isPending ? (
        <Loading label={teamSearch.trim() ? "Searching…" : "Loading teams…"} />
      ) : foundTeams.data?.more ? (
        <p className="muted" role="status">
          {narrowText(foundTeams.data.items.length)}
        </p>
      ) : teamOptions.length || foundTeams.error ? null : (
        <p className="muted" role="status">
          No teams{teamSearch.trim() ? ` with “${teamSearch.trim()}” in the name` : ""}.
        </p>
      )}
      {teams.length ? (
        <>
          <TextField
            label="Find a project"
            value={projectSearch}
            onChange={setProjectSearch}
            maxLength={100}
            optional
            help="In the teams you chose."
          />
          {foundProjects.error ? <ProblemAlert problem={problemOf(foundProjects.error)} /> : null}
          {projectOptions.length ? (
            <CheckboxesField
              label="Only these projects"
              literal={false}
              value={projects.map((p) => p.id)}
              onChange={(ids) => {
                onProjects(projectOptions.filter((p) => ids.includes(p.id)));
              }}
              options={projectOptions.map((p) => ({
                value: p.id,
                label: p.name,
                description: `${p.team} team`,
              }))}
              help="Leave a team’s projects unticked for all of them, new ones included. Tick some to run only those of that team."
              error={errors["projects"]}
            />
          ) : null}
          {foundProjects.isPending ? (
            <Loading label={projectSearch.trim() ? "Searching…" : "Loading projects…"} />
          ) : foundProjects.data?.more ? (
            <p className="muted" role="status">
              {narrowText(foundProjects.data.items.length)}
            </p>
          ) : null}
        </>
      ) : null}
    </>
  );
}

function ChangeWorker({ worker, onDone }: { worker: Worker; onDone: () => void }) {
  const { say } = useMessages();
  const [teams, setTeams] = useState<Named[]>(worker.teams);
  const [projects, setProjects] = useState<ScopeProject[]>(
    worker.projects.map((p) => ({ id: p.id, name: p.name, team: p.team.name, team_id: p.team.id })),
  );
  const [labels, setLabels] = useState(worker.labels.join(", "));
  const save = useApiMutation(async () =>
    unwrap(
      await iki.PATCH("/api/v1/compute/workers/{worker_id}", {
        params: { path: { worker_id: worker.id } },
        body: {
          labels: parseLabels(labels),
          teams: teams.map((t) => t.id),
          projects: projects.map((p) => p.id),
        },
      }),
    ),
  );
  const form = useForm(save.error, save.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ teams: teams.length === 0 && "Choose the teams whose runs it takes." }))
      return;
    save.mutate(undefined, {
      onSuccess: (saved) => {
        say(`Changed ${saved.name}. It takes what it’s for now from its next run.`);
        onDone();
      },
    });
  }

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable={!save.isPending}
      onOpenChange={(open) => {
        if (!open) onDone();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            Change {worker.name}
          </Heading>
          {form.alert}
          <form {...form.props} onSubmit={submit}>
            <ScopeFields
              teams={teams}
              projects={projects}
              onTeams={setTeams}
              onProjects={setProjects}
              errors={form.errors}
            />
            <TextField
              label="Labels"
              value={labels}
              onChange={setLabels}
              error={form.errors["labels"]}
              help={LABELS_HELP}
              optional
            />
            <p className="muted">
              Runs it’s running in projects it’s no longer for are stopped, and retried on another
              worker if their action allows.
            </p>
            <div className="actions">
              <Button type="submit" variant="primary" busy={save.isPending} busyText="Saving…">
                Save
              </Button>
              <Button variant="quiet" onClick={onDone} disabled={save.isPending}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

// --- Registration tokens --------------------------------------------------------------

const TOKEN_TIERS = [
  { value: "backend", label: "Backend: workers you run" },
  { value: "self_hosted", label: "Self-hosted: teams’ own machines" },
  { value: "container", label: "Container" },
  { value: "vm", label: "VM" },
] as const;

const EXPIRY = [
  { value: "never", label: "Never" },
  { value: "1", label: "In a day" },
  { value: "7", label: "In a week" },
  { value: "30", label: "In 30 days" },
  { value: "90", label: "In 90 days" },
] as const;

function Registrations() {
  const tokens = useInfiniteQuery(registrationsQuery);
  const items = tokens.data?.pages.flatMap((p) => p.items) ?? [];
  const [made, setMade] = useState<RegistrationCreated | undefined>();
  const [revoking, setRevoking] = useState<Registration | undefined>();
  const [approving, setApproving] = useState<Registration | undefined>();
  const pending = useQuery(pendingWorkersQuery).data?.items ?? [];
  const pendingOf = (token: Registration) => pending.filter((w) => w.registration === token.id);
  return (
    <section className="card card-wide" aria-labelledby="registration-tokens">
      <h2 className="section-title" id="registration-tokens">
        Registration tokens
      </h2>
      <p className="muted">
        A registration token lets a worker enroll its machine key. Compare the fingerprint before
        approving the worker. Give managed backend pools a token through the chart’s{" "}
        <code>backendWorkers.registrationToken</code>. Use a self-hosted token for your teams’
        machines, or a Container token for a Slurm cluster’s login node.
      </p>
      {made ? (
        <MadeToken
          token={made}
          onDone={() => {
            setMade(undefined);
          }}
        />
      ) : (
        <NewToken onMade={setMade} />
      )}
      {tokens.isPending ? (
        <Loading label="Loading registration tokens…" />
      ) : tokens.isError ? (
        <ProblemAlert problem={problemOf(tokens.error)} />
      ) : items.length ? (
        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Token</th>
                <th scope="col">Tier</th>
                <th scope="col">Workers</th>
                <th scope="col">Last used</th>
                <th scope="col">Expires</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((token) => (
                <tr key={token.id}>
                  <th scope="row">
                    {token.label}
                    <span className="cell-meta">
                      …{token.hint} · made by {token.created_by?.name ?? "an operator"}{" "}
                      <RelativeTime value={token.created_at} />
                    </span>
                    {token.tier === "self_hosted" ? (
                      <span className="cell-meta">
                        For {scopeText(token.teams, token.projects)}
                      </span>
                    ) : null}
                    {token.labels.length ? <Labels labels={token.labels} /> : null}
                  </th>
                  <td>
                    {token.collection_only
                      ? "Instrument collection"
                      : (TIER_NAME[token.tier] ?? token.tier)}
                    <SlurmCluster cluster={token.slurm_cluster} />
                    {token.auto_approve ? <span className="cell-meta">Auto-approval</span> : null}
                  </td>
                  <td>{token.workers}</td>
                  <td>
                    {token.last_used_at ? <RelativeTime value={token.last_used_at} /> : "Never"}
                  </td>
                  <td>
                    {token.revoked_at ? (
                      <span className="badge badge-muted">Revoked</span>
                    ) : token.expires_at ? (
                      <RelativeTime value={token.expires_at} />
                    ) : (
                      "Never"
                    )}
                  </td>
                  <td>
                    <div className="row-actions">
                      {pendingOf(token).length ? (
                        <Button
                          variant="quiet"
                          label={`Approve ${String(pendingOf(token).length)} waiting from ${token.label}`}
                          onClick={() => {
                            setApproving(token);
                          }}
                        >
                          Approve {pendingOf(token).length} waiting
                        </Button>
                      ) : null}
                      {token.revoked_at ? null : (
                        <Button
                          variant="quiet"
                          label={`Revoke ${token.label}`}
                          onClick={() => {
                            setRevoking(token);
                          }}
                        >
                          Revoke
                        </Button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">None yet.</p>
      )}
      {tokens.hasNextPage ? (
        <div className="actions">
          <Button
            busy={tokens.isFetchingNextPage}
            busyText="Loading…"
            label="Show older registration tokens"
            onClick={() => void tokens.fetchNextPage()}
          >
            Show older
          </Button>
        </div>
      ) : null}
      {approving ? (
        <ApproveWaiting
          token={approving}
          waiting={pendingOf(approving)}
          onDone={() => {
            setApproving(undefined);
          }}
        />
      ) : null}
      {revoking ? (
        <RevokeToken
          token={revoking}
          onDone={() => {
            setRevoking(undefined);
          }}
        />
      ) : null}
    </section>
  );
}

function NewToken({ onMade }: { onMade: (token: RegistrationCreated) => void }) {
  const { say } = useMessages();
  const [label, setLabel] = useState("");
  const [tier, setTier] = useState<(typeof TOKEN_TIERS)[number]["value"]>("backend");
  const [expiry, setExpiry] = useState<(typeof EXPIRY)[number]["value"]>("never");
  const [teams, setTeams] = useState<Named[]>([]);
  const [projects, setProjects] = useState<ScopeProject[]>([]);
  const [labels, setLabels] = useState("");
  const [cluster, setCluster] = useState("");
  const [collectionOnly, setCollectionOnly] = useState(false);
  const [autoApprove, setAutoApprove] = useState(false);
  const selfHosted = tier === "self_hosted";
  const container = tier === "container";
  // Drawn as it was while a press is on: Make token is below it.
  const clusters = useSteadyRead(useQuery({ ...slurmClustersQuery, enabled: container }));
  const make = useApiMutation(
    async (body: {
      label: string;
      tier: typeof tier;
      expires_at: string | null;
      teams: string[];
      projects: string[];
      labels: string[];
      slurm_cluster: string;
      collection_only: boolean;
      auto_approve: boolean;
    }) => unwrap(await iki.POST("/api/v1/compute/registration-tokens", { body })),
  );
  const form = useForm(make.error, make.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const ok = form.validate({
      label: required(label, "Say what it’s for."),
      teams: selfHosted && teams.length === 0 && "Choose the teams whose runs it takes.",
    });
    if (!ok) return;
    const expires_at =
      expiry === "never" ? null : new Date(Date.now() + Number(expiry) * 86_400_000).toISOString();
    make.mutate(
      {
        label: label.trim(),
        tier,
        expires_at,
        teams: selfHosted ? teams.map((t) => t.id) : [],
        projects: selfHosted ? projects.map((p) => p.id) : [],
        labels: selfHosted ? parseLabels(labels) : [],
        slurm_cluster: container ? cluster : "",
        collection_only: selfHosted && collectionOnly,
        auto_approve: autoApprove,
      },
      {
        onSuccess: (token) => {
          setLabel("");
          setTeams([]);
          setProjects([]);
          setLabels("");
          setCluster("");
          setCollectionOnly(false);
          setAutoApprove(false);
          onMade(token);
          say(`Made the registration token “${token.label}”. Copy it now.`);
        },
      },
    );
  }

  return (
    <>
      {form.alert}
      <form {...form.props} onSubmit={submit}>
        <TextField
          label="What it’s for"
          value={label}
          onChange={setLabel}
          error={form.errors["label"]}
          help="Such as “GPU pool (us-east-1)” or “Lab 3 HPLC PCs”, so you can tell it apart later."
          maxLength={100}
        />
        <SelectField label="Tier" value={tier} onChange={setTier} options={TOKEN_TIERS} />
        {container ? (
          clusters.isPending ? (
            <Loading label="Loading Slurm clusters…" />
          ) : clusters.error ? (
            <ProblemAlert problem={problemOf(clusters.error)} />
          ) : clusters.data?.length ? (
            <SelectField
              label="Slurm cluster"
              value={cluster}
              onChange={setCluster}
              error={form.errors["slurm_cluster"]}
              options={[
                { value: "", label: "None" },
                ...clusters.data.map((c) => ({ value: c.name, label: c.name })),
              ]}
              help="For a worker on a cluster’s login node: it submits the runs of the cluster’s templates as Slurm jobs."
            />
          ) : null
        ) : null}
        {selfHosted ? (
          <>
            <CheckboxField
              label="Instrument collection only"
              checked={collectionOnly}
              onChange={setCollectionOnly}
            />
            <ScopeFields
              teams={teams}
              projects={projects}
              onTeams={setTeams}
              onProjects={setProjects}
              errors={form.errors}
            />
            <TextField
              label="Labels"
              value={labels}
              onChange={setLabels}
              error={form.errors["labels"]}
              help={`${LABELS_HELP} Every machine that registers with it gets them.`}
              optional
            />
          </>
        ) : null}
        <CheckboxField
          label="Automatically approve workers"
          checked={autoApprove}
          onChange={setAutoApprove}
          help="Use for managed pools that add and replace workers unattended."
        />
        <SelectField
          label="Expires"
          value={expiry}
          onChange={setExpiry}
          options={EXPIRY}
          help="Workers that registered keep working once it expires; new ones can’t register. A pool that scales registers new workers all the time."
        />
        <Button type="submit" variant="primary" busy={make.isPending} busyText="Making…">
          Make token
        </Button>
      </form>
    </>
  );
}

/** The token, shown once, just after it's made. */
function MadeToken({ token, onDone }: { token: RegistrationCreated; onDone: () => void }) {
  return (
    <div className="alert alert-success" role="status">
      <p>
        <strong>Copy the token now.</strong> It won’t be shown again: Iki keeps only a hash of it.
      </p>
      <CopyValue value={token.token} label="registration token" />
      {token.collection_only ? (
        <>
          <p>Save the token to a private file on the instrument computer, then register:</p>
          <CopyValue
            value={`iki-collector register ${window.location.origin} "<worker name>" --token-file registration.txt`}
            label="collector registration command"
          />
        </>
      ) : token.tier === "self_hosted" || token.slurm_cluster ? (
        <>
          <p>
            {token.slurm_cluster
              ? `Save the token to a private file on a login node of ${token.slurm_cluster}. Register as the service account:`
              : "Save the token to a private file on the machine, then register:"}
          </p>
          <CopyValue
            value={`iki-worker register --url ${window.location.origin} --token-file registration.txt`}
            label="register command"
          />
        </>
      ) : null}
      <div className="actions">
        <Button variant="quiet" onClick={onDone}>
          Done
        </Button>
      </div>
    </div>
  );
}

/** Approving every machine waiting from one token at once: all of them, or, if they'd go
 * over the cap, none. */
function ApproveWaiting({
  token,
  waiting,
  onDone,
}: {
  token: Registration;
  waiting: Worker[];
  onDone: () => void;
}) {
  const { say } = useMessages();
  const [reason, setReason] = useState("");
  const approve = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/compute/registration-tokens/{token_id}/approve-workers", {
        params: { path: { token_id: token.id } },
        // Only these: one that registers meanwhile waits to be compared on its own.
        body: { reason: reason.trim(), workers: waiting.map((w) => w.id) },
      }),
    ),
  );
  const form = useForm(approve.error, approve.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ reason: required(reason, "Say why, for the audit log.") })) return;
    approve.mutate(undefined, {
      onSuccess: (done) => {
        say(
          `Approved ${done.approved === 1 ? "1 machine" : `${done.approved.toLocaleString()} machines`} from “${token.label}”.`,
        );
        onDone();
      },
    });
  }

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable={!approve.isPending}
      onOpenChange={(open) => {
        if (!open) onDone();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            Approve the machines waiting from “{token.label}”?
          </Heading>
          <form {...form.props} onSubmit={submit}>
            {form.alert}
            <p>
              Compare each fingerprint with the one its machine printed. They’re approved together,
              or, if that would go over the cap on self-hosted workers, none are. Machines that
              register after you opened this wait for their own approval.
            </p>
            <ul className="plain-list" aria-label="Machines waiting">
              {waiting.map((worker) => (
                <li key={worker.id}>
                  <strong>{worker.name}</strong>
                  {worker.hostname && worker.hostname !== worker.name
                    ? ` (${worker.hostname})`
                    : ""}
                  {worker.source_ip ? ` from ${worker.source_ip}` : ""}
                  <Fingerprint value={worker.key_fingerprint} />
                </li>
              ))}
            </ul>
            <TextField
              label="Why approve them?"
              value={reason}
              onChange={setReason}
              maxLength={2000}
              multiline
              error={form.errors["reason"]}
              help="Such as how you compared the fingerprints, and the change or ticket the machines are for. It’s kept in the audit log of each."
            />
            <div className="actions">
              <Button
                type="submit"
                variant="primary"
                busy={approve.isPending}
                busyText="Approving…"
              >
                Approve {waiting.length}
              </Button>
              <Button variant="quiet" onClick={onDone} disabled={approve.isPending}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

function RevokeToken({ token, onDone }: { token: Registration; onDone: () => void }) {
  const { say } = useMessages();
  const [alsoWorkers, setAlsoWorkers] = useState(false);
  const revoke = useApiMutation(async (workers: boolean) =>
    unwrap(
      await iki.POST("/api/v1/compute/registration-tokens/{token_id}/revoke", {
        params: { path: { token_id: token.id } },
        body: { workers },
      }),
    ),
  );
  return (
    <ConfirmDialog
      isOpen
      title={`Revoke “${token.label}”?`}
      confirmLabel="Revoke token"
      busy={revoke.isPending}
      problem={revoke.error ? problemOf(revoke.error) : undefined}
      onCancel={onDone}
      onConfirm={() => {
        revoke.mutate(alsoWorkers, {
          onSuccess: () => {
            say(
              alsoWorkers
                ? `Revoked “${token.label}” and the workers that registered with it.`
                : `Revoked “${token.label}”. Its workers keep working.`,
            );
            onDone();
          },
        });
      }}
    >
      <p>No new worker can register with it.</p>
      {token.workers ? (
        <CheckboxField
          label={`Also revoke the ${token.workers === 1 ? "worker" : `${String(token.workers)} workers`} that registered with it`}
          checked={alsoWorkers}
          onChange={setAlsoWorkers}
          help="If the token leaked. Their jobs are interrupted, and retried on other workers if their action allows."
        />
      ) : null}
    </ConfirmDialog>
  );
}
