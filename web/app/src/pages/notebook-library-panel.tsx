/**
 * A notebook library record on its own page (ADR 0335): a protocol version's method, written
 * there until it's signed; a protocol or template, pointing to the library where it's kept
 * and used.
 */

import { Link } from "@tanstack/react-router";
import { useId } from "react";

import type { Entity } from "../entities";
import { PROTOCOL, PROTOCOL_VERSION } from "../notebook-library";
import ProtocolVersionPanel from "./notebook-protocol-version";

export default function LibraryPanel({ entity }: { entity: Entity }) {
  const id = useId();
  if (entity.type === PROTOCOL_VERSION) return <ProtocolVersionPanel entity={entity} />;
  const slug = entity.owner_project?.slug;
  if (!slug) return null;
  const protocol = entity.type === PROTOCOL;
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        In the notebook library
      </h2>
      <p>
        {protocol
          ? "Its versions, who it’s shared with and the entries that run it are kept in the project’s protocols. "
          : "What it contains, who it’s shared with and starting entries from it are in the project’s templates. "}
        {protocol ? (
          <Link to="/projects/$slug/notebook/protocols/$ref/" params={{ slug, ref: entity.hrid }}>
            Open it in Protocols
          </Link>
        ) : (
          <Link to="/projects/$slug/notebook/templates/$ref/" params={{ slug, ref: entity.hrid }}>
            Open it in Templates
          </Link>
        )}
      </p>
    </section>
  );
}
