/**
 * A protocol version's method on its record's page (ADR 0335, 62u): written and saved while
 * it's a draft, then read as signed. The page's States and Signatures sections sign and
 * publish it; this says what that takes under the project's review: in a research project
 * its author signs and publishes it alone, under Regulated QC an independent approver
 * signs it first and a Protocol publisher publishes it.
 *
 * Saving asks for a reason when the version needs one (ADR 0392): to change a written method
 * under a regulated flow (writing the first doesn't), after its lock was lifted, or when it
 * lapses a signature given on its revision.
 */

import { ifMatch, unwrap } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useRef, useState } from "react";

import { fieldErrors, iki, problemOf, useApiMutation } from "../api";
import {
  CORRECTION_HELP,
  hasSavedValue,
  lapseText,
  MISSING_REASON,
  pendingSignatures,
  reasonFlags,
  valueReason,
} from "../change-reasons";
import { ENTITIES, entityQuery, formatDate, type Entity } from "../entities";
import { protocolQuery, protocolVersionQuery, type ProtocolVersion } from "../notebook-library";
import { Button, Loading, ProblemAlert, TextField, useMessages } from "../ui";
import { useReasonFocus } from "./notebook-correction";
import { NotebookDocument } from "./notebook-document";
import {
  blockProblem,
  fromForm,
  MethodForm,
  toForm,
  UnsavedGuard,
  type FormBlock,
} from "./notebook-method";

type ProtocolBody = ProtocolVersion["body"];

/**
 * A protocol version's method, on its record's page: written and saved while it's a draft,
 * then read as signed. The page's States and Signatures sections sign and publish it;
 * this says what that takes under the project's review.
 */
export default function ProtocolVersionPanel({ entity }: { entity: Entity }) {
  const id = useId();
  const read = useQuery(protocolVersionQuery(entity.id));
  const family = typeof entity.values["protocol"] === "string" ? entity.values["protocol"] : "";
  const projectId = entity.owner_project?.id ?? "";
  const protocol = useQuery({
    ...protocolQuery(family, projectId),
    enabled: Boolean(family && projectId),
  }).data;
  if (read.error) return <ProblemAlert problem={problemOf(read.error)} />;
  if (!read.data) return <Loading label="Loading the method…" />;
  const version = read.data;
  const editable =
    entity.can.edit && !entity.locked && !entity.archived && version.publication === "unpublished";
  return (
    <section className="card notebook" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <h2 className="section-title" id={`${id}-title`}>
          Method
        </h2>
        <p className="muted">
          Version {version.version} of{" "}
          {protocol && entity.owner_project ? (
            <Link
              to="/projects/$slug/notebook/protocols/$ref/"
              params={{ slug: entity.owner_project.slug, ref: protocol.hrid }}
            >
              {protocol.title}
            </Link>
          ) : (
            "its protocol"
          )}
          , taking effect {formatDate(version.effective_from)}.
        </p>
      </div>
      <PublishingNote version={version} />
      {editable ? (
        <MethodEditor key={version.revision} entity={entity} version={version} />
      ) : (
        <NotebookDocument body={version.body} empty="No method written." />
      )}
    </section>
  );
}

/** What publishing the version takes, as far as it's got. */
function PublishingNote({ version }: { version: ProtocolVersion }) {
  const research = version.review_flow === "research";
  let text: string;
  if (version.publication === "withdrawn") {
    text = "Withdrawn: no new entries start from it. Entries that ran it keep it.";
  } else if (version.publication === "published") {
    text = version.startable
      ? "Published and in effect: entries started from the protocol run this version."
      : "Published. It’s run from its date, unless a later version takes over first.";
  } else if (version.approval_revision !== null) {
    text = research
      ? "Signed. Its signing author publishes it from the States section."
      : "Approved. A Protocol publisher publishes it from the States section.";
  } else if (research) {
    text =
      "Draft. When the method’s ready, sign it as its author, then publish it. In a research project no one else needs to approve it.";
  } else {
    text =
      "Draft. When the method’s ready, sign and submit it; an approver who didn’t write it signs its approval, then a Protocol publisher publishes it.";
  }
  return <p className="nb-publishing">{text}</p>;
}

function MethodEditor({ entity, version }: { entity: Entity; version: ProtocolVersion }) {
  const client = useQueryClient();
  const { say } = useMessages();
  const [blocks, setBlocks] = useState<FormBlock[]>(() => toForm(version.body));
  const [tried, setTried] = useState(false);
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const [dirty, setDirty] = useState(false);
  const asked = dirty ? valueReason(reasonFlags(entity), hasSavedValue(version.body)) : null;
  const pending = asked === "lapse" ? pendingSignatures(entity) : [];
  const save = useApiMutation(async () =>
    unwrap(
      await iki.PATCH("/api/v1/notebook-protocol-versions/{ref}", {
        params: { path: { ref: version.id }, header: ifMatch(version.revision) },
        body: { body: fromForm<ProtocolBody[number]>(blocks), reason: reason.trim() },
      }),
    ),
  );
  const problems = blocks.some((b) => blockProblem(b) !== null);
  const problem = save.error ? problemOf(save.error) : undefined;
  const refused = fieldErrors(problem)["reason"];
  const field = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(field, refused);
  const why = asked ?? (refused ? "reopened" : null);
  return (
    <div className="nb-method-editor">
      <UnsavedGuard unsaved={dirty && !save.isPending} what="method" />
      <MethodForm
        label="Method"
        blocks={blocks}
        kinds={["section", "prose", "step", "checklist", "prompt"]}
        showProblems={tried}
        onChange={(next) => {
          setBlocks(next);
          setDirty(true);
        }}
      />
      {why === "lapse" ? (
        <div className="alert alert-warning" role="alert">
          <p>{lapseText(pending)}</p>
        </div>
      ) : null}
      {why ? (
        <div ref={field}>
          <TextField
            label="Your reason for this change"
            value={reason}
            onChange={(value) => {
              setReason(value);
              setMissing(false);
            }}
            maxLength={2000}
            multiline
            error={missing ? MISSING_REASON[why] : refused}
            help={
              why === "correction"
                ? CORRECTION_HELP
                : why === "reopened"
                  ? "It was returned for changes, so each change needs a reason."
                  : "Why, for the record. It’s kept in its history."
            }
          />
        </div>
      ) : null}
      <ProblemAlert problem={refused ? undefined : problem} pending={save.isPending} />
      <div className="actions">
        <Button
          variant="primary"
          busy={save.isPending}
          busyText="Saving…"
          disabled={!dirty}
          onClick={() => {
            setTried(true);
            if (problems) {
              say("Some blocks need something written in them first.");
              return;
            }
            if (why && !reason.trim()) {
              setMissing(true);
              ask();
              return;
            }
            save.mutate(undefined, {
              onSuccess: (saved) => {
                client.setQueryData(protocolVersionQuery(version.id).queryKey, saved);
                void client.invalidateQueries({ queryKey: entityQuery(entity.hrid).queryKey });
                void client.invalidateQueries({ queryKey: [...ENTITIES, entity.id] });
                setDirty(false);
                setReason("");
                say("Saved the method.");
              },
            });
          }}
        >
          Save method
        </Button>
        {dirty ? <span className="muted">Not saved yet.</span> : null}
      </div>
    </div>
  );
}
