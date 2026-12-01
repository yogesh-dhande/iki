/**
 * A new record's form, filled from a file (ADR 0052): the form runs the type's importer
 * (importers.ts) in place, as a run of it from Runs would go, so each record it makes keeps
 * where it came from, and the run is recorded with who started it, and why.
 *
 * - For a type with an importer (a DNA sequence), the form offers to import it instead of
 *   typing it in. One record made or found opens; several are listed.
 * - For a type whose identity names a record of a type with one (a plasmid, by its DNA
 *   sequence), that field offers to import its record from a file: the record the run
 *   made or found is picked in it, and the form's blank fields that record has values for
 *   take them. Several in the file: the person says which.
 *
 * Either way it follows the run live, links to it, and says plainly why it waits (an
 * approval, a quota, a worker) or why it failed, keeping what was chosen to try again.
 */

import { unwrap } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useId, useRef, useState, type ReactNode, type SubmitEvent } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";

import { iki, problemOf, useApiMutation, type Project } from "../api";
import {
  inSentence,
  recordSearch,
  typeLabel,
  type Entity,
  type EntityType,
  type FieldDef,
} from "../entities";
import { FieldInput, inSentenceLabel } from "../entity-inputs";
import { blankMessage, encode, initialDraft, isBlank, type Draft } from "../entity-values";
import { useForm, useUploadWait } from "../forms";
import { cantRun, fileParam, imported, type Effect } from "../importers";
import { consentFor, SendsOutside, useSending } from "../outside-apis";
import { useRefreshWhenDone } from "../refreshed-when";
import { listed } from "../requests";
import {
  entitiesByHridQuery,
  finished,
  runQuery,
  useRunUpdates,
  type Action,
  type Run,
} from "../runs";
import {
  Button,
  Loading,
  ProblemAlert,
  RadioField,
  SelectField,
  TextField,
  useMessages,
} from "../ui";

/** What a run did, as an import's form reads it. */
export type Outcome =
  | { state: "none" }
  | { state: "going"; run: Run | undefined }
  | { state: "failed"; run: Run }
  | { state: "empty"; run: Run }
  | { state: "reading"; run: Run }
  | { state: "unread"; run: Run; error: unknown }
  | { state: "done"; run: Run; records: Imported[] };

/** A record the run made or found, as its form offers it. */
export interface Imported {
  record: Entity;
  kind: Effect["kind"];
}

/**
 * Follows the import run `hrid` (none: nothing started yet), live while it goes: what it
 * made or found of `wanted`, read once it has succeeded.
 */
export function useImportRun(
  hrid: string | null,
  types: EntityType[],
  wanted: readonly string[],
): Outcome {
  const ref = hrid ?? "";
  const run = useQuery({ ...runQuery(ref), enabled: hrid !== null }).data;
  const done = run ? finished(run.status) : undefined;
  useRunUpdates(ref, hrid !== null && done === false, ignoreLog);
  // Once it ends, what it made shows wherever it's listed, its pickers' too.
  useRefreshWhenDone(done, "run ended", ref);
  const effects = run?.status === "succeeded" ? imported(run, types, wanted) : [];
  const hrids = [...new Set(effects.map((e) => e.hrid))];
  const records = useQuery({ ...entitiesByHridQuery(hrids), enabled: hrids.length > 0 });
  if (hrid === null) return { state: "none" };
  if (!run || !done) return { state: "going", run };
  if (run.status !== "succeeded") return { state: "failed", run };
  if (!effects.length) return { state: "empty", run };
  if (records.error) return { state: "unread", run, error: records.error };
  if (!records.data) return { state: "reading", run };
  const found = records.data;
  return {
    state: "done",
    run,
    records: effects.flatMap((e) => {
      const record = found.find((r) => r.id === e.entity);
      return record ? [{ record, kind: e.kind }] : [];
    }),
  };
}

function ignoreLog(): void {
  // The form says how the run is going, not what it prints: its page shows its log.
}

/** A run's ID, as a link to its page. */
function RunLink({ run }: { run: Pick<Run, "hrid"> }) {
  return (
    <Link to="/runs/$ref/" params={{ ref: run.hrid }}>
      {run.hrid}
    </Link>
  );
}

