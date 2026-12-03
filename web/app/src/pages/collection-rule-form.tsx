/**
 * A collection rule's editor (row 62ak): a new rule, or a new edition of one. Saving sends
 * the edition it was opened at, so two Admins editing at once can't overwrite each other.
 * A change to anything but its effective date changes its source: a Compute admin approves
 * it again, and it stops until then. The editor says so before it's saved.
 */

import { unwrap } from "@ikisci/sdk";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "@tanstack/react-router";
import { useId, useState, type SubmitEvent } from "react";

import { iki, problemOf, useApiMutation } from "../api";
import { typeDisplayText, typesQuery } from "../entities";
import { instantChoice, readDateTime, typedDateTime } from "../entity-values";
import { useForm } from "../forms";
import {
  collectorsQuery,
  configErrors,
  configOf,
  CONTENT_FIELDS,
  draftErrors,
  draftOf,
  NEW_RULE,
  onlyTheDate,
  ruleQuery,
  type CollectionRule,
  type RuleDraft,
} from "../instrument-collection";
import { usePageTitle } from "../layout";
import { useProject } from "../project";
import { browserZone } from "../time-zone";
import {
  Button,
  CheckboxField,
  ConfirmDialog,
  FieldError,
  Loading,
  ProblemAlert,
  RadioField,
  SelectField,
  TextField,
  useLeaveGuard,
  useMessages,
} from "../ui";

/** The README's words for the effective date, which the API's field says too. */
export const EFFECTIVE_HELP =
  "The instrument PC’s own filesystem clock determines each file’s modification time. A file " +
  "qualifies when that time is at or after the effective date. Moving the date earlier " +
  "collects older files; moving it later keeps everything already collected.";

/** What anyone but the project's Admins sees at a collection rule's address. */
export function OnlyAdmins() {
  return (
    <section className="card">
      <p>Only the project’s Admins keep its collection rules.</p>
    </section>
  );
}

export function NewCollectionRule() {
  const project = useProject();
  usePageTitle(`New collection rule · ${project.name}`);
  if (!project.can.manage) return <OnlyAdmins />;
  if (project.archived) {
    return (
      <section className="card">
        <p>The project is archived: it can’t have new rules.</p>
      </section>
    );
  }
  return <RuleForm projectId={project.id} slug={project.slug} />;
}

export function EditCollectionRule() {
  const project = useProject();
  const { ruleId } = useParams({ from: "/projects/$slug/files/collection/$ruleId/edit" });
  const rule = useQuery(ruleQuery(project.id, ruleId));
  usePageTitle(
    rule.data
      ? `Edit ${rule.data.config.instrument} · ${project.name}`
      : `Edit collection rule · ${project.name}`,
  );
  if (!project.can.manage) return <OnlyAdmins />;
  if (rule.isPending) return <Loading label="Loading the rule…" />;
  if (rule.isError) return <ProblemAlert problem={problemOf(rule.error)} />;
  // Keyed by edition: a newer one, saved elsewhere, starts the form again only once this
  // one's saved or left; till then its save is refused as stale, and says so.
  return <RuleForm projectId={project.id} slug={project.slug} rule={rule.data} />;
}

