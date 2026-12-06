/**
 * A notebook library record on its own page (ADR 0335): a protocol version's method, written
 * there until it's signed; a template edition's blank form, with what publishing it takes,
 * signed in the page's Signatures section; a protocol, pointing to the library where it's
 * kept and run.
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId } from "react";

import { problemOf, projectsQuery } from "../api";
import type { Entity } from "../entities";
import {
  PROTOCOL_VERSION,
  retiredWhen,
  TEMPLATE,
  templateEditionsQuery,
  templatePublishing,
  templateQuery,
} from "../notebook-library";
import { Loading, ProblemAlert } from "../ui";
import { NotebookDocument } from "./notebook-document";
import ProtocolVersionPanel from "./notebook-protocol-version";

export default function LibraryPanel({ entity }: { entity: Entity }) {
  const id = useId();
  if (entity.type === PROTOCOL_VERSION) return <ProtocolVersionPanel entity={entity} />;
  const slug = entity.owner_project?.slug;
  if (!slug) return null;
  if (entity.type === TEMPLATE) return <TemplateEditionPanel entity={entity} slug={slug} />;
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        In the notebook library
      </h2>
      <p>
        Its versions, who it’s shared with and the entries that run it are kept in the project’s
        protocols.{" "}
        <Link to="/projects/$slug/notebook/protocols/$ref/" params={{ slug, ref: entity.hrid }}>
          Open it in Protocols
        </Link>
      </p>
    </section>
  );
}

/** A template edition on its record's page: which edition it is, what publishing it takes,
 * and its blank form, as it's signed. */
function TemplateEditionPanel({ entity, slug }: { entity: Entity; slug: string }) {
  const id = useId();
  const owner = entity.owner_project;
  const project = owner?.id ?? "";
  // Its editions are read in its own project: someone outside it, reading an edition shared
  // with theirs, is told where it's kept.
  const projects = useQuery(projectsQuery);
  const reads = Boolean(projects.data?.some((p) => p.id === project));
  const read = useQuery({ ...templateQuery(entity.id, project), enabled: reads });
  const editions = useQuery({ ...templateEditionsQuery(entity.id), enabled: reads });
  if (projects.isSuccess && !reads) {
    return (
      <section className="card" aria-labelledby={`${id}-title`}>
        <h2 className="section-title" id={`${id}-title`}>
          In the notebook library
        </h2>
        <p>A template edition, kept in {owner?.name ?? "another project"}’s templates.</p>
      </section>
    );
  }
  if (read.error) return <ProblemAlert problem={problemOf(read.error)} />;
  if (!read.data || editions.isPending) return <Loading label="Loading the template…" />;
  const template = read.data;
  const current = editions.data?.find((e) => e.current);
  return (
    <section className="card notebook" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <h2 className="section-title" id={`${id}-title`}>
          Blank form
        </h2>
        <p className="muted">
          Edition {template.edition} of{" "}
          <Link to="/projects/$slug/notebook/templates/$ref/" params={{ slug, ref: entity.hrid }}>
            {template.title}
          </Link>
          , in the project’s templates.
        </p>
      </div>
      <div className="nb-publishing">
        {template.retired ? (
          <>
            <p className="nb-retired-when">{retiredWhen(template.retired)}</p>
            <p>
              <span className="nb-retired-label">Reason:</span> {template.retired.reason}
            </p>
          </>
        ) : null}
        <p>
          {templatePublishing(
            template,
            current,
            editions.data?.find((e) => e.availability === "retired"),
          )}
        </p>
      </div>
      <NotebookDocument
        body={template.body}
        empty="Nothing in it yet: entries started from it begin blank."
      />
    </section>
  );
}