/** "a DNA sequence", "3 DNA sequences". */
function counted(n: number, type: EntityType | undefined, fallback: string): string {
  if (n === 1) return inSentenceLabel(type?.label ?? fallback);
  return `${String(n)} ${inSentence(type?.label_plural ?? fallback)}`;
}

/** How the run is going, why it waits, or why it ended without what was asked for. */
export function ImportProgress({
  outcome,
  plural,
}: {
  outcome: Outcome;
  /** What it imports, as a sentence names them: "DNA sequences". */
  plural: string;
}) {
  if (outcome.state === "going") {
    const run = outcome.run;
    return (
      <div className="alert alert-info" role="status">
        {run ? (
          <p>
            <RunLink run={run} /> · {run.status_info.label}:{" "}
            {run.waiting ?? run.status_info.description}
          </p>
        ) : (
          <p>Starting the import…</p>
        )}
        <p>It goes on if you leave this page, and its page says what it imported.</p>
      </div>
    );
  }
  if (outcome.state === "failed") {
    const { run } = outcome;
    return (
      <div className="alert alert-error" role="alert">
        <p className="alert-title">
          <RunLink run={run} /> · {run.status_info.label}
        </p>
        <p className="preserve-lines">{run.error?.message ?? run.status_info.description}</p>
        {run.error?.errors?.length ? (
          <ul>
            {run.error.errors.map((e) => (
              <li key={e.pointer}>
                <code>{e.pointer}</code>: {e.detail}
              </li>
            ))}
          </ul>
        ) : null}
        <p>It imported nothing. Check the file and what’s chosen below, then import it again.</p>
      </div>
    );
  }
  if (outcome.state === "empty") {
    const { run } = outcome;
    const said = run.messages.filter((m) => m.level !== "info");
    return (
      <div className="alert alert-warning" role="alert">
        <p>
          <RunLink run={run} /> finished, but found no {plural} in the file.
        </p>
        {said.length ? (
          <ul>
            {said.map((m, index) => (
              // Messages can repeat; their position tells them apart.
              <li key={index} className="preserve-lines">
                {m.text}
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    );
  }
  if (outcome.state === "reading") return <Loading label="Reading what it imported…" />;
  if (outcome.state === "unread") return <ProblemAlert problem={problemOf(outcome.error)} />;
  return null;
}

/** What a record the run made or found was, as the run's page says it. */
const KIND: Record<Effect["kind"], string> = {
  created: "Created",
  updated: "Updated",
  reused: "Already existed",
};

/** A record as a list of what was imported shows it: its name, then its ID. */
function named(record: Entity): string {
  return record.title && record.title !== record.hrid
    ? `${record.title} (${record.hrid})`
    : record.hrid;
}

// --- Starting an import ------------------------------------------------------------------

/**
 * Its importer's file and params, and why, to start a run of it: the inputs the new-run
 * page has for them. With several importers, which one runs.
 */
export function ImportForm({
  project,
  importers,
  types,
  going,
  onStarted,
  footer,
}: {
  project: Project;
  /** The importers the person can run here: at least one. */
  importers: Action[];
  types: EntityType[];
  /** A run of it is going: what's chosen stays, to try again if it fails. */
  going: boolean;
  onStarted: (run: Run) => void;
  /** After its button: how to leave. */
  footer: ReactNode;
}) {
  const [chosen, setChosen] = useState(importers[0]?.name ?? "");
  const action = importers.find((a) => a.name === chosen) ?? importers[0];
  if (!action) return null;
  return (
    <ImportWith
      key={action.name}
      project={project}
      action={action}
      types={types}
      going={going}
      onStarted={onStarted}
      footer={footer}
      choice={
        importers.length > 1 ? (
          <SelectField
            label="Import with"
            value={action.name}
            onChange={setChosen}
            options={importers.map((a) => ({ value: a.name, label: a.label || a.name }))}
          />
        ) : null
      }
    />
  );
}

function ImportWith({
  project,
  action,
  types,
  going,
  onStarted,
  footer,
  choice,
}: {
  project: Project;
  action: Action;
  types: EntityType[];
  going: boolean;
  onStarted: (run: Run) => void;
  footer: ReactNode;
  choice: ReactNode;
}) {
  const client = useQueryClient();
  const params = { values_schema: action.params_schema };
  const file = fileParam(action);
  // The file first, then what the importer asks besides.
  const shown = [...action.params].sort((a, b) => Number(b === file) - Number(a === file));
  const [drafts, setDrafts] = useState<Record<string, Draft>>(() =>
    Object.fromEntries(action.params.map((p) => [p.name, initialDraft(p, params)])),
  );
  const [reason, setReason] = useState("");
  const [agreed, setAgreed] = useState(false);
  const sending = useSending(project.id, action.apis);
  const launch = useApiMutation(async (values: Record<string, unknown>) =>
    unwrap(
      await iki.POST("/api/v1/actions/{name}/runs", {
        params: { path: { name: action.name } },
        body: {
          project: project.id,
          inputs: {},
          params: values,
          reason: reason.trim(),
          reuse: true,
          add_to_project: false,
          labels: [],
          consent: agreed ? consentFor(action.apis) : [],
        },
      }),
    ),
  );
  const form = useForm(launch.error, launch.isPending);
  const uploads = useUploadWait(Object.values(drafts), "import it");

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    // In a dialog over another form, the press is this form's alone.
    event.stopPropagation();
    if (going || uploads.waiting) return;
    const errors: Record<string, string> = {};
    const values: Record<string, unknown> = {};
    for (const param of action.params) {
      const key = `params/${param.name}`;
      const draft = drafts[param.name] ?? null;
      if (isBlank(param, draft)) {
        if (param === file) errors[key] = `Choose ${inSentenceLabel(param.label || "file")}.`;
        else if (param.required && param.default === null) errors[key] = blankMessage(param);
        continue;
      }
      const encoded = encode(param, draft, params);
      if (encoded.ok) values[param.name] = encoded.value;
      else errors[key] = encoded.error;
    }
    if (action.apis.length && !agreed) {
      errors["consent"] = "Agree to send this data, or don’t import it.";
    }
    if (!form.validate(errors)) return;
    launch.mutate(values, {
      onSuccess: (run) => {
        client.setQueryData(runQuery(run.hrid).queryKey, run);
        onStarted(run);
      },
    });
  }

  const makes = action.creates.map((c) => inSentence(typeLabel(types, c.type)));
  return (
    <form {...form.props} onSubmit={submit}>
      {form.alert}
      {choice}
      <p>
        {action.description ??
          `${action.label || action.name} reads the file and makes ${listed(makes)} from it.`}{" "}
        It runs as any run does, recorded with who started it and why.
      </p>
      <fieldset disabled={going}>
        <legend className="visually-hidden">What to import</legend>
        {shown.map((param) => (
          <FieldInput
            key={param.name}
            field={param}
            type={params}
            types={types}
            draft={drafts[param.name] ?? null}
            onChange={(draft) => {
              setDrafts((d) => ({ ...d, [param.name]: draft }));
            }}
            error={form.errors[`params/${param.name}`]}
            projectId={project.id}
          />
        ))}
        <TextField
          label="Reason"
          value={reason}
          onChange={setReason}
          error={form.errors["reason"]}
          maxLength={2000}
          optional
          multiline
          help="Why, for the record. It’s kept with the run, and with what it makes."
        />
        <SendsOutside
          projectName={project.name}
          statements={action.apis}
          missing={sending.unapproved}
          agreed={agreed}
          onAgree={setAgreed}
          error={form.errors["consent"]}
        />
      </fieldset>
      <div className="actions">
        <Button
          type="submit"
          variant="primary"
          busy={launch.isPending}
          busyText="Starting…"
          disabled={going || sending.blocked || uploads.waiting}
          describedBy={uploads.describedBy}
        >
          Import file
        </Button>
        {footer}
      </div>
      {uploads.note}
    </form>
  );
}

// --- A new record, imported -------------------------------------------------------------

/** Typing a new record in, or importing it from a file. */
export type FillChoice = "type" | "import";

/**
 * At the top of a new record's form, for a type with importers: type it in, or import it
 * from a file. Where the person can't run any of them here, the choice says why.
 */
export function FillWith({
  value,
  onChange,
  importers,
  project,
}: {
  value: FillChoice;
  onChange: (value: FillChoice) => void;
  importers: Action[];
  project: Project;
}) {
  const runnable = importers.filter((a) => cantRun(a, project) === null);
  const first = importers[0];
  const why = runnable.length || !first ? null : cantRun(first, project);
  return (
    <RadioField
      label="Fill it in"
      value={value}
      onChange={onChange}
      options={[
        { value: "type", label: "Type it in" },
        {
          value: "import",
          label: "Import from a file",
          ...(why ? { description: why, disabled: true } : {}),
        },
      ]}
    />
  );
}

/** A new record of `type`, from a file: one made or found opens, several are listed. */
export function ImportNew({
  project,
  type,
  types,
  importers,
  cancel,
}: {
  project: Project;
  type: EntityType;
  types: EntityType[];
  importers: Action[];
  cancel: ReactNode;
}) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const runnable = importers.filter((a) => cantRun(a, project) === null);
  const [hrid, setHrid] = useState<string | null>(null);
  // A new form for each import, so a file chosen before isn't sent again by mistake.
  const [round, setRound] = useState(0);
  const outcome = useImportRun(hrid, types, [type.name]);
  const opened = useRef<string | null>(null);
  const one = outcome.state === "done" && outcome.records.length === 1 ? outcome : null;

  useEffect(() => {
    const first = one?.records[0];
    if (!one || !first || opened.current === one.run.hrid) return;
    opened.current = one.run.hrid;
    const { record, kind } = first;
    void navigate({
      to: "/entities/$ref/",
      params: { ref: record.hrid },
      search: recordSearch(record, project.slug),
    }).then(() => {
      say(
        kind === "created"
          ? `Imported ${record.hrid} with ${one.run.hrid}.`
          : `${record.hrid} was registered already: ${one.run.hrid} found it, and it’s opened as it is.`,
      );
    });
  }, [one, navigate, say, project.slug]);

  if (outcome.state === "done" && outcome.records.length !== 1) {
    const { run, records } = outcome;
    return (
      <div className="import-result">
        <p role="status">
          <RunLink run={run} /> imported {counted(records.length, type, type.name)}
          {run.effects_next_cursor !== null ? " here, and more: its page lists them all" : ""}.
        </p>
        <ul className="value-list" aria-label="What it imported">
          {records.map(({ record, kind }) => (
            <li key={record.id}>
              {KIND[kind]}{" "}
              <Link
                to="/entities/$ref/"
                params={{ ref: record.hrid }}
                search={recordSearch(record, project.slug)}
              >
                {record.hrid}
              </Link>
              {record.title !== record.hrid ? <span className="muted"> {record.title}</span> : null}
            </li>
          ))}
        </ul>
        <div className="actions">
          <Button
            onClick={() => {
              setHrid(null);
              setRound((n) => n + 1);
            }}
          >
            Import another file
          </Button>
          {cancel}
        </div>
      </div>
    );
  }
  const going = outcome.state === "going" || outcome.state === "reading" || one !== null;
  return (
    <>
      <ImportProgress outcome={outcome} plural={inSentence(type.label_plural)} />
      <ImportForm
        key={round}
        project={project}
        importers={runnable}
        types={types}
        going={going}
        onStarted={(run) => {
          setHrid(run.hrid);
        }}
        footer={cancel}
      />
    </>
  );
}

// --- A record a new record names, imported ----------------------------------------------

/**
 * Beside a reference a new record's identity is (a plasmid's sequence): import its record
 * from a file, in a dialog over the form. The record the run made or found is picked in
 * the field (`onPicked`, which says what else of the form it filled), or, of several, the
 * one the person says. Closing the dialog leaves the run going; it's picked when it ends.
 */
export function ImportForField({
  project,
  type,
  field,
  types,
  importers,
  onPicked,
}: {
  project: Project;
  /** The new record's type. */
  type: EntityType;
  field: FieldDef;
  types: EntityType[];
  importers: Action[];
  /** Picks `record` in the field, and returns the labels of the other fields it filled. */
  onPicked: (record: Entity) => string[];
}) {
  const id = useId();
  const runnable = importers.filter((a) => cantRun(a, project) === null);
  const target = field.to[0] ?? "";
  const targetType = types.find((t) => t.name === target);
  const label = targetType?.label ?? target;
  const [open, setOpen] = useState(false);
  const [hrid, setHrid] = useState<string | null>(null);
  const [said, setSaid] = useState("");
  const [choice, setChoice] = useState("");
  const outcome = useImportRun(hrid, types, field.to);
  const picked = useRef<string | null>(null);

  function pick(found: Imported, run: Run) {
    picked.current = run.hrid;
    const filled = onPicked(found.record);
    const how =
      found.kind === "created"
        ? `${run.hrid} imported it`
        : `${run.hrid} found it registered already`;
    setSaid(
      `Picked ${found.record.hrid} (${how})` +
        (filled.length ? `, and filled in ${listed(filled)} from it` : "") +
        `. Check the form, then create the ${inSentence(type.label)}.`,
    );
    setHrid(null);
    setChoice("");
    setOpen(false);
  }

  const only = outcome.state === "done" && outcome.records.length === 1 ? outcome : null;
  useEffect(() => {
    const first = only?.records[0];
    if (!only || !first || picked.current === only.run.hrid) return;
    pick(first, only.run);
    // pick is this render's; what matters is the run that ended.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [only]);

  if (!runnable.length) {
    const first = importers[0];
    const why = first ? cantRun(first, project) : null;
    return why ? (
      <p className="field-help import-for-field">
        Importing {inSentenceLabel(label)} from a file: you can’t here. {why}
      </p>
    ) : null;
  }

  const several = outcome.state === "done" && outcome.records.length > 1 ? outcome : null;
  const going = outcome.state === "going" || outcome.state === "reading" || only !== null;
  const stopped =
    outcome.state === "failed" || outcome.state === "empty" || outcome.state === "unread"
      ? outcome.run
      : null;
  const status = several
    ? `${several.run.hrid} imported ${counted(several.records.length, targetType, target)}: say which this ${inSentence(type.label)}’s is.`
    : going && hrid
      ? `${hrid} is importing the file. Its ${inSentence(field.label)} is picked when it ends.`
      : stopped
        ? `${stopped.hrid} imported no ${inSentence(label)}. Open the import to see why.`
        : said;
  return (
    <div className="import-for-field">
      <Button
        onClick={() => {
          setOpen(true);
        }}
        describedBy={status ? `${id}-said` : undefined}
      >
        {several ? "Choose which one" : going && hrid ? "Follow the import" : "Import from a file"}
      </Button>
      <p className="field-help" id={`${id}-said`} role="status">
        {status}
      </p>
      <ModalOverlay className="dialog-overlay" isOpen={open} isDismissable onOpenChange={setOpen}>
        <Modal className="dialog import-dialog">
          <Dialog className="dialog-body" aria-labelledby={`${id}-title`}>
            <Heading slot="title" className="section-title" id={`${id}-title`}>
              Import {inSentenceLabel(label)} from a file
            </Heading>
            {several ? (
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  const found = several.records.find((r) => r.record.id === choice);
                  if (found) pick(found, several.run);
                }}
              >
                <p>
                  <RunLink run={several.run} /> imported{" "}
                  {counted(several.records.length, targetType, target)} from the file.
                </p>
                <RadioField
                  label={`Which is this ${inSentence(type.label)}’s ${inSentence(field.label)}?`}
                  value={choice}
                  onChange={setChoice}
                  options={several.records.map(({ record, kind }) => ({
                    value: record.id,
                    label: named(record),
                    ...(kind === "reused" ? { description: "registered already" } : {}),
                  }))}
                />
                <div className="actions">
                  <Button type="submit" variant="primary" disabled={!choice}>
                    Pick it
                  </Button>
                  <Button
                    variant="quiet"
                    onClick={() => {
                      setHrid(null);
                      setChoice("");
                    }}
                  >
                    Import another file
                  </Button>
                </div>
              </form>
            ) : (
              <>
                <ImportProgress
                  outcome={outcome}
                  plural={inSentence(targetType?.label_plural ?? label)}
                />
                <ImportForm
                  project={project}
                  importers={runnable}
                  types={types}
                  going={going}
                  onStarted={(run) => {
                    setHrid(run.hrid);
                  }}
                  footer={
                    <Button
                      variant="quiet"
                      onClick={() => {
                        setOpen(false);
                      }}
                    >
                      Close
                    </Button>
                  }
                />
              </>
            )}
          </Dialog>
        </Modal>
      </ModalOverlay>
    </div>
  );
}