function RuleForm({
  projectId,
  slug,
  rule,
}: {
  projectId: string;
  slug: string;
  rule?: CollectionRule;
}) {
  const { say } = useMessages();
  const navigate = useNavigate();
  const [saved] = useState(() => (rule ? draftOf(rule.config) : NEW_RULE));
  // The edition it was opened at: saving a newer one's changes over it is refused.
  const [version] = useState(rule?.version ?? 0);
  const [draft, setDraft] = useState<RuleDraft>(saved);
  const collectors = useQuery(collectorsQuery(projectId));
  const types = useQuery(typesQuery).data ?? [];
  const set = <K extends keyof RuleDraft>(key: K) => {
    return (value: RuleDraft[K]) => {
      setDraft((d) => ({ ...d, [key]: value }));
    };
  };
  const save = useApiMutation(async () => {
    const config = configOf(draft);
    return rule
      ? unwrap(
          await iki.PUT("/api/v1/projects/{project_id}/collection-rules/{rule_id}", {
            params: { path: { project_id: projectId, rule_id: rule.id } },
            body: { version, config },
          }),
        )
      : unwrap(
          await iki.POST("/api/v1/projects/{project_id}/collection-rules", {
            params: { path: { project_id: projectId } },
            body: config,
          }),
        );
  });
  const form = useForm(save.error, save.isPending);
  const errors = configErrors(form.errors);
  const unsaved = JSON.stringify(draft) !== JSON.stringify(saved) && !save.isSuccess;
  const leave = useLeaveGuard(unsaved);
  const resets = rule !== undefined && unsaved && !onlyTheDate(rule.config, draft);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate(draftErrors(draft))) return;
    save.mutate(undefined, {
      onSuccess: (done) => {
        // Said on the rule's page, where it goes.
        void navigate({
          to: "/projects/$slug/files/collection/$ruleId/",
          params: { slug, ruleId: done.id },
          ignoreBlocker: true,
        }).then(() => {
          say(
            rule
              ? `Saved edition ${String(done.version)} of ${done.config.instrument}.`
              : `Made a rule for ${done.config.instrument}. A Compute admin approves its source next.`,
          );
        });
      },
    });
  }

  const typeOptions = [
    { value: "", label: "Choose a type" },
    ...types
      .filter((t) => !t.abstract)
      .map((t) => ({ value: t.name, label: typeDisplayText(t, types) }))
      .sort((a, b) => a.label.localeCompare(b.label)),
  ];
  const chosenType = types.find((t) => t.name === draft.entityType);
  const textFields = chosenType?.fields.filter((f) => f.type === "text") ?? [];

  return (
    <section className="card card-wide" aria-labelledby="rule-form">
      <p>
        {rule ? (
          <Link to="/projects/$slug/files/collection/$ruleId/" params={{ slug, ruleId: rule.id }}>
            Back to {rule.config.instrument}
          </Link>
        ) : (
          <Link to="/projects/$slug/files/collection/" params={{ slug }}>
            All collection rules
          </Link>
        )}
      </p>
      <h2 className="section-title" id="rule-form">
        {rule ? `Edit ${rule.config.instrument}` : "New collection rule"}
      </h2>
      <form {...form.props} onSubmit={submit} className="stack">
        {form.alert}
        <fieldset className="form-section">
          <legend>The instrument</legend>
          <TextField
            label="Instrument"
            value={draft.instrument}
            onChange={set("instrument")}
            maxLength={160}
            error={errors["instrument"]}
            help="As the lab knows it, such as Plate reader 12."
          />
          <RadioField
            label="Collected by"
            value={draft.source}
            onChange={set("source")}
            options={[
              {
                value: "worker",
                label: "One PC’s collector",
                description: "for a folder on that PC",
              },
              {
                value: "label",
                label: "Any collector with a label",
                description: "for a share several PCs can see",
              },
            ]}
          />
          {draft.source === "worker" ? (
            collectors.isPending ? (
              <Loading label="Loading collectors…" />
            ) : collectors.data?.length || draft.workerId ? (
              <SelectField
                label="Collector"
                value={draft.workerId}
                onChange={set("workerId")}
                error={errors["worker_id"]}
                help="Collectors approved under Compute → Workers for this project."
                options={[
                  { value: "", label: "Choose a collector" },
                  ...(collectors.data ?? []).map((c) => ({
                    value: c.id,
                    label: `${c.name}${c.hostname && c.hostname !== c.name ? ` (${c.hostname})` : ""}${c.online ? "" : ", offline"}`,
                  })),
                  ...(draft.workerId && !collectors.data?.some((c) => c.id === draft.workerId)
                    ? [{ value: draft.workerId, label: "A collector no longer approved" }]
                    : []),
                ]}
              />
            ) : (
              <div className={errors["worker_id"] ? "field field-invalid" : "field"}>
                <FieldError id="no-collectors" error={errors["worker_id"]} />
                <p>
                  No collector is approved for this project yet. A Compute admin registers one under
                  Compute → Workers, with a token for instrument collection only.
                </p>
              </div>
            )
          ) : (
            <TextField
              label="Collector label"
              value={draft.label}
              onChange={set("label")}
              maxLength={50}
              error={errors["label"]}
              help="Any approved collector for this project with this label collects for it, one at a time."
            />
          )}
          <TextField
            label="Folder"
            value={draft.folder}
            onChange={set("folder")}
            maxLength={4096}
            error={errors["folder"]}
            help="Its full path on the PC or share, such as D:\Exports\Plates or \\lab-nas\plates. The collector only reads it."
          />
        </fieldset>

        <fieldset className="form-section">
          <legend>Which files</legend>
          <TextField
            label="Files to collect"
            value={draft.include}
            onChange={set("include")}
            multiline
            maxLength={8000}
            error={errors["include"]}
            help="One pattern a line, relative to the folder. **/*.csv takes CSV files at any depth."
          />
          <TextField
            label="Files to leave"
            value={draft.exclude}
            onChange={set("exclude")}
            multiline
            optional
            maxLength={8000}
            error={errors["exclude"]}
            help="One pattern a line, such as **/qc-*.csv."
          />
          <EffectiveField draft={draft} setDraft={setDraft} error={errors["effective_from"]} />
        </fieldset>

        <fieldset className="form-section">
          <legend>When a file is finished</legend>
          <RadioField
            label="Collect a file once"
            value={draft.completion}
            onChange={set("completion")}
            options={[
              { value: "stable", label: "Its size and time stop changing" },
              { value: "marker", label: "A marker file arrives beside it" },
            ]}
          />
          {draft.completion === "stable" ? (
            <TextField
              label="Seconds without a change"
              value={draft.stableSeconds}
              onChange={set("stableSeconds")}
              maxLength={4}
              error={errors["stable_seconds"]}
            />
          ) : (
            <TextField
              label="Marker suffix"
              value={draft.markerSuffix}
              onChange={set("markerSuffix")}
              maxLength={33}
              error={errors["marker_suffix"]}
              help="With .done, plate.csv is finished when plate.csv.done arrives."
            />
          )}
        </fieldset>

        <fieldset className="form-section">
          <legend>Acquisitions and links</legend>
          <RadioField
            label="Files of one acquisition"
            value={draft.grouping}
            onChange={set("grouping")}
            error={errors["grouping"]}
            options={[
              { value: "none", label: "Each file is its own" },
              { value: "folder", label: "Are in the same folder" },
              { value: "prefix", label: "Have names that start the same" },
            ]}
          />
          {draft.grouping === "prefix" ? (
            <TextField
              label="Up to"
              value={draft.separator}
              onChange={set("separator")}
              maxLength={16}
              error={errors["grouping"]}
              help="With _, Plate12_A.csv and Plate12_B.csv are one acquisition."
            />
          ) : null}
          <RadioField
            label="Link each file to"
            value={draft.link}
            onChange={set("link")}
            error={errors["linking"]}
            help="Files nothing matches wait in the unmatched list, for you to link by hand."
            options={[
              { value: "none", label: "Nothing: link them by hand" },
              { value: "record", label: "A record in this project" },
              { value: "run", label: "A run in this project" },
            ]}
          />
          {draft.link === "none" ? null : (
            <>
              {draft.link === "record" ? (
                <SelectField
                  label="Record type"
                  value={draft.entityType}
                  onChange={(next) => {
                    setDraft((d) => ({ ...d, entityType: next, matchField: "" }));
                  }}
                  options={typeOptions}
                />
              ) : null}
              <SelectField
                label="Matched by"
                value={draft.matchField}
                onChange={set("matchField")}
                options={[
                  { value: "", label: draft.link === "run" ? "Its run ID" : "Its ID" },
                  ...textFields.map((f) => ({ value: f.name, label: f.label })),
                ]}
              />
              <SelectField
                label="Found in the file as"
                value={draft.contentField}
                onChange={set("contentField")}
                help="A CSV export’s header or an unambiguous column."
                options={[{ value: "", label: "Not in the file" }, ...CONTENT_FIELDS]}
              />
              <SelectField
                label="Or in its path"
                value={draft.fromPath}
                onChange={set("fromPath")}
                options={[
                  { value: "", label: "Not in the path" },
                  { value: "name", label: "In its name" },
                  { value: "folder", label: "In its folder" },
                ]}
              />
              {draft.fromPath ? (
                <TextField
                  label="Pattern"
                  value={draft.pattern}
                  onChange={set("pattern")}
                  maxLength={256}
                  error={errors["linking"]}
                  help="Put {id} where the ID is, such as Plate-{id}.csv."
                />
              ) : null}
            </>
          )}
        </fieldset>

        <fieldset className="form-section">
          <legend>Where the files are kept</legend>
          <RadioField
            label="Keep"
            value={draft.mode}
            onChange={set("mode")}
            options={[
              {
                value: "upload",
                label: "A copy in Iki",
                description: "the exact bytes, checked by SHA-256",
              },
              {
                value: "in_place",
                label: "In place",
                description: "the folder is a mounted bucket that keeps every version",
              },
            ]}
          />
          {draft.mode === "in_place" ? (
            <TextField
              label="Bucket prefix"
              value={draft.objectPrefix}
              onChange={set("objectPrefix")}
              maxLength={4096}
              error={errors["object_prefix"]}
              help="Where the folder is in the bucket, ending in /, such as s3://lab-raw/plates/."
            />
          ) : null}
          <TextField
            label="Tell the project’s Admins after this many quiet minutes"
            value={draft.quietMinutes}
            onChange={set("quietMinutes")}
            maxLength={5}
            error={errors["quiet_seconds"]}
            help="When it’s collecting and nothing new comes for this long."
          />
          <CheckboxField
            label="Turned on"
            checked={draft.enabled}
            onChange={set("enabled")}
            help="A rule that’s turned off can’t start."
          />
        </fieldset>

        {resets ? (
          <div className="alert alert-warning" role="status">
            <p>
              This changes its source. A Compute admin approves it again, and it stops collecting
              until then. Changing only its effective date keeps both.
            </p>
          </div>
        ) : null}
        <div className="actions">
          <Button type="submit" variant="primary" busy={save.isPending} busyText="Saving…">
            {rule ? "Save edition" : "Make rule"}
          </Button>
          <Link
            to={
              rule
                ? "/projects/$slug/files/collection/$ruleId/"
                : "/projects/$slug/files/collection/"
            }
            params={rule ? { slug, ruleId: rule.id } : { slug }}
            className="button button-quiet"
          >
            Cancel
          </Link>
        </div>
      </form>
      <ConfirmDialog
        isOpen={leave.asking}
        title="Discard your changes?"
        confirmLabel="Discard changes"
        cancelLabel="Keep editing"
        busy={false}
        onCancel={leave.stay}
        onConfirm={leave.leave}
      >
        <p>Your changes to the rule aren’t saved. Discarding them leaves it as it was.</p>
      </ConfirmDialog>
    </section>
  );
}

