/**
 * The collection rules waiting for a Compute admin (row 62ak), on Compute → Workers: each
 * new source a project's Admin set for an instrument collector, approved one at a time
 * once its folder, collector and storage are checked. Approving it asks its collector for
 * a dry run; the project's Admins start it.
 */

import { unwrap } from "@ikisci/sdk";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { iki, problemOf, useApiMutation } from "../api";
import {
  effectiveText,
  rulesToApproveQuery,
  sourceText,
  type RuleToApprove,
} from "../instrument-collection";
import { Button, ConfirmDialog, Loading, ProblemAlert, RelativeTime, useMessages } from "../ui";

export function RulesToApprove() {
  const rules = useQuery(rulesToApproveQuery);
  const [approving, setApproving] = useState<RuleToApprove | undefined>();
  return (
    <section className="card card-wide" aria-labelledby="rules-to-approve">
      <h2 className="section-title" id="rules-to-approve">
        Collection rules to approve
      </h2>
      <p className="muted">
        A project’s Admin sets which folder an instrument collector reads, and you approve each new
        source before it collects. Approving one asks its collector for a dry run; the project’s
        Admins start it.
      </p>
      {rules.isPending ? (
        <Loading label="Loading collection rules…" />
      ) : rules.isError ? (
        <ProblemAlert problem={problemOf(rules.error)} />
      ) : rules.data.length ? (
        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Instrument</th>
                <th scope="col">Project</th>
                <th scope="col">Collector</th>
                <th scope="col">Kept</th>
                <th scope="col">Saved by</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rules.data.map((rule) => (
                <tr key={rule.id}>
                  <th scope="row">
                    {rule.config.instrument}
                    <span className="cell-meta">
                      <code>{rule.config.folder}</code>
                    </span>
                  </th>
                  <td>{rule.project.name}</td>
                  <td>{sourceText(rule)}</td>
                  <td>{keptText(rule)}</td>
                  <td>
                    {rule.configured_by.name}
                    <span className="cell-meta">
                      <RelativeTime value={rule.configured_at} />
                    </span>
                  </td>
                  <td>
                    <Button
                      variant="quiet"
                      label={`Approve ${rule.config.instrument} in ${rule.project.name}`}
                      onClick={() => {
                        setApproving(rule);
                      }}
                    >
                      Approve
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">No collection rules are waiting for approval.</p>
      )}
      {approving ? (
        <ApproveRule
          rule={approving}
          onDone={() => {
            setApproving(undefined);
          }}
        />
      ) : null}
    </section>
  );
}

function keptText(rule: RuleToApprove): string {
  return rule.config.mode === "in_place"
    ? `In place, at ${rule.config.object_prefix ?? ""}`
    : "Uploaded to Iki";
}

function ApproveRule({ rule, onDone }: { rule: RuleToApprove; onDone: () => void }) {
  const { say } = useMessages();
  const approve = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/projects/{project_id}/collection-rules/{rule_id}/control", {
        params: { path: { project_id: rule.project.id, rule_id: rule.id } },
        body: { version: rule.version, change: "approve" },
      }),
    ),
  );
  const { config } = rule;
  return (
    <ConfirmDialog
      isOpen
      title={`Approve ${config.instrument}’s source?`}
      confirmLabel="Approve"
      confirmVariant="primary"
      busy={approve.isPending}
      problem={approve.error ? problemOf(approve.error) : undefined}
      onCancel={onDone}
      onConfirm={() => {
        approve.mutate(undefined, {
          onSuccess: () => {
            say(
              `Approved ${config.instrument} in ${rule.project.name}. Its collector runs a dry run next.`,
            );
            onDone();
          },
        });
      }}
    >
      <p>
        Its collector reads this folder and sends what it finds to {rule.project.name}. Approve it
        only if the collector should read it.
      </p>
      <dl className="summary">
        <dt>Project</dt>
        <dd>{rule.project.name}</dd>
        <dt>Folder</dt>
        <dd>
          <code>{config.folder}</code>
        </dd>
        <dt>Collector</dt>
        <dd>{sourceText(rule)}</dd>
        <dt>Files</dt>
        <dd>
          <code>{(config.include ?? ["**"]).join(", ")}</code>
          {config.exclude?.length ? (
            <span className="cell-meta">
              Not <code>{config.exclude.join(", ")}</code>
            </span>
          ) : null}
        </dd>
        <dt>Collects files</dt>
        <dd>{effectiveText(rule)}</dd>
        <dt>Kept</dt>
        <dd>{keptText(rule)}</dd>
        <dt>Edition</dt>
        <dd>
          {rule.version}, saved by {rule.configured_by.name}{" "}
          <RelativeTime value={rule.configured_at} />
        </dd>
      </dl>
    </ConfirmDialog>
  );
}