/** When it starts collecting from: when it's turned on, every file, or a date and time,
 * in the browser's zone. */
function EffectiveField({
  draft,
  setDraft,
  error,
}: {
  draft: RuleDraft;
  setDraft: (change: (d: RuleDraft) => RuleDraft) => void;
  error: string | undefined;
}) {
  const id = useId();
  const reading = readDateTime(draft.from);
  return (
    <>
      <RadioField
        label="Collect files modified"
        value={draft.effective}
        onChange={(effective) => {
          setDraft((d) => ({ ...d, effective }));
        }}
        help={EFFECTIVE_HELP}
        error={draft.effective === "from" ? undefined : error}
        options={[
          { value: "on", label: "When turned on", description: "from the moment it starts" },
          { value: "all", label: "All files", description: "those already there too" },
          { value: "from", label: "From a date and time" },
        ]}
      />
      {draft.effective === "from" ? (
        <div className={error ? "field field-invalid" : "field"}>
          <label htmlFor={id}>Effective from</label>
          <FieldError id={`${id}-error`} error={error} />
          <input
            type="datetime-local"
            id={id}
            step={1}
            value={draft.from.wall}
            aria-invalid={error ? "true" : undefined}
            aria-describedby={`${error ? `${id}-error ` : ""}${id}-help`}
            onChange={(event) => {
              const wall = event.target.value;
              setDraft((d) => ({ ...d, from: typedDateTime(d.from, wall) }));
            }}
          />
          <p className="field-help" id={`${id}-help`}>
            In your time zone ({browserZone()}).
          </p>
          {reading.kind === "two" ? (
            <fieldset className="choices time-choice">
              <legend>{reading.message.replace(/ Choose which\.$/, "")} Which is it?</legend>
              {reading.instants.map((instant, index) => (
                <label className="choice" key={instant.ms} htmlFor={`${id}-${String(index)}`}>
                  <input
                    type="radio"
                    id={`${id}-${String(index)}`}
                    name={`${id}-instant`}
                    checked={draft.from.offset === instant.offset}
                    onChange={() => {
                      setDraft((d) => ({ ...d, from: { ...d.from, offset: instant.offset } }));
                    }}
                  />
                  <span>{instantChoice(reading.clock, instant, index === 0)}</span>
                </label>
              ))}
            </fieldset>
          ) : null}
        </div>
      ) : null}
    </>
  );
}
